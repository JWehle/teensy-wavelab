"""The Effects tab: master volume, output safety (limiter, DC blocker), a
bitcrusher, chorus, delay, and reverb, with live level meters.

Values follow the firmware (src/master_bus.h). Every effect runs in the same
audio update as the voices, so none of them delays the note itself: delay and
reverb only add sound after it.
"""

from __future__ import annotations

import math
import time
from typing import Dict

from PyQt5.QtCore import QRectF, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen
from PyQt5.QtWidgets import (QCheckBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton,
                             QVBoxLayout, QWidget)

from envelope_filter import MappedSlider, format_ms, level_slider

DEFAULT_MASTER = dict(volume=1.0, dc_block=False, limiter=True, ceiling_db=0.0,
                      chorus_on=False, chorus_rate_hz=0.8, chorus_depth=0.5, chorus_mix=0.5,
                      delay_on=False, delay_ms=350.0, delay_feedback=0.35, delay_tone=0.6,
                      delay_mix=0.3, delay_ping_pong=True, reverb_on=False, reverb_size=0.6,
                      reverb_damping=0.5, reverb_mix=0.25)

DEFAULT_CRUSHER = dict(on=False, bits=8.0, rate_hz=11025.0, drive=0.0, mix=1.0)

MIN_DELAY_MS, MAX_DELAY_MS, MAX_PING_PONG_MS = 10.0, 1000.0, 500.0
MIN_CRUSH_HZ, MAX_CRUSH_HZ = 1000.0, 44100.0
MAX_DRIVE_DB = 24.0
MIN_RATE_HZ, MAX_RATE_HZ = 0.05, 5.0
MAX_FEEDBACK = 0.95
METER_LOW_DB, METER_HIGH_DB = -48.0, 12.0


def to_db(level: float) -> float:
    return 20 * math.log10(level) if level > 1e-6 else -120.0


class LevelMeter(QWidget):
    """A horizontal dBFS bar from -48 to +12 dB, with a line at full scale and
    a peak that holds for a second."""

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(18)
        self.level_db = -120.0
        self.hold_db, self.hold_until = -120.0, 0.0

    def set_level(self, level: float) -> None:
        self.level_db = to_db(level)
        now = time.monotonic()
        if self.level_db >= self.hold_db or now > self.hold_until:
            self.hold_db, self.hold_until = self.level_db, now + 1.0
        self.update()

    def _x(self, db: float) -> float:
        span = METER_HIGH_DB - METER_LOW_DB
        return self.width() * (min(max(db, METER_LOW_DB), METER_HIGH_DB) - METER_LOW_DB) / span

    def paintEvent(self, _) -> None:
        p = QPainter(self)
        h = self.height()
        p.fillRect(self.rect(), QColor("#1e2127"))
        x = self._x(self.level_db)
        colour = "#4cd97b" if self.level_db < -6 else "#ffcc4d" if self.level_db < 0 else "#ff6b6b"
        p.fillRect(QRectF(0, 2, x, h - 4), QColor(colour))
        p.setPen(QPen(QColor("#e8e8e8"), 2))
        hold = self._x(self.hold_db)
        p.drawLine(int(hold), 2, int(hold), h - 2)
        p.setPen(QPen(QColor("#9aa0aa"), 1))
        zero = int(self._x(0.0))
        p.drawLine(zero, 0, zero, h)
        p.drawText(zero + 3, h - 4, "0 dB")


def _toggle(text: str, tooltip: str) -> QCheckBox:
    box = QCheckBox(text)
    box.setToolTip(tooltip)
    return box


class EffectsPanel(QWidget):
    changed = pyqtSignal()
    crusherChanged = pyqtSignal()
    panic = pyqtSignal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)

        # ----- output -----
        output = QGroupBox("Output  —  volume and safety")
        grid = QGridLayout(output)
        self.volume = MappedSlider(
            grid, 0, "Volume", lambda x: x * x, lambda v: math.sqrt(max(v, 0.0)),
            lambda v: f"{v * 100:.0f} % ({to_db(v):.1f} dB)" if v > 0 else "muted",
            "Synth volume, before the effects and the limiter. The slider is curved so "
            "the quiet end has room for fine control.")
        self.limiter = _toggle("Limiter", "Keeps the synth's output at or below the ceiling. "
                               "It reacts instantly with no look-ahead, so it adds no delay. "
                               "Without it, loud chords clip harshly at full scale.")
        grid.addWidget(self.limiter, 1, 0)
        self.ceiling = MappedSlider(
            grid, 2, "Ceiling", lambda x: round(-24 + 24 * x, 1), lambda v: (v + 24) / 24,
            lambda v: f"{v:.1f} dBFS", "The limiter's maximum output level. 0 dBFS is the "
            "DAC's full scale (2.97 V peak); lower it to protect speakers or ears.")
        self.dc_block = _toggle("DC blocker", "Removes DC and anything below 5 Hz, which "
                                "speakers can't play and amplifiers dislike. Off by default "
                                "because DC waveforms and offsets are part of the lab.")
        grid.addWidget(self.dc_block, 3, 0)
        grid.addWidget(QLabel("Before limiter"), 4, 0)
        self.bus_meter = LevelMeter()
        grid.addWidget(self.bus_meter, 4, 1)
        grid.addWidget(QLabel("Output"), 5, 0)
        self.output_meter = LevelMeter()
        grid.addWidget(self.output_meter, 5, 1)
        self.reduction = QLabel("")
        self.reduction.setMinimumWidth(150)
        grid.addWidget(self.reduction, 5, 2)
        panic = QPushButton("Stop all sound")
        panic.setToolTip("Releases every note and cuts delay and reverb tails at once.")
        panic.clicked.connect(self.panic)
        grid.addWidget(panic, 4, 2)
        layout.addWidget(output)

        effects = QHBoxLayout()
        layout.addLayout(effects)

        # ----- bitcrusher -----
        crusher = QGroupBox("Bitcrusher")
        grid = QGridLayout(crusher)
        self.crush_on = _toggle("On", "Digital distortion and lo-fi 8-bit sound. It comes "
                                "first, so chorus, delay, and reverb repeat the crushed "
                                "sound. It works sample by sample: no added delay.")
        grid.addWidget(self.crush_on, 0, 0)
        self.crush_bits = MappedSlider(
            grid, 1, "Bits", lambda x: round(16 - 15 * x, 2), lambda v: (16 - v) / 15,
            lambda v: f"{v:.1f} bit", "Fewer bits round each sample to fewer levels: "
            "8 is gritty, 4 and below is harsh and buzzy. Quiet sounds crush most.")
        self.crush_rate = MappedSlider(
            grid, 2, "Rate",
            lambda x: round(MAX_CRUSH_HZ * (MIN_CRUSH_HZ / MAX_CRUSH_HZ) ** x),
            lambda v: math.log(MAX_CRUSH_HZ / v) / math.log(MAX_CRUSH_HZ / MIN_CRUSH_HZ),
            lambda v: f"{v / 1000:.1f} kHz",
            "Holds each sample to a lower rate, for metallic, aliased overtones like old "
            "consoles and samplers. 44.1 kHz leaves the rate alone. A lower rate holds a "
            "note's start back by up to one held sample (1 ms at 1 kHz).")
        self.crush_drive = MappedSlider(
            grid, 3, "Drive", lambda x: x, lambda v: v,
            lambda v: f"+{v * MAX_DRIVE_DB:.1f} dB", "Boosts the sound before crushing; "
            "anything over full scale clips hard, for digital distortion.")
        self.crush_mix = level_slider(grid, 4, "Mix", "0 % is the clean sound, 100 % only "
                                      "the crushed one.")
        effects.addWidget(crusher, 1)

        # ----- chorus -----
        chorus = QGroupBox("Chorus")
        grid = QGridLayout(chorus)
        self.chorus_on = _toggle("On", "Thickens the sound with two slowly wandering copies, "
                                 "one per side, for stereo width.")
        grid.addWidget(self.chorus_on, 0, 0)
        self.chorus_rate = MappedSlider(
            grid, 1, "Rate", lambda x: MIN_RATE_HZ * (MAX_RATE_HZ / MIN_RATE_HZ) ** x,
            lambda v: math.log(v / MIN_RATE_HZ) / math.log(MAX_RATE_HZ / MIN_RATE_HZ),
            lambda v: f"{v:.2f} Hz", "How fast the copies wander.")
        self.chorus_depth = level_slider(grid, 2, "Depth", "How far they wander: deeper "
                                         "sounds more detuned.")
        self.chorus_mix = level_slider(grid, 3, "Mix", "100 % is equal parts dry and chorus.")
        effects.addWidget(chorus, 1)

        # ----- delay -----
        delay = QGroupBox("Delay")
        grid = QGridLayout(delay)
        self.delay_on = _toggle("On", "Echoes. The note itself still starts at once.")
        grid.addWidget(self.delay_on, 0, 0)
        self.ping_pong = _toggle("Ping-pong", "Echoes alternate right and left (time up to "
                                 "500 ms).")
        grid.addWidget(self.ping_pong, 0, 1)
        self.delay_time = MappedSlider(
            grid, 1, "Time",
            lambda x: round(MIN_DELAY_MS + (MAX_DELAY_MS - MIN_DELAY_MS) * x * x),
            lambda v: math.sqrt(max(v - MIN_DELAY_MS, 0) / (MAX_DELAY_MS - MIN_DELAY_MS)),
            format_ms, "Time between echoes. Changing it while echoes ring bends their "
            "pitch, like a tape delay.")
        self.feedback = MappedSlider(
            grid, 2, "Feedback", lambda x: round(MAX_FEEDBACK * x, 3),
            lambda v: v / MAX_FEEDBACK, lambda v: f"{v * 100:.0f} %",
            "Each echo's level relative to the one before: more feedback, more echoes.")
        self.tone = level_slider(grid, 3, "Tone", "Lower makes each echo darker than the "
                                 "last, like an analog delay.")
        self.delay_mix = level_slider(grid, 4, "Mix", "Echo level.")
        effects.addWidget(delay, 1)

        # ----- reverb -----
        reverb = QGroupBox("Reverb")
        grid = QGridLayout(reverb)
        self.reverb_on = _toggle("On", "A stereo room (Freeverb). Uses about 5 % CPU while "
                                 "it rings.")
        grid.addWidget(self.reverb_on, 0, 0)
        self.reverb_size = level_slider(grid, 1, "Size", "Room size: bigger rings longer.")
        self.damping = level_slider(grid, 2, "Damping", "How fast high frequencies die "
                                    "away: soft furnishings versus bare walls.")
        self.reverb_mix = level_slider(grid, 3, "Mix", "Reverb level.")
        effects.addWidget(reverb, 1)

        hint = QLabel("Every effect runs in the same audio update as the voices: none of "
                      "them delays the note itself. When nothing is playing and the tails "
                      "have died away, the effects stop using CPU.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8a909b")
        layout.addWidget(hint)
        layout.addStretch()

        self._sliders = {"volume": self.volume, "ceiling_db": self.ceiling,
                         "chorus_rate_hz": self.chorus_rate, "chorus_depth": self.chorus_depth,
                         "chorus_mix": self.chorus_mix, "delay_ms": self.delay_time,
                         "delay_feedback": self.feedback, "delay_tone": self.tone,
                         "delay_mix": self.delay_mix, "reverb_size": self.reverb_size,
                         "reverb_damping": self.damping, "reverb_mix": self.reverb_mix}
        self._toggles = {"limiter": self.limiter, "dc_block": self.dc_block,
                         "chorus_on": self.chorus_on, "delay_on": self.delay_on,
                         "delay_ping_pong": self.ping_pong, "reverb_on": self.reverb_on}
        for slider in self._sliders.values():
            slider.slider.valueChanged.connect(self.changed)
        for box in self._toggles.values():
            box.toggled.connect(self._toggled)
        self._crush_sliders = {"bits": self.crush_bits, "rate_hz": self.crush_rate,
                               "drive": self.crush_drive, "mix": self.crush_mix}
        for slider in self._crush_sliders.values():
            slider.slider.valueChanged.connect(self.crusherChanged)
        self.crush_on.toggled.connect(self._crush_toggled)
        self.apply(DEFAULT_MASTER)
        self.apply_crusher(DEFAULT_CRUSHER)

    def _crush_toggled(self) -> None:
        self._enable()
        self.crusherChanged.emit()

    def _toggled(self) -> None:
        self._enable()
        self.changed.emit()

    def _enable(self) -> None:
        self.ceiling.set_enabled(self.limiter.isChecked())
        for on, sliders in ((self.chorus_on, (self.chorus_rate, self.chorus_depth,
                                              self.chorus_mix)),
                            (self.delay_on, (self.delay_time, self.feedback, self.tone,
                                             self.delay_mix)),
                            (self.reverb_on, (self.reverb_size, self.damping,
                                              self.reverb_mix))):
            for slider in sliders:
                slider.set_enabled(on.isChecked())
        self.ping_pong.setEnabled(self.delay_on.isChecked())
        for slider in self._crush_sliders.values():

            slider.set_enabled(self.crush_on.isChecked())

    def values(self) -> Dict:
        v = {key: float(slider.value()) for key, slider in self._sliders.items()}
        v.update({key: box.isChecked() for key, box in self._toggles.items()})
        if v["delay_ping_pong"]:
            v["delay_ms"] = min(v["delay_ms"], MAX_PING_PONG_MS)
        return v

    def apply(self, master: Dict) -> None:
        """Shows the board's settings without sending them back."""
        for key, slider in self._sliders.items():
            slider.set_value(master[key])
        for key, box in self._toggles.items():
            box.blockSignals(True)
            box.setChecked(bool(master[key]))
            box.blockSignals(False)
        self._enable()

    def crusher_values(self) -> Dict:
        v = {key: float(slider.value()) for key, slider in self._crush_sliders.items()}
        v["rate_hz"] = min(max(v["rate_hz"], MIN_CRUSH_HZ), MAX_CRUSH_HZ)
        v["on"] = self.crush_on.isChecked()
        return v

    def apply_crusher(self, crusher: Dict) -> None:
        """Shows the board's crusher settings without sending them back."""
        for key, slider in self._crush_sliders.items():
            slider.set_value(crusher[key])
        self.crush_on.blockSignals(True)
        self.crush_on.setChecked(bool(crusher["on"]))
        self.crush_on.blockSignals(False)
        self._enable()

    def telemetry(self, t: Dict) -> None:

        self.bus_meter.set_level(t["bus_peak"])
        self.output_meter.set_level(t["output_peak"])
        if self.limiter.isChecked():
            reduction = t["limiter_db"]
            self.reduction.setText(f"limiting {reduction:.1f} dB" if reduction >= 0.1 else "")
            self.reduction.setStyleSheet("color: #ffcc4d")
        elif t["output_peak"] >= 0.999:
            self.reduction.setText("CLIPPING")
            self.reduction.setStyleSheet("color: #ff6b6b; font-weight: bold")
        else:
            self.reduction.setText("")

