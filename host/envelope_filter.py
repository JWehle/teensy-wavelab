"""Volume envelope, filter, and filter envelope controls, plus the curves the
Synth tab's preview draws for them.

Values follow the firmware (src/synth.cpp):
  Envelopes  attack, decay, and release 0-5000 ms; sustain 0-1. Segments are
             linear, as in the Teensy library's AudioEffectEnvelope.
  Filter     cutoff (Hz at C4, before the envelope) moves with the played
             pitch by `key_track`, and at the envelope's peak by `env_octaves`
             (scaled down for soft notes by `velocity`). Resonance 0-1 maps to
             Q 0.7-5 on the state-variable types, and 0-1 on the ladder.
"""

from __future__ import annotations

from typing import Callable, Dict, Tuple

import numpy as np
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (QComboBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QSlider,
                             QWidget)

import teensy_protocol as tp

MAX_ENVELOPE_MS = 5000.0
MIN_CUTOFF_HZ, MAX_CUTOFF_HZ = 20.0, 20000.0
MAX_ENV_OCTAVES = 7.0
SAMPLE_RATE = 44100.0

FILTER_NAMES = {
    tp.FilterType.OFF: "Off",
    tp.FilterType.LOW_PASS_24: "Low-pass 24 dB",
    tp.FilterType.LOW_PASS: "Low-pass 12 dB",
    tp.FilterType.BAND_PASS: "Band-pass",
    tp.FilterType.HIGH_PASS: "High-pass",
    tp.FilterType.LADDER: "Ladder 24 dB (Moog-style, heavy CPU)",
}

DEFAULT_FILTER = dict(type=tp.FilterType.OFF, cutoff_hz=1000.0, resonance=0.2, key_track=0.5,
                      env_octaves=3.0, velocity=0.5, attack_ms=2.0, decay_ms=300.0,
                      sustain=0.3, release_ms=200.0)


# ------------------------------------------------------------- sliders -----

class MappedSlider:
    """A 0-1000 slider shown through a mapping to real values."""

    STEPS = 1000

    def __init__(self, grid: QGridLayout, row: int, name: str,
                 to_value: Callable[[float], float], from_value: Callable[[float], float],
                 text: Callable[[float], str], tooltip: str = ""):
        self.to_value, self.from_value, self.text = to_value, from_value, text
        # The board's exact value and the slider position that shows it: until the slider
        # moves, value() returns this, so moving one control doesn't round the others.
        self._exact: Tuple[float, int] = (0.0, -1)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, self.STEPS)
        self.label = QLabel()
        self.label.setMinimumWidth(58)
        name_label = QLabel(name)
        for widget in (self.slider, name_label):
            widget.setToolTip(tooltip)
        self.slider.valueChanged.connect(lambda _: self.label.setText(self.text(self.value())))
        grid.addWidget(name_label, row, 0)
        grid.addWidget(self.slider, row, 1)
        grid.addWidget(self.label, row, 2)

    def value(self) -> float:
        exact, position = self._exact
        if self.slider.value() == position:
            return exact
        return self.to_value(self.slider.value() / self.STEPS)

    def set_value(self, value: float) -> None:
        """Moves the slider without signalling a change."""
        self.slider.blockSignals(True)
        self.slider.setValue(round(np.clip(self.from_value(value), 0, 1) * self.STEPS))
        self.slider.blockSignals(False)
        self._exact = (float(value), self.slider.value())
        self.label.setText(self.text(value))

    def set_enabled(self, enabled: bool) -> None:
        self.slider.setEnabled(enabled)
        self.label.setEnabled(enabled)


def format_ms(ms: float) -> str:
    if ms >= 1000:
        return f"{ms / 1000:.2f} s"
    return f"{ms:.1f} ms" if ms < 10 else f"{ms:.0f} ms"


def time_slider(grid: QGridLayout, row: int, name: str, tooltip: str) -> MappedSlider:
    # Squared scale: fine steps for short times, still reaching 5 s.
    return MappedSlider(grid, row, name, lambda x: MAX_ENVELOPE_MS * x * x,
                        lambda v: np.sqrt(v / MAX_ENVELOPE_MS), format_ms, tooltip)


def level_slider(grid: QGridLayout, row: int, name: str, tooltip: str) -> MappedSlider:
    return MappedSlider(grid, row, name, lambda x: x, lambda v: v,
                        lambda v: f"{v * 100:.0f} %", tooltip)


def format_hz(hz: float) -> str:
    return f"{hz / 1000:.2f} kHz" if hz >= 1000 else f"{hz:.0f} Hz"


# ---------------------------------------------------------------- panel -----

class EnvelopeFilterPanel(QWidget):
    """Volume ADSR, filter, and filter ADSR, side by side."""

    envelopeChanged = pyqtSignal()
    filterChanged = pyqtSignal()

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)

        volume = QGroupBox("Volume envelope")
        grid = QGridLayout(volume)
        self.attack = time_slider(grid, 0, "Attack", "Time to reach full level. The sound "
                                  "starts at once either way.")
        self.decay = time_slider(grid, 1, "Decay", "Time to fall from full level to the "
                                 "sustain level.")
        self.sustain = level_slider(grid, 2, "Sustain", "Level held while the key is down. "
                                    "100 % holds full level, like an organ.")
        self.release = time_slider(grid, 3, "Release", "Time to fade out after the key (and "
                                   "the sustain pedal) is released.")
        row.addWidget(volume, 1)

        filter_box = QGroupBox("Filter")
        grid = QGridLayout(filter_box)
        grid.addWidget(QLabel("Type"), 0, 0)
        self.type = QComboBox()
        for kind, name in FILTER_NAMES.items():
            self.type.addItem(name, int(kind))
        self.type.setToolTip("Low-pass 24 dB is the classic synth filter. The ladder sounds "
                             "Moog-like but uses about 6 % CPU per voice, which at full "
                             "polyphony also adds about 0.8 ms of latency.")
        grid.addWidget(self.type, 0, 1, 1, 2)
        self.cutoff = MappedSlider(
            grid, 1, "Cutoff",
            lambda x: MIN_CUTOFF_HZ * (MAX_CUTOFF_HZ / MIN_CUTOFF_HZ) ** x,
            lambda v: np.log(v / MIN_CUTOFF_HZ) / np.log(MAX_CUTOFF_HZ / MIN_CUTOFF_HZ),
            format_hz, "Cutoff frequency for C4, before the filter envelope.")
        self.resonance = level_slider(grid, 2, "Resonance", "Emphasis at the cutoff. The "
                                      "ladder starts to whistle on its own near 100 %.")
        self.key_track = level_slider(grid, 3, "Key track", "How far the cutoff follows the "
                                      "played pitch: 100 % keeps the same brightness on every "
                                      "key, 0 % the same cutoff.")
        self.env_amount = MappedSlider(
            grid, 4, "Env amount",
            lambda x: round((x * 2 - 1) * MAX_ENV_OCTAVES, 1),
            lambda v: (v / MAX_ENV_OCTAVES + 1) / 2,
            lambda v: f"{v:+.1f} oct",
            "How far the filter envelope moves the cutoff at its peak, in octaves. "
            "Negative closes the filter instead.")
        self.velocity = level_slider(grid, 5, "Velocity", "How much a soft key reduces the "
                                     "envelope amount: at 100 %, the softest notes barely "
                                     "open the filter.")
        row.addWidget(filter_box, 1)

        filter_env = QGroupBox("Filter envelope")
        grid = QGridLayout(filter_env)
        self.f_attack = time_slider(grid, 0, "Attack", "Time for the cutoff to reach its peak.")
        self.f_decay = time_slider(grid, 1, "Decay", "Time to settle to the sustain level.")
        self.f_sustain = level_slider(grid, 2, "Sustain", "Fraction of the envelope amount "
                                      "held while the key is down.")
        self.f_release = time_slider(grid, 3, "Release", "Time for the cutoff to return "
                                     "after the key is released.")
        row.addWidget(filter_env, 1)

        for slider in (self.attack, self.decay, self.sustain, self.release):
            slider.slider.valueChanged.connect(self.envelopeChanged)
        self.filter_sliders = [self.cutoff, self.resonance, self.key_track, self.env_amount,
                               self.velocity, self.f_attack, self.f_decay, self.f_sustain,
                               self.f_release]
        for slider in self.filter_sliders:
            slider.slider.valueChanged.connect(self.filterChanged)
        self.type.currentIndexChanged.connect(self._type_changed)
        self.apply({"attack_ms": 5.0, "decay_ms": 100.0, "sustain": 1.0, "release_ms": 30.0,
                    "filter": DEFAULT_FILTER})

    def _type_changed(self) -> None:
        self._enable_filter()
        self.filterChanged.emit()

    def _enable_filter(self) -> None:
        on = self.type.currentData() != tp.FilterType.OFF
        for slider in self.filter_sliders:
            slider.set_enabled(on)

    def envelope(self) -> Dict[str, float]:
        return {"attack_ms": self.attack.value(), "decay_ms": self.decay.value(),
                "sustain": self.sustain.value(), "release_ms": self.release.value()}

    def filter(self) -> Dict[str, float]:
        return {"type": self.type.currentData(), "cutoff_hz": self.cutoff.value(),
                "resonance": self.resonance.value(), "key_track": self.key_track.value(),
                "env_octaves": self.env_amount.value(), "velocity": self.velocity.value(),
                "attack_ms": self.f_attack.value(), "decay_ms": self.f_decay.value(),
                "sustain": self.f_sustain.value(), "release_ms": self.f_release.value()}

    def apply(self, s: Dict) -> None:
        """Shows the board's settings without sending them back."""
        for slider, key in ((self.attack, "attack_ms"), (self.decay, "decay_ms"),
                            (self.sustain, "sustain"), (self.release, "release_ms")):
            slider.set_value(s[key])
        f = s["filter"]
        self.type.blockSignals(True)
        self.type.setCurrentIndex(max(0, self.type.findData(int(f["type"]))))
        self.type.blockSignals(False)
        for slider, key in ((self.cutoff, "cutoff_hz"), (self.resonance, "resonance"),
                            (self.key_track, "key_track"), (self.env_amount, "env_octaves"),
                            (self.velocity, "velocity"), (self.f_attack, "attack_ms"),
                            (self.f_decay, "decay_ms"), (self.f_sustain, "sustain"),
                            (self.f_release, "release_ms")):
            slider.set_value(f[key])
        self._enable_filter()


# --------------------------------------------------------------- curves -----

def envelope_curve(attack_ms: float, decay_ms: float, sustain: float, release_ms: float,
                   held_ms: float, points: int = 400) -> Tuple[np.ndarray, np.ndarray]:
    """(time ms, level 0-1) for a key held for held_ms, then released."""
    def held(x: np.ndarray) -> np.ndarray:
        attack = x / max(attack_ms, 1e-9)
        decay = 1 - (1 - sustain) * (x - attack_ms) / max(decay_ms, 1e-9)
        return np.where(x < attack_ms, attack,
                        np.where(x < attack_ms + decay_ms, decay, sustain))

    t = np.linspace(0, held_ms + release_ms, points)
    # After the key is released the level falls linearly from where it was.
    start = float(held(np.array([held_ms]))[0])
    fall = start * (1 - np.clip((t - held_ms) / max(release_ms, 1e-9), 0, 1))
    return t, np.where(t < held_ms, held(t), fall)


def voice_cutoff(f: Dict, note: int, velocity: int, envelope_level: float) -> float:
    """Cutoff in Hz for one voice at a given filter-envelope level (0-1)."""
    track = f["key_track"] * (note - 60) / 12
    amount = abs(f["env_octaves"]) * (1 - f["velocity"] + f["velocity"] * velocity / 127)
    sign = -1 if f["env_octaves"] < 0 else 1
    octaves = track + sign * amount * envelope_level
    return float(np.clip(f["cutoff_hz"] * 2 ** octaves, MIN_CUTOFF_HZ,
                         min(MAX_CUTOFF_HZ, SAMPLE_RATE / 2.5)))


def filter_response(f: Dict, cutoff_hz: float, freqs: np.ndarray) -> np.ndarray:
    """Magnitude in dB of the filter at `cutoff_hz` (analog prototypes)."""
    s = 1j * freqs / cutoff_hz
    q = 0.7 + 4.3 * f["resonance"]
    kind = f["type"]

    def svf(q_: float, out: str) -> np.ndarray:
        den = s * s + s / q_ + 1
        return {"low": 1 / den, "band": (s / q_) / den, "high": (s * s) / den}[out]

    if kind == tp.FilterType.LADDER:
        h = 1 / ((1 + s) ** 4 + 4 * f["resonance"])
        h = h * (1 + 4 * f["resonance"])  # unity gain at DC, as the ladder's passband gain
    elif kind == tp.FilterType.LOW_PASS_24:
        h = svf(0.7, "low") * svf(q, "low")
    elif kind == tp.FilterType.BAND_PASS:
        h = svf(q, "band")
    elif kind == tp.FilterType.HIGH_PASS:
        h = svf(q, "high")
    elif kind == tp.FilterType.LOW_PASS:
        h = svf(q, "low")
    else:
        h = np.ones_like(s)
    return 20 * np.log10(np.maximum(np.abs(h), 1e-6))
