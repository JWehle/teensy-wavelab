"""The Sequencer tab: tempo, the arpeggiator, and a 16-step sequencer.

Both run on the board, timed by its own clock, so USB and the PC add no
timing jitter. The arpeggiator plays its first note the moment a key goes
down (as fast as playing the key directly); only the notes after it follow
the tempo.
"""

from __future__ import annotations

import time
from typing import Dict, List

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QValidator
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QGridLayout, QGroupBox,
                             QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget)

import teensy_protocol as tp
from envelope_filter import MappedSlider

STEPS = tp.SEQUENCER_STEPS
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
MIN_GATE = 0.05

DEFAULT_TEMPO = dict(bpm=120.0, swing=0.0)
DEFAULT_ARP = dict(enabled=0, mode=tp.ArpMode.UP, octaves=1, division=3, gate=0.5, latch=0)


def note_name(note: int) -> str:
    """MIDI note number as a name: 60 is C4."""
    return f"{NOTE_NAMES[note % 12]}{note // 12 - 1}"


class NoteSpin(QSpinBox):
    """A MIDI note, shown by name (scroll or type a number)."""

    def __init__(self):
        super().__init__()
        self.setRange(0, 127)
        self.setAlignment(Qt.AlignCenter)

    def textFromValue(self, value: int) -> str:
        return note_name(value)

    @staticmethod
    def parse(text: str) -> int:
        """60, C4 or c#4; -1 if it isn't a note."""
        text = text.strip().upper()
        if text.isdigit():
            return int(text) if int(text) <= 127 else -1
        for i in range(128):
            if note_name(i).upper() == text:
                return i
        return -1

    def valueFromText(self, text: str) -> int:
        note = self.parse(text)
        return note if note >= 0 else self.value()

    def validate(self, text: str, pos: int):
        state = QValidator.Acceptable if self.parse(text) >= 0 else QValidator.Intermediate
        return state, text, pos


def _division_box(tooltip: str) -> QComboBox:
    box = QComboBox()
    for name, _ in tp.DIVISIONS:
        box.addItem(name)
    box.setToolTip(tooltip)
    return box


def _gate_slider(grid: QGridLayout, row: int) -> MappedSlider:
    return MappedSlider(grid, row, "Gate", lambda x: round(MIN_GATE + (1 - MIN_GATE) * x, 3),
                        lambda v: (v - MIN_GATE) / (1 - MIN_GATE), lambda v: f"{v * 100:.0f} %",
                        "How long each note lasts, as a share of a step. 100 % is legato.")


def _set_quietly(widget, setter: str, value) -> None:
    widget.blockSignals(True)
    getattr(widget, setter)(value)
    widget.blockSignals(False)


class SequencerPanel(QWidget):
    tempoChanged = pyqtSignal()
    arpChanged = pyqtSignal()
    patternChanged = pyqtSignal()
    runRequested = pyqtSignal(bool)
    recordRequested = pyqtSignal(int)  # a RecordAction

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        layout.addLayout(top)

        # ----- tempo -----
        tempo = QGroupBox("Tempo")
        grid = QGridLayout(tempo)
        grid.addWidget(QLabel("BPM"), 0, 0)
        self.bpm = QDoubleSpinBox()
        self.bpm.setRange(30.0, 300.0)
        self.bpm.setDecimals(1)
        self.bpm.setToolTip("Beats (quarter notes) per minute, shared by the arpeggiator "
                            "and the sequencer.")
        grid.addWidget(self.bpm, 0, 1)
        tap = QPushButton("Tap")
        tap.setToolTip("Click in time to set the tempo.")
        tap.clicked.connect(self._tap)
        grid.addWidget(tap, 0, 2)
        self._taps: List[float] = []
        self.swing = MappedSlider(grid, 1, "Swing", lambda x: round(0.5 * x, 3), lambda v: v / 0.5,
                                  lambda v: f"{v * 100:.0f} %",
                                  "Delays every second step by this share of a step: "
                                  "about 33 % is a triplet shuffle.")
        top.addWidget(tempo, 1)

        # ----- arpeggiator -----
        arp = QGroupBox("Arpeggiator")
        grid = QGridLayout(arp)
        self.arp_on = QCheckBox("On")
        self.arp_on.setToolTip("Held keys play one at a time. The first note sounds the "
                               "moment you press a key; the rest follow the tempo.")
        grid.addWidget(self.arp_on, 0, 0)
        self.latch = QCheckBox("Latch")
        self.latch.setToolTip("Keep playing after the keys are released; the next chord "
                              "replaces it. The sustain pedal also holds the arpeggio.")
        grid.addWidget(self.latch, 0, 1)
        self.arp_note = QLabel("")
        self.arp_note.setStyleSheet("color: #7fd18b; font-weight: bold")
        grid.addWidget(self.arp_note, 0, 2)
        grid.addWidget(QLabel("Mode"), 1, 0)
        self.mode = QComboBox()
        for name in ("Up", "Down", "Up-down", "Random", "As played"):
            self.mode.addItem(name)
        grid.addWidget(self.mode, 1, 1, 1, 2)
        grid.addWidget(QLabel("Octaves"), 2, 0)
        self.octaves = QSpinBox()
        self.octaves.setRange(1, 4)
        self.octaves.setToolTip("Repeat the held notes this many octaves up.")
        grid.addWidget(self.octaves, 2, 1, 1, 2)
        grid.addWidget(QLabel("Rate"), 3, 0)
        self.arp_division = _division_box("Note length of each arpeggio step.")
        grid.addWidget(self.arp_division, 3, 1, 1, 2)
        self.arp_gate = _gate_slider(grid, 4)
        top.addWidget(arp, 1)

        # ----- sequencer settings -----
        seq = QGroupBox("Step sequencer")
        grid = QGridLayout(seq)
        self.play = QPushButton("▶ Play")
        self.play.setCheckable(True)
        self.play.setToolTip("Start or stop the pattern. Stop (or All notes off) also stops it.")
        self.play.clicked.connect(self._play_clicked)
        grid.addWidget(self.play, 0, 0, 1, 2)
        self.key_transpose = QCheckBox("Keys transpose")
        self.key_transpose.setToolTip("While it plays, a key transposes the pattern instead of "
                                      "sounding: C4 plays it as written.")
        grid.addWidget(self.key_transpose, 0, 2)
        grid.addWidget(QLabel("Length"), 1, 0)
        self.length = QSpinBox()
        self.length.setRange(1, STEPS)
        grid.addWidget(self.length, 1, 1, 1, 2)
        grid.addWidget(QLabel("Rate"), 2, 0)
        self.seq_division = _division_box("Note length of each step.")
        grid.addWidget(self.seq_division, 2, 1, 1, 2)
        self.seq_gate = _gate_slider(grid, 3)
        self.record = QPushButton("● Record")
        self.record.setCheckable(True)
        self.record.setToolTip(
            "Record keys into the pattern; they still sound as you play.\n"
            "Stopped: each key fills the next step, starting from step 1, and the pattern "
            "becomes the steps you record.\n"
            "Playing: keys go into the nearest step as the pattern loops.")
        self.record.clicked.connect(self._record_clicked)
        grid.addWidget(self.record, 4, 0)
        self.rest = QPushButton("Rest")
        self.rest.setToolTip("Stopped: leave the next step silent. Playing: silence the "
                             "step playing now.")
        self.rest.clicked.connect(lambda: self.recordRequested.emit(2))
        grid.addWidget(self.rest, 4, 1)
        self.back = QPushButton("Back")
        self.back.setToolTip("Stopped: take the last recorded step off.")
        self.back.clicked.connect(lambda: self.recordRequested.emit(3))
        grid.addWidget(self.back, 4, 2)
        self.record_status = QLabel("")
        self.record_status.setStyleSheet("color: #ff6b6b")
        self.record_status.setWordWrap(True)
        grid.addWidget(self.record_status, 5, 0, 1, 3)
        top.addWidget(seq, 1)

        # ----- steps -----
        steps = QGroupBox("Steps (click a number to turn the step on or off)")
        grid = QGridLayout(steps)
        grid.addWidget(QLabel("Note"), 1, 0)
        grid.addWidget(QLabel("Velocity"), 2, 0)
        self.step_on: List[QPushButton] = []
        self.step_note: List[NoteSpin] = []
        self.step_velocity: List[QSpinBox] = []
        for i in range(STEPS):
            on = QPushButton(str(i + 1))
            on.setCheckable(True)
            on.setMinimumWidth(36)
            note = NoteSpin()
            velocity = QSpinBox()
            velocity.setRange(1, 127)
            velocity.setAlignment(Qt.AlignCenter)
            velocity.setButtonSymbols(QSpinBox.NoButtons)
            note.setButtonSymbols(QSpinBox.NoButtons)
            note.setToolTip("Scroll, or type a name (C4) or number (60).")
            for row, widget in enumerate((on, note, velocity)):
                grid.addWidget(widget, row, i + 1)
            on.toggled.connect(self._step_toggled)
            note.valueChanged.connect(self.patternChanged)
            velocity.valueChanged.connect(self.patternChanged)
            self.step_on.append(on)
            self.step_note.append(note)
            self.step_velocity.append(velocity)
        layout.addWidget(steps)

        hint = QLabel("The arpeggiator and sequencer run on the board's own clock: timing "
                      "doesn't depend on USB or this PC. Notes start on the next audio block "
                      "(every 1.45 ms), the same as a key. With the sequencer playing, a new "
                      "arpeggio waits for the sequencer's beat.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8a909b")
        layout.addWidget(hint)
        layout.addStretch()

        self._playing = -1
        self._recording = 0  # 0 off, 1 step recording, 2 live
        self._cursor = -1    # step recording: the step the next key fills
        self._show_recording()
        self.bpm.valueChanged.connect(self.tempoChanged)
        self.swing.slider.valueChanged.connect(self.tempoChanged)
        for box in (self.arp_on, self.latch):
            box.toggled.connect(self.arpChanged)
        for box in (self.mode, self.arp_division):
            box.currentIndexChanged.connect(self.arpChanged)
        self.octaves.valueChanged.connect(self.arpChanged)
        self.arp_gate.slider.valueChanged.connect(self.arpChanged)
        self.key_transpose.toggled.connect(self.patternChanged)
        self.length.valueChanged.connect(self._length_changed)
        self.seq_division.currentIndexChanged.connect(self.patternChanged)
        self.seq_gate.slider.valueChanged.connect(self.patternChanged)
        self.apply_tempo(DEFAULT_TEMPO)
        self.apply_arp(DEFAULT_ARP)

    # ----- values -----

    def tempo(self) -> Dict:
        return dict(bpm=float(self.bpm.value()), swing=float(self.swing.value()))

    def arp(self) -> Dict:
        return dict(enabled=int(self.arp_on.isChecked()), mode=self.mode.currentIndex(),
                    octaves=self.octaves.value(), division=self.arp_division.currentIndex(),
                    gate=float(self.arp_gate.value()), latch=int(self.latch.isChecked()))

    def pattern(self) -> Dict:
        return dict(length=self.length.value(), division=self.seq_division.currentIndex(),
                    gate=float(self.seq_gate.value()),
                    key_transpose=int(self.key_transpose.isChecked()),
                    steps=[{"on": int(self.step_on[i].isChecked()),
                            "note": self.step_note[i].value(),
                            "velocity": self.step_velocity[i].value()} for i in range(STEPS)])

    # ----- showing the board's settings (without sending them back) -----

    def apply_tempo(self, t: Dict) -> None:
        _set_quietly(self.bpm, "setValue", t["bpm"])
        self.swing.set_value(t["swing"])

    def apply_arp(self, a: Dict) -> None:
        _set_quietly(self.arp_on, "setChecked", bool(a["enabled"]))
        _set_quietly(self.latch, "setChecked", bool(a["latch"]))
        _set_quietly(self.mode, "setCurrentIndex", a["mode"])
        _set_quietly(self.octaves, "setValue", a["octaves"])
        _set_quietly(self.arp_division, "setCurrentIndex", a["division"])
        self.arp_gate.set_value(a["gate"])
        if not a["enabled"]:
            self.arp_note.setText("")

    def apply_pattern(self, p: Dict) -> None:
        _set_quietly(self.length, "setValue", p["length"])
        _set_quietly(self.seq_division, "setCurrentIndex", p["division"])
        _set_quietly(self.key_transpose, "setChecked", bool(p["key_transpose"]))
        self.seq_gate.set_value(p["gate"])
        for i, step in enumerate(p["steps"]):
            _set_quietly(self.step_on[i], "setChecked", bool(step["on"]))
            _set_quietly(self.step_note[i], "setValue", step["note"])
            _set_quietly(self.step_velocity[i], "setValue", step["velocity"])
        self._restyle()

    def telemetry(self, t: Dict) -> None:
        step = t["sequencer_step"]
        playing = step if step != 0xFF else -1
        if playing != self._playing:
            self._playing = playing
            self._restyle()
        running = playing >= 0
        if self.play.isChecked() != running:
            _set_quietly(self.play, "setChecked", running)
        self.play.setText("■ Stop" if running else "▶ Play")
        note = t["arp_note"]
        self.arp_note.setText(note_name(note) if note != 0xFF else "")
        recording = t["sequencer_record"]
        cursor = t["record_cursor"] if recording == 1 else -1
        if (recording, cursor) != (self._recording, self._cursor):
            self._recording, self._cursor = recording, cursor
            self._show_recording()
            self._restyle()

    # ----- internals -----

    def _restyle(self) -> None:
        length = self.length.value()
        for i, button in enumerate(self.step_on):
            active = i < length
            if i == self._playing:
                style = "background: #ffcc4d; color: black; font-weight: bold"
            elif i == self._cursor:
                style = "border: 2px solid #ff6b6b; font-weight: bold"
            elif button.isChecked() and active:
                style = "background: #3d7be0; color: white"
            else:
                style = ""
            button.setStyleSheet(style)
            for widget in (button, self.step_note[i], self.step_velocity[i]):
                widget.setEnabled(active)
            self.step_note[i].setEnabled(active and button.isChecked())
            self.step_velocity[i].setEnabled(active and button.isChecked())

    def _show_recording(self) -> None:
        recording = self._recording
        _set_quietly(self.record, "setChecked", recording != 0)
        self.record.setStyleSheet("background: #d64545; color: white; font-weight: bold"
                                  if recording else "")
        self.rest.setEnabled(recording != 0)
        self.back.setEnabled(recording == 1 and self._cursor > 0)
        if recording == 1:
            self.record_status.setText(f"Step {self._cursor + 1}: play a note, or Rest."
                                       if self._cursor < STEPS else "Pattern full.")
        elif recording == 2:
            self.record_status.setText("Recording live: play along.")
        else:
            self.record_status.setText("")

    def _record_clicked(self, checked: bool) -> None:
        self.recordRequested.emit(1 if checked else 0)

    def _step_toggled(self) -> None:
        self._restyle()
        self.patternChanged.emit()

    def _length_changed(self) -> None:
        self._restyle()
        self.patternChanged.emit()

    def _play_clicked(self, checked: bool) -> None:
        self.play.setText("■ Stop" if checked else "▶ Play")
        self.runRequested.emit(checked)

    def _tap(self) -> None:
        now = time.monotonic()
        if self._taps and now - self._taps[-1] > 2.0:
            self._taps = []  # a pause starts a new count
        self._taps = (self._taps + [now])[-5:]
        if len(self._taps) >= 2:
            beat = (self._taps[-1] - self._taps[0]) / (len(self._taps) - 1)
            self.bpm.setValue(min(max(60.0 / beat, 30.0), 300.0))  # signals tempoChanged
