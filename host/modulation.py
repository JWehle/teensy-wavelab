"""Carrier / FM / AM modulation table, modeled on the Digilent WaveForms
waveform generator, plus a preview of the resulting output.

Values follow the firmware (src/synth.cpp):
  Carrier  amplitude in volts peak (DAC full scale is 2.97 V), offset in volts.
  FM       index k: the pitch rises by (1 + k) at the modulator's peak and
           falls by the same interval at its trough. Offset shifts the pitch
           by (1 + offset).
  AM       index k (0..100 %): gain = (1 + offset + k*m) / (1 + |offset| + k).
Frequency may follow the MIDI note (times a ratio, and bent by the pitch
wheel), and amplitude/index may follow key velocity or the mod wheel (the
value is then the maximum, reached at velocity 127 or with the wheel fully
up). The preview assumes the mod wheel fully up and the pitch wheel centered.

The Recording type plays a recording from the SD card (at most 1 s) as one
period of the waveform: at a frequency of 1 / its length it plays at its own
speed and pitch.

The Microphone and Analog in types pass a live input straight through, with
Amplitude/Index as the level at the input's full scale (mic: 1/8 of its
maximum; A0: +-3.3 V at the input network). The preview shows them as silence.
"""

from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from PyQt5.QtCore import QPointF, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PyQt5.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QGridLayout, QLabel, QLineEdit, QWidget,
)

import teensy_protocol as tp

DAC_PEAK_VOLTS = 2.97
FM_RANGE_OCTAVES = 2.0
MIN_VELOCITY_GAIN = 0.1

SHAPE_NAMES = ["DC", "Sine", "Square", "Triangle", "RampUp", "RampDown", "Noise",
               "Pulse", "Trapezium", "SinePower", "Recording", "Microphone", "Analog in (A0)"]
LIVE_SHAPES = (tp.Shape.MICROPHONE, tp.Shape.ANALOG_IN)
SECTION_TITLES = ["Carrier", "FM", "AM"]

# Firmware limits per section: (level max, offset min, offset max).
LIMITS = {
    tp.Section.CARRIER: (DAC_PEAK_VOLTS, -DAC_PEAK_VOLTS, DAC_PEAK_VOLTS),
    tp.Section.FM: (3.0, -0.75, 3.0),
    tp.Section.AM: (1.0, -1.0, 1.0),
}
MIN_HZ, MAX_HZ = 0.01, 20000.0
MIN_RATIO, MAX_RATIO = 0.0001, 16.0
MAX_RECORDING_SAMPLES = 44100  # 1 s: the longest recording a column can load
C4_HZ = 440.0 * 2 ** ((60 - 69) / 12)

FREQUENCY_PRESETS = {
    tp.Section.CARRIER: ["MIDI note", "MIDI × 2", "MIDI × 0.5", "110 Hz", "440 Hz", "1 kHz"],
    tp.Section.FM: ["MIDI note", "MIDI × 2", "MIDI × 0.5", "1 Hz", "5 Hz", "100 Hz"],
    tp.Section.AM: ["MIDI note", "MIDI × 0.5", "1 Hz", "6 Hz", "10 Hz", "100 Hz"],
}
LEVEL_PRESETS = {
    tp.Section.CARRIER: ["MIDI velocity · 0.75 V max", "MIDI velocity · 2.97 V max",
                         "Mod wheel · 0.75 V max", "0.25 V", "0.75 V", "1 V", "2.97 V"],
    tp.Section.FM: ["MIDI velocity · 50 % max", "Mod wheel · 3 % max", "Mod wheel · 50 % max",
                    "1 %", "2 %", "10 %", "50 %", "100 %"],
    tp.Section.AM: ["MIDI velocity · 100 % max", "Mod wheel · 100 % max",
                    "10 %", "30 %", "50 %", "100 %"],
}


# ------------------------------------------------------------ parsing -----

_NUMBER = r"([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)"


def _first_number(text: str) -> Optional[float]:
    match = re.search(_NUMBER, text)
    return float(match.group(1)) if match else None


def parse_frequency(text: str) -> Optional[Tuple[bool, float]]:
    """'MIDI', 'MIDI x 2', '440', '1.5 kHz' -> (from_midi, Hz or ratio)."""
    text = text.strip().lower()
    if text.startswith("midi") or text.startswith("note"):
        ratio = _first_number(text)
        return True, ratio if ratio is not None else 1.0
    value = _first_number(text)
    if value is None:
        return None
    if "khz" in text or re.search(r"\dk\b", text):
        value *= 1000
    elif "mhz" in text:
        value /= 1000  # millihertz
    return False, value


def parse_period(text: str) -> Optional[float]:
    """'10 ms', '1 s', '250 us' -> seconds."""
    text = text.strip().lower()
    value = _first_number(text)
    if value is None or value <= 0:
        return None
    if "ms" in text:
        return value / 1e3
    if "us" in text or "µs" in text:
        return value / 1e6
    return value


def parse_level(text: str, section: tp.Section
                ) -> Optional[Tuple[tp.LevelSource, Optional[float]]]:
    """'0.5 V', '200 mV', '10 %', 'MIDI velocity · 1 V max', 'mod wheel · 5 % max'
    -> (source, level). The level is None for a bare 'velocity' or 'mod wheel'."""
    lowered = text.strip().lower()
    if "mod" in lowered or "wheel" in lowered:
        source = tp.LevelSource.MOD_WHEEL
    elif "vel" in lowered or lowered.startswith("midi"):
        source = tp.LevelSource.VELOCITY
    else:
        source = tp.LevelSource.FIXED
    value = _first_number(lowered)
    if value is None:
        if source == tp.LevelSource.FIXED:
            return None
    elif section == tp.Section.CARRIER:
        if "mv" in lowered:
            value /= 1000
    else:
        value /= 100  # percent
    return source, value


def format_frequency(from_midi: bool, value: float) -> str:
    if from_midi:
        return "MIDI note" if abs(value - 1) < 1e-6 else f"MIDI × {value:g}"
    if value >= 1000:
        return f"{value / 1000:g} kHz"
    return f"{value:g} Hz"


def format_period(seconds: float) -> str:
    if seconds >= 1:
        return f"{seconds:.4g} s"
    if seconds >= 1e-3:
        return f"{seconds * 1e3:.4g} ms"
    return f"{seconds * 1e6:.4g} µs"


def format_level(section: tp.Section, source: int, value: float) -> str:
    if section == tp.Section.CARRIER:
        amount = f"{value:.3g} V"
    else:
        amount = f"{value * 100:.3g} %"
    if source == tp.LevelSource.VELOCITY:
        return f"MIDI velocity · {amount} max"
    if source == tp.LevelSource.MOD_WHEEL:
        return f"Mod wheel · {amount} max"
    return amount


# ----------------------------------------------------------- waveforms -----

def shape_wave(shape: int, phase: np.ndarray, symmetry: float,
               rng: Optional[np.random.Generator] = None,
               recording: Optional[np.ndarray] = None) -> np.ndarray:
    """One shape evaluated at phase (in cycles), range -1..1, as the firmware plays it."""
    x = np.mod(phase, 1.0)
    if shape in LIVE_SHAPES:
        return np.zeros_like(x)  # live input: unknown in advance
    if shape == tp.Shape.RECORDING:
        if recording is None or len(recording) < 2:
            return np.zeros_like(x)
        # Linear interpolation, wrapping from the last sample to the first.
        position = x * len(recording)
        index = np.floor(position).astype(int)
        fraction = position - index
        a = recording[index % len(recording)]
        b = recording[(index + 1) % len(recording)]
        return (a + (b - a) * fraction) / 32768
    sym = float(np.clip(symmetry, 0.001, 0.999))
    centered = abs(symmetry - 0.5) < 0.001
    if shape == tp.Shape.DC:
        return np.ones_like(x)
    if shape == tp.Shape.SINE:
        if centered:
            return np.sin(2 * np.pi * x)
        return np.where(x < sym, np.sin(np.pi * x / sym),
                        -np.sin(np.pi * (x - sym) / (1 - sym)))
    if shape in (tp.Shape.SQUARE, tp.Shape.PULSE):
        return np.where(x < symmetry, 1.0, -1.0)
    if shape == tp.Shape.TRIANGLE:
        return np.where(x < sym, -1 + 2 * x / sym, 1 - 2 * (x - sym) / (1 - sym))
    if shape == tp.Shape.RAMP_UP:
        return 2 * x - 1
    if shape == tp.Shape.RAMP_DOWN:
        return 1 - 2 * x
    if shape == tp.Shape.NOISE:  # sample-and-hold: a new random level each cycle
        rng = rng or np.random.default_rng(1)
        cycles = np.floor(phase).astype(int)
        levels = rng.uniform(-1, 1, cycles.max() - cycles.min() + 1)
        return levels[cycles - cycles.min()]
    if shape == tp.Shape.TRAPEZIUM:
        triangle = np.where(x < sym, -1 + 2 * x / sym, 1 - 2 * (x - sym) / (1 - sym))
        return np.clip(2 * triangle, -1, 1)
    if shape == tp.Shape.SINE_POWER:
        power = 10 ** ((0.5 - symmetry) * 2)
        sine = np.sin(2 * np.pi * x)
        return np.sign(sine) * np.abs(sine) ** power
    return np.zeros_like(x)


def section_level(s: Dict, velocity: int) -> float:
    """The preview's level: velocity as played, the mod wheel fully up."""
    if s["level_source"] != tp.LevelSource.VELOCITY:
        return s["level"]
    n = velocity / 127
    return s["level"] * (MIN_VELOCITY_GAIN + (1 - MIN_VELOCITY_GAIN) * n * n)


def section_frequency(s: Dict, note: int) -> float:
    if not s["frequency_from_midi"]:
        return s["frequency"]
    return min(440.0 * 2 ** ((note - 69) / 12) * s["frequency"], MAX_HZ)


def simulate(sections: List[Dict], note: int, velocity: int,
             points: int = 6000) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Returns (time, output volts, AM envelope volts) for one held note."""
    carrier, fm, am = sections
    fc = section_frequency(carrier, note)
    periods = [3 / fc]
    for mod in (fm, am):
        if mod["enabled"]:
            periods.append(2 / max(section_frequency(mod, note), 1e-3))
    duration = min(max(periods), 2.0)
    t = np.linspace(0, duration, points, endpoint=False)
    dt = t[1] - t[0]

    pitch = np.full_like(t, fc)
    if fm["enabled"]:
        depth = np.log2(1 + section_level(fm, velocity))
        shift = np.log2(1 + fm["offset"])
        m = shape_wave(fm["shape"], section_frequency(fm, note) * t + fm["phase_degrees"] / 360,
                       fm["symmetry"], recording=fm.get("recording"))
        octaves = np.clip(depth * m + shift, -FM_RANGE_OCTAVES, FM_RANGE_OCTAVES)
        pitch = fc * 2 ** octaves
    carrier_phase = np.concatenate(([0.0], np.cumsum(pitch[:-1] * dt)))

    amplitude = min(section_level(carrier, velocity), DAC_PEAK_VOLTS) if carrier["enabled"] else 0
    wave = amplitude * shape_wave(carrier["shape"], carrier_phase, carrier["symmetry"],
                                  recording=carrier.get("recording"))
    wave = np.clip(wave + carrier["offset"], -DAC_PEAK_VOLTS, DAC_PEAK_VOLTS)

    gain = np.ones_like(t)
    if am["enabled"]:
        k = section_level(am, velocity)
        scale = 1 + abs(am["offset"]) + k
        m = shape_wave(am["shape"], section_frequency(am, note) * t + am["phase_degrees"] / 360,
                       am["symmetry"], recording=am.get("recording"))
        gain = (1 + am["offset"] + k * m) / scale
    return t, wave * gain, amplitude * gain


def shape_icon(shape: int) -> QIcon:
    width, height = 28, 16
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(QColor("#4fa3ff"), 1.4))
    x = np.linspace(0, 1.5, 60)
    icon_recording = (np.sin(np.linspace(0, 9 * np.pi, 64)) * np.hanning(64) * 30000
                      * (1 + 0.4 * np.sin(np.linspace(0, 40, 64))))
    if shape in LIVE_SHAPES:  # a wandering, noisy line
        rng = np.random.default_rng(5 + shape)
        y = np.convolve(rng.normal(0, 1, len(x)), np.ones(5) / 2.2, "same")
        y = np.clip(y, -1, 1)
        if shape == tp.Shape.ANALOG_IN:
            y = 0.6 * np.sin(2 * np.pi * x * 2) + 0.35 * y
    else:
        y = shape_wave(shape, x, 0.5 if shape != tp.Shape.PULSE else 0.25,
                       np.random.default_rng(3), icon_recording / 1.4)
    if shape == tp.Shape.DC:
        y = y * 0.5
    painter.drawPolyline(QPolygonF([QPointF(2 + xi / 1.5 * (width - 4),
                                            height / 2 - yi * (height / 2 - 2))
                                    for xi, yi in zip(x, y)]))
    painter.end()
    return QIcon(pixmap)


# -------------------------------------------------------------- widget -----

class ModulationTable(QWidget):
    """The Carrier / FM / AM grid. Emits sectionChanged(index, values) when edited."""

    sectionChanged = pyqtSignal(int, dict)
    recordingChosen = pyqtSignal(int, str)  # load this recording into this column
    message = pyqtSignal(str)
    ROWS = ["Type", "Recording", "Frequency", "Period", "Amplitude/Index", "Offset", "Symmetry",
            "Phase"]

    def __init__(self):
        super().__init__()
        self.values: List[Dict] = [
            {"enabled": 1, "shape": 2, "frequency_from_midi": 1, "frequency": 1.0,
             "level_source": tp.LevelSource.VELOCITY, "level": 0.75, "offset": 0.0, "symmetry": 0.5,
             "phase_degrees": 0.0},
            {"enabled": 0, "shape": 1, "frequency_from_midi": 0, "frequency": 5.0,
             "level_source": tp.LevelSource.FIXED, "level": 0.02, "offset": 0.0, "symmetry": 0.5,
             "phase_degrees": 0.0},
            {"enabled": 0, "shape": 1, "frequency_from_midi": 0, "frequency": 6.0,
             "level_source": tp.LevelSource.FIXED, "level": 0.3, "offset": 0.0, "symmetry": 0.5,
             "phase_degrees": 0.0},
        ]
        for v in self.values:
            v.update(recording_name="", recording_samples=0)
        # Recordings of at most 1 s on the card: name -> samples. Filled from
        # the Recorder tab's list.
        self.available: Dict[str, int] = {}
        # Downloaded samples for the preview: name -> int16 array.
        self.recording_data: Dict[str, np.ndarray] = {}
        self._frequency_presets_for: List[Optional[Tuple]] = [None, None, None]
        self.enable_boxes: List[QCheckBox] = []
        self.shape_boxes: List[QComboBox] = []
        self.recording_boxes: List[QComboBox] = []
        self.frequency_boxes: List[QComboBox] = []
        self.period_edits: List[QLineEdit] = []
        self.level_boxes: List[QComboBox] = []
        self.offset_spins: List[QDoubleSpinBox] = []
        self.symmetry_spins: List[QDoubleSpinBox] = []
        self.phase_spins: List[QDoubleSpinBox] = []
        self._senders = [self._make_sender(i) for i in range(3)]

        grid = QGridLayout(self)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        for row, name in enumerate(self.ROWS, start=1):
            grid.addWidget(QLabel(name), row, 0)

        for col in range(3):
            section = tp.Section(col)
            limits = LIMITS[section]
            box = QCheckBox(SECTION_TITLES[col])
            font = box.font()
            font.setBold(True)
            box.setFont(font)
            box.toggled.connect(lambda on, c=col: self._set(c, enabled=int(on)))
            self.enable_boxes.append(box)
            grid.addWidget(box, 0, col + 1)

            shapes = QComboBox()
            for index, name in enumerate(SHAPE_NAMES):
                shapes.addItem(shape_icon(index), name)
            shapes.setToolTip("Microphone and Analog in (A0) pass the live input through. A "
                              "live carrier can't be frequency modulated. With the microphone "
                              "as the carrier, keep the speaker low or use headphones: each "
                              "held key adds another copy of the mic, which feeds back.")
            shapes.currentIndexChanged.connect(lambda i, c=col: self._choose_shape(c, i))
            self.shape_boxes.append(shapes)

            recording = QComboBox()
            recording.setToolTip("Recordings of 1 s or less on the SD card. The whole recording "
                                 "is one period: pick 'Recording speed' as the frequency to "
                                 "hear it as recorded.")
            recording.activated.connect(lambda _, c=col: self._choose_recording(c))
            self.recording_boxes.append(recording)

            frequency = self._editable_combo(FREQUENCY_PRESETS[section])
            frequency.setToolTip("A frequency (e.g. 440 Hz, 2 kHz), or 'MIDI' to follow the "
                                 "note played; 'MIDI × 2' plays an octave above it.")
            self._on_commit(frequency, lambda c=col: self._commit_frequency(c))
            self.frequency_boxes.append(frequency)

            period = QLineEdit()
            period.setToolTip("Period of a fixed frequency (e.g. 10 ms). Disabled when the "
                              "frequency follows MIDI.")
            period.editingFinished.connect(lambda c=col: self._commit_period(c))
            self.period_edits.append(period)

            level = self._editable_combo(LEVEL_PRESETS[section])
            if section == tp.Section.CARRIER:
                level.setToolTip("Peak volts (DAC full scale is 2.97 V), or 'MIDI velocity' / "
                                 "'Mod wheel' to scale up to that peak by how hard the key "
                                 "is struck or how far the mod wheel is up.")
            else:
                level.setToolTip("Modulation index in %, or 'MIDI velocity' / 'Mod wheel' to "
                                 "scale up to that index by how hard the key is struck or "
                                 "how far the mod wheel is up (e.g. 'Mod wheel · 3 % max' "
                                 "on a 6 Hz sine FM for vibrato).")
            self._on_commit(level, lambda c=col: self._commit_level(c))
            self.level_boxes.append(level)

            offset = QDoubleSpinBox()
            if section == tp.Section.CARRIER:
                offset.setRange(limits[1], limits[2])
                offset.setDecimals(3)
                offset.setSingleStep(0.05)
                offset.setSuffix(" V")
            else:
                offset.setRange(limits[1] * 100, limits[2] * 100)
                offset.setDecimals(1)
                offset.setSuffix(" %")
            offset.valueChanged.connect(lambda v, c=col: self._set(
                c, offset=v if c == 0 else v / 100))
            self.offset_spins.append(offset)

            symmetry = QDoubleSpinBox()
            symmetry.setRange(0, 100)
            symmetry.setDecimals(1)
            symmetry.setSuffix(" %")
            symmetry.valueChanged.connect(lambda v, c=col: self._set(c, symmetry=v / 100))
            self.symmetry_spins.append(symmetry)

            phase = QDoubleSpinBox()
            phase.setRange(0, 360)
            phase.setDecimals(0)
            phase.setSuffix(" °")
            phase.setWrapping(True)
            phase.valueChanged.connect(lambda v, c=col: self._set(c, phase_degrees=v))
            if section == tp.Section.CARRIER:
                phase.setEnabled(False)
                phase.setSpecialValueText("—")
                phase.setToolTip("The carrier always starts at 0°.")
            else:
                phase.setToolTip("Modulator phase at the start of each note.")
            self.phase_spins.append(phase)

            for spin in (offset, symmetry, phase):
                spin.setKeyboardTracking(False)  # send when typing is done
            for row, widget in enumerate((shapes, recording, frequency, period, level, offset,
                                          symmetry, phase), start=1):
                widget.setMinimumWidth(150)
                grid.addWidget(widget, row, col + 1)
        self.refresh()

    # ----- helpers -----

    @staticmethod
    def _editable_combo(items: List[str]) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.NoInsert)
        combo.addItems(items)
        return combo

    @staticmethod
    def _on_commit(combo: QComboBox, callback: Callable[[], None]) -> None:
        combo.activated.connect(lambda _: callback())
        combo.lineEdit().editingFinished.connect(callback)

    def _make_sender(self, col: int) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(40)
        timer.timeout.connect(lambda: self.sectionChanged.emit(col, dict(self.values[col])))
        return timer

    def _set(self, col: int, **changes) -> None:
        values = self.values[col]
        if all(values.get(k) == v for k, v in changes.items()):
            return
        values.update(changes)
        self.refresh(col)
        self._senders[col].start()

    def _commit_frequency(self, col: int) -> None:
        parsed = parse_frequency(self.frequency_boxes[col].currentText())
        if parsed is None:
            self.refresh(col)
            return
        from_midi, value = parsed
        value = float(np.clip(value, *((MIN_RATIO, MAX_RATIO) if from_midi else (MIN_HZ, MAX_HZ))))
        self._set(col, frequency_from_midi=int(from_midi), frequency=value)
        self.refresh(col)

    def _commit_period(self, col: int) -> None:
        seconds = parse_period(self.period_edits[col].text())
        if seconds is None:
            self.refresh(col)
            return
        self._set(col, frequency_from_midi=0,
                  frequency=float(np.clip(1 / seconds, MIN_HZ, MAX_HZ)))
        self.refresh(col)

    def _commit_level(self, col: int) -> None:
        section = tp.Section(col)
        parsed = parse_level(self.level_boxes[col].currentText(), section)
        if parsed is None:
            self.refresh(col)
            return
        source, value = parsed
        if value is None:
            value = self.values[col]["level"]
        value = float(np.clip(value, 0, LIMITS[section][0]))
        self._set(col, level_source=int(source), level=value)
        self.refresh(col)

    def _choose_shape(self, col: int, shape: int) -> None:
        values = self.values[col]
        if shape != tp.Shape.RECORDING or values["recording_samples"]:
            self._set(col, shape=shape)
            return
        # Nothing loaded yet: load the newest short recording first.
        if not self.available:
            self.refresh(col)  # back to the previous type
            self.message.emit("No recordings of 1 s or less on the SD card. On the Recorder tab, "
                              "type 1 in Length and press Record.")
            return
        name = max(self.available)  # names hold the date, so the newest sorts last
        values.update(shape=shape, recording_name=name,
                      recording_samples=self.available[name])
        self.recordingChosen.emit(col, name)
        self.refresh(col)
        self._senders[col].start()  # the type follows the load

    def _choose_recording(self, col: int) -> None:
        name = self.recording_boxes[col].currentData()
        if name and name != self.values[col]["recording_name"]:
            self.values[col].update(recording_name=name, recording_samples=self.available[name])
            self.recordingChosen.emit(col, name)
            self.refresh(col)

    def set_available(self, entries: List[Dict]) -> None:
        """Takes the Recorder tab's list of files on the card."""
        self.available = {e["name"]: e["samples"] for e in entries
                          if e["sample_rate"] == 44100 and 2 <= e["samples"]
                          <= MAX_RECORDING_SAMPLES}
        self.refresh()

    def section_for_preview(self, col: int) -> Dict:
        values = dict(self.values[col])
        values["recording"] = self.recording_data.get(values["recording_name"])
        return values

    def _update_recording_box(self, col: int) -> None:
        box = self.recording_boxes[col]
        current = self.values[col]["recording_name"]
        names = sorted(self.available, reverse=True)
        if current and current not in names:
            names.insert(0, current)
        box.clear()
        if not names:
            box.addItem("(no recordings of 1 s or less)", "")
        for name in names:
            samples = self.available.get(name, self.values[col]["recording_samples"])
            box.addItem(f"{name}  ({samples / 44100:.2f} s)", name)
        if current in names:
            box.setCurrentIndex(names.index(current))
        elif names:
            box.insertItem(0, "(choose a recording)", "")
            box.setCurrentIndex(0)

    def _update_frequency_presets(self, col: int) -> None:
        """Adds natural-speed choices to Frequency while the type is Recording."""
        v = self.values[col]
        key = (v["shape"] == tp.Shape.RECORDING, v["recording_samples"])
        if key == self._frequency_presets_for[col]:
            return
        self._frequency_presets_for[col] = key
        box = self.frequency_boxes[col]
        box.clear()
        if key[0] and v["recording_samples"] >= 2:
            natural = 44100 / v["recording_samples"]
            box.addItem(f"Recording speed ({natural:.5g} Hz)")
            box.addItem(f"MIDI × {natural / C4_HZ:.5g}  (recording speed at C4)")
        box.addItems(FREQUENCY_PRESETS[tp.Section(col)])

    # ----- display -----

    def refresh(self, only: Optional[int] = None) -> None:
        """Shows self.values in the widgets without sending anything."""
        for col in range(3) if only is None else (only,):
            v = self.values[col]
            section = tp.Section(col)
            widgets = (self.enable_boxes[col], self.shape_boxes[col], self.recording_boxes[col],
                       self.frequency_boxes[col], self.period_edits[col], self.level_boxes[col],
                       self.offset_spins[col], self.symmetry_spins[col], self.phase_spins[col])
            for widget in widgets:
                widget.blockSignals(True)
            self._update_recording_box(col)
            self._update_frequency_presets(col)
            self.enable_boxes[col].setChecked(bool(v["enabled"]))
            self.shape_boxes[col].setCurrentIndex(int(v["shape"]))
            self.frequency_boxes[col].setEditText(
                format_frequency(bool(v["frequency_from_midi"]), v["frequency"]))
            period = self.period_edits[col]
            if v["frequency_from_midi"]:
                period.setText("follows note")
            else:
                period.setText(format_period(1 / v["frequency"]))
            self.level_boxes[col].setEditText(
                format_level(section, v["level_source"], v["level"]))
            self.offset_spins[col].setValue(v["offset"] if col == 0 else v["offset"] * 100)
            self.symmetry_spins[col].setValue(v["symmetry"] * 100)
            if col != 0:
                self.phase_spins[col].setValue(v["phase_degrees"])
            for widget in widgets:
                widget.blockSignals(False)

            # Grey out a disabled column, except its checkbox; DC has no
            # frequency, period, or symmetry.
            is_dc = v["shape"] == tp.Shape.DC
            is_recording = v["shape"] == tp.Shape.RECORDING
            is_live = v["shape"] in LIVE_SHAPES
            for widget in widgets[1:]:
                widget.setEnabled(bool(v["enabled"]))
            self.recording_boxes[col].setEnabled(bool(v["enabled"]) and is_recording)
            if is_recording:
                self.symmetry_spins[col].setEnabled(False)
            if is_dc or not v["enabled"]:
                for widget in (self.frequency_boxes[col], self.period_edits[col],
                               self.symmetry_spins[col]):
                    widget.setEnabled(False)
            if col == 0:
                self.phase_spins[col].setEnabled(False)
            if col != 0 and is_dc:
                self.phase_spins[col].setEnabled(False)
            if is_live:  # a live input has no frequency, shape, or phase
                for widget in (self.frequency_boxes[col], self.period_edits[col],
                               self.symmetry_spins[col], self.phase_spins[col]):
                    widget.setEnabled(False)

    def apply(self, sections: List[Dict]) -> None:
        """Takes the board's settings, unless the user has an edit pending."""
        for col, values in enumerate(sections):
            if self._senders[col].isActive():
                continue
            self.values[col] = {k: values[k] for k in tp.SECTION_FIELDS}
            self.values[col]["recording_name"] = values.get("recording_name", "")
            self.values[col]["recording_samples"] = values.get("recording_samples", 0)
            self.refresh(col)
