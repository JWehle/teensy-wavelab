"""Teensy Synth Lab: desktop control panel for the Teensy synth board.

Run:  python host/teensy_gui.py
Needs PyQt5, matplotlib, numpy, and pyserial.
"""

from __future__ import annotations

import calendar
import collections
import csv
import sys
import time
import wave
from typing import Callable, Deque, Dict, List, Optional, Set, Tuple

import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PyQt5.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QDoubleValidator, QFont, QKeyEvent, QPainter, QPalette, QPen
from PyQt5.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QFrame,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
    QDoubleSpinBox, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy,
    QSlider, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

import teensy_protocol as tp
from effects import EffectsPanel
from sequencer_panel import SequencerPanel
from envelope_filter import EnvelopeFilterPanel, envelope_curve, filter_response, voice_cutoff
from modulation import LIVE_SHAPES, ModulationTable, simulate
from teensy_protocol import Cmd, Evt, Status

ACCENT = "#4fa3ff"
HARDWARE_NOTE_COLOR = QColor("#ff9f43")
GUI_NOTE_COLOR = QColor(ACCENT)
MONO_FONT = QFont("Consolas", 10)

# Computer-keyboard piano: A W S E D F T G Y H U J K O L P ;
KEYBOARD_NOTES = {
    Qt.Key_A: 0, Qt.Key_W: 1, Qt.Key_S: 2, Qt.Key_E: 3, Qt.Key_D: 4,
    Qt.Key_F: 5, Qt.Key_T: 6, Qt.Key_G: 7, Qt.Key_Y: 8, Qt.Key_H: 9,
    Qt.Key_U: 10, Qt.Key_J: 11, Qt.Key_K: 12, Qt.Key_O: 13, Qt.Key_L: 14,
    Qt.Key_P: 15, Qt.Key_Semicolon: 16,
}


def dark_palette() -> QPalette:
    palette = QPalette()
    base, text = QColor("#1e2127"), QColor("#dcdfe4")
    palette.setColor(QPalette.Window, QColor("#272b33"))
    palette.setColor(QPalette.WindowText, text)
    palette.setColor(QPalette.Base, base)
    palette.setColor(QPalette.AlternateBase, QColor("#2c313a"))
    palette.setColor(QPalette.Text, text)
    palette.setColor(QPalette.Button, QColor("#323842"))
    palette.setColor(QPalette.ButtonText, text)
    palette.setColor(QPalette.Highlight, QColor(ACCENT))
    palette.setColor(QPalette.HighlightedText, QColor("#000000"))
    palette.setColor(QPalette.ToolTipBase, base)
    palette.setColor(QPalette.ToolTipText, text)
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#6b717d"))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#6b717d"))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor("#6b717d"))
    palette.setColor(QPalette.Disabled, QPalette.Base, QColor("#24272e"))
    return palette


def make_figure(rows: int) -> tuple:
    figure = Figure(facecolor="#1e2127", tight_layout=True)
    axes = [figure.add_subplot(rows, 1, i + 1) for i in range(rows)]
    for ax in axes:
        ax.set_facecolor("#1e2127")
        ax.tick_params(colors="#9aa0aa", labelsize=8)
        for spine in ax.spines.values():
            spine.set_color("#4b515c")
        ax.grid(True, color="#353a44", linewidth=0.6)
    canvas = FigureCanvasQTAgg(figure)
    canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
    return figure, axes, canvas


def label_axis(ax, xlabel: str, ylabel: str) -> None:
    ax.set_xlabel(xlabel, color="#9aa0aa", fontsize=8)
    ax.set_ylabel(ylabel, color="#9aa0aa", fontsize=8)


def big_label(text: str = "—") -> QLabel:
    label = QLabel(text)
    font = label.font()
    font.setPointSize(20)
    font.setBold(True)
    label.setFont(font)
    return label


def level_to_percent(level: float) -> int:
    """Maps a 0..1 audio level onto a -60..0 dBFS meter."""
    if level <= 1e-6:
        return 0
    db = 20 * np.log10(level)
    return int(max(0.0, min(100.0, (db + 60) / 60 * 100)))


class ThrottledSender:
    """Sends a fast-moving control's value at most every interval_ms: the first
    change goes out at once, and the latest value once the interval ends."""

    def __init__(self, send: Callable[[], None], interval_ms: int = 40):
        self._send = send
        self._pending = False
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._timeout)

    def trigger(self) -> None:
        if self._timer.isActive():
            self._pending = True
        else:
            self._send()
            self._timer.start()

    def busy(self) -> bool:
        """True from a send until the interval after the last one ends: the
        board's replies in that time may predate the latest value."""
        return self._timer.isActive()

    def _timeout(self) -> None:
        if self._pending:
            self._pending = False
            self._send()
            self._timer.start()


# ------------------------------------------------------------- piano -----

class PianoWidget(QWidget):
    noteOn = pyqtSignal(int)
    noteOff = pyqtSignal(int)

    def __init__(self, first_note: int = 36, last_note: int = 96):
        super().__init__()
        self.first_note, self.last_note = first_note, last_note
        self.gui_notes: Set[int] = set()
        self.hardware_notes: Set[int] = set()
        self._mouse_note: Optional[int] = None
        self.setMinimumHeight(130)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    @staticmethod
    def is_black(note: int) -> bool:
        return note % 12 in (1, 3, 6, 8, 10)

    def _white_notes(self) -> List[int]:
        return [n for n in range(self.first_note, self.last_note + 1) if not self.is_black(n)]

    def _key_rects(self) -> Dict[int, QRectF]:
        whites = self._white_notes()
        width = self.width() / len(whites)
        height = self.height()
        rects: Dict[int, QRectF] = {}
        for i, note in enumerate(whites):
            rects[note] = QRectF(i * width, 0, width, height)
        for note in range(self.first_note, self.last_note + 1):
            if self.is_black(note) and note - 1 in rects:
                left = rects[note - 1]
                rects[note] = QRectF(left.right() - width * 0.3, 0, width * 0.6, height * 0.62)
        return rects

    def note_at(self, x: float, y: float) -> Optional[int]:
        rects = self._key_rects()
        for note, rect in rects.items():  # black keys sit on top
            if self.is_black(note) and rect.contains(x, y):
                return note
        for note, rect in rects.items():
            if not self.is_black(note) and rect.contains(x, y):
                return note
        return None

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rects = self._key_rects()
        for black in (False, True):
            for note, rect in rects.items():
                if self.is_black(note) != black:
                    continue
                if note in self.gui_notes:
                    color = GUI_NOTE_COLOR
                elif note in self.hardware_notes:
                    color = HARDWARE_NOTE_COLOR
                else:
                    color = QColor("#16181d") if black else QColor("#f2f2f2")
                painter.setPen(QPen(QColor("#555b66"), 1))
                painter.setBrush(color)
                painter.drawRoundedRect(rect.adjusted(0.5, 0, -0.5, -0.5), 3, 3)
                if not black and note % 12 == 0:
                    painter.setPen(QColor("#777777"))
                    painter.drawText(rect.adjusted(0, 0, 0, -6),
                                     Qt.AlignHCenter | Qt.AlignBottom, tp.note_name(note))

    def mousePressEvent(self, event) -> None:
        self._press(self.note_at(event.x(), event.y()))

    def mouseMoveEvent(self, event) -> None:  # glissando
        note = self.note_at(event.x(), event.y())
        if note != self._mouse_note:
            self._release()
            self._press(note)

    def mouseReleaseEvent(self, event) -> None:
        self._release()

    def _press(self, note: Optional[int]) -> None:
        if note is not None:
            self._mouse_note = note
            self.noteOn.emit(note)

    def _release(self) -> None:
        if self._mouse_note is not None:
            self.noteOff.emit(self._mouse_note)
            self._mouse_note = None


class PreviewFetcher:
    """Receives one downloaded recording for the Synth tab's preview."""

    def __init__(self, tab: "SynthTab", name: str):
        self.tab, self.name = tab, name
        self.samples: Optional[np.ndarray] = None

    def download_header(self, e: Dict, name: str) -> None:
        self.samples = np.zeros(e["samples"], dtype=np.int16)

    def download_chunk(self, offset: int, raw: bytes) -> None:
        if self.samples is not None:
            chunk = np.frombuffer(raw, dtype="<i2")
            self.samples[offset:offset + len(chunk)] = chunk

    def download_end(self) -> None:
        if self.samples is not None:
            self.tab.preview_data_arrived(self.name, self.samples)
        else:
            self.download_failed()

    def download_failed(self) -> None:
        self.tab._fetching.discard(self.name)  # allow a later retry


class VoiceLeds(QWidget):
    def __init__(self, count: int = 8):
        super().__init__()
        self.count, self.sounding, self.held = count, 0, 0
        self.setFixedHeight(22)
        self.setMinimumWidth(count * 24)

    def set_masks(self, sounding: int, held: int) -> None:
        if (sounding, held) != (self.sounding, self.held):
            self.sounding, self.held = sounding, held
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for i in range(self.count):
            if self.held >> i & 1:
                color = QColor(ACCENT)
            elif self.sounding >> i & 1:
                color = QColor("#2d5f94")  # releasing
            else:
                color = QColor("#3a3f49")
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(i * 24 + 3, 3, 16, 16)


# -------------------------------------------------------------- tabs -----

class SynthTab(QWidget):
    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.octave_base = 60
        self.keys_down: Set[int] = set()
        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        layout.addLayout(top)

        sound = QGroupBox("Waveform generator  —  one carrier per voice, with optional FM and AM")
        sound_layout = QVBoxLayout(sound)
        sound_layout.addLayout(self._preset_row())
        self.modulation = ModulationTable()
        self.modulation.sectionChanged.connect(self._send_section)
        self.modulation.recordingChosen.connect(self._load_recording)
        self.modulation.message.connect(lambda text: app.statusBar().showMessage(text, 8000))
        sound_layout.addWidget(self.modulation)
        hint = QLabel("Frequency: type a value (440 Hz, 2 kHz) or pick MIDI to follow the key. "
                      "Amplitude/Index: a value, or MIDI velocity / Mod wheel to scale it by how "
                      "hard the key is struck or how far the wheel is up. FM index k bends the pitch up to ×(1+k); 8 voices share the "
                      "2.97 V output, so keep the carrier near 0.75 V for chords.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8a909b")
        sound_layout.addWidget(hint)
        top.addWidget(sound, 3)

        preview = QGroupBox("Output preview")
        preview_layout = QVBoxLayout(preview)
        self.preview_note, self.preview_velocity = 69, 100
        self._fetching: Set[str] = set()
        self.preview_label = QLabel()
        preview_layout.addWidget(self.preview_label)
        self.preview_figure, (self.preview_ax,), canvas = make_figure(1)
        canvas.setMinimumSize(320, 220)
        preview_layout.addWidget(canvas)
        top.addWidget(preview, 2)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(60)
        self._preview_timer.timeout.connect(self.draw_preview)
        self.modulation.sectionChanged.connect(lambda *_: self._preview_timer.start())

        shaping = QHBoxLayout()
        layout.addLayout(shaping)
        self.shape = EnvelopeFilterPanel()
        self._envelope_sender = ThrottledSender(
            lambda: app.send(Cmd.SET_ENVELOPE, **self.shape.envelope()))
        self._filter_sender = ThrottledSender(
            lambda: app.send(Cmd.SET_FILTER, **self.shape.filter()))
        self.shape.envelopeChanged.connect(self._envelope_sender.trigger)
        self.shape.filterChanged.connect(self._filter_sender.trigger)
        for signal in (self.shape.envelopeChanged, self.shape.filterChanged):
            signal.connect(lambda: self._shape_timer.start())
        shaping.addWidget(self.shape, 3)
        shape_preview = QGroupBox("Envelopes and filter response")
        shape_layout = QVBoxLayout(shape_preview)
        self.shape_figure, self.shape_axes, canvas = make_figure(2)
        canvas.setMinimumSize(320, 260)
        shape_layout.addWidget(canvas)
        shaping.addWidget(shape_preview, 2)
        self._shape_timer = QTimer(self)
        self._shape_timer.setSingleShot(True)
        self._shape_timer.setInterval(60)
        self._shape_timer.timeout.connect(self.draw_shape)

        middle = QHBoxLayout()
        layout.addLayout(middle)
        tests = QGroupBox("Test sounds")
        tests_layout = QHBoxLayout(tests)
        buttons = [("Tone (A4)", tp.TestSound.TONE), ("Chord", tp.TestSound.CHORD),
                   ("Left only", tp.TestSound.LEFT), ("Right only", tp.TestSound.RIGHT),
                   ("Sweep 20 Hz–20 kHz", tp.TestSound.SWEEP)]
        for i, (text, kind) in enumerate(buttons):
            button = QPushButton(text)
            button.clicked.connect(lambda _, k=kind: app.send(Cmd.TEST_SOUND, kind=int(k)))
            tests_layout.addWidget(button)
        stop = QPushButton("Stop all sound")
        stop.clicked.connect(lambda: app.send(Cmd.STOP_AUDIO))
        tests_layout.addWidget(stop)
        tests_layout.addSpacing(16)
        tests_layout.addWidget(QLabel("Voices"))
        self.voice_leds = VoiceLeds()
        tests_layout.addWidget(self.voice_leds)
        middle.addWidget(tests)

        piano_box = QGroupBox("Keyboard  —  click, drag, or type A W S E D F T G Y H U J K O L P ;")
        piano_layout = QVBoxLayout(piano_box)
        controls = QHBoxLayout()
        self.octave_label = QLabel()
        down, up = QPushButton("Octave −"), QPushButton("Octave +")
        down.clicked.connect(lambda: self._shift_octave(-12))
        up.clicked.connect(lambda: self._shift_octave(12))
        controls.addWidget(down)
        controls.addWidget(up)
        controls.addWidget(self.octave_label)
        controls.addStretch()
        controls.addWidget(QLabel("On-screen velocity"))
        self.gui_velocity = QSlider(Qt.Horizontal)
        self.gui_velocity.setRange(1, 127)
        self.gui_velocity.setValue(100)
        self.gui_velocity.setFixedWidth(160)
        controls.addWidget(self.gui_velocity)
        legend = QLabel(f"<span style='color:{ACCENT}'>■</span> on-screen  "
                        f"<span style='color:{HARDWARE_NOTE_COLOR.name()}'>■</span> MIDI keyboard")
        controls.addWidget(legend)
        piano_layout.addLayout(controls)
        piano_layout.addLayout(self._midi_controls())
        self.piano = PianoWidget()
        self.piano.setFocusPolicy(Qt.ClickFocus)  # take typing keys back from the table
        self.piano.noteOn.connect(self.gui_note_on)
        self.piano.noteOff.connect(self.gui_note_off)
        piano_layout.addWidget(self.piano)
        layout.addWidget(piano_box)
        self._shift_octave(0)

        monitor = QGroupBox("MIDI monitor (DIN input and on-screen wheels)")
        monitor_layout = QVBoxLayout(monitor)
        self.midi_log = QPlainTextEdit()
        self.midi_log.setReadOnly(True)
        self.midi_log.setFont(MONO_FONT)
        self.midi_log.setMaximumBlockCount(500)
        monitor_layout.addWidget(self.midi_log)
        clear = QPushButton("Clear")
        clear.clicked.connect(self.midi_log.clear)
        monitor_layout.addWidget(clear, alignment=Qt.AlignRight)
        layout.addWidget(monitor, 1)
        # A moving wheel sends hundreds of messages a second: add them to the
        # log in batches.
        self._midi_lines: List[str] = []
        self._midi_log_timer = QTimer(self)
        self._midi_log_timer.setSingleShot(True)
        self._midi_log_timer.setInterval(50)
        self._midi_log_timer.timeout.connect(self._flush_midi_log)

    # ----- presets -----

    def _preset_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(QLabel("Preset"))
        self.preset_box = QComboBox()
        self.preset_box.setEditable(True)
        self.preset_box.setInsertPolicy(QComboBox.NoInsert)
        self.preset_box.setMinimumWidth(220)
        self.preset_box.lineEdit().setPlaceholderText("type a name to save")
        self.preset_box.lineEdit().setMaxLength(tp.PRESET_NAME_MAX)
        self.preset_box.setToolTip("Pick a preset to load it, or type a new name and press Save.")
        self.preset_box.activated.connect(lambda _: self._load_preset(only_known=True))
        row.addWidget(self.preset_box)
        for text, slot in (("Save", self._save_preset), ("Load", self._load_preset),
                           ("Delete", self._delete_preset)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        note = QLabel("Saved on the SD card. The current settings also save themselves and "
                      "come back at power-up.")
        note.setStyleSheet("color: #8a909b")
        row.addWidget(note, 1)
        self._preset_names: List[str] = []
        self._incoming_presets: List[str] = []
        self._preset_action: Optional[Tuple[int, str]] = None
        return row

    def _preset_name(self) -> Optional[str]:
        name = self.preset_box.currentText().strip()
        if not tp.valid_preset_name(name):
            self.app.statusBar().showMessage(
                "Preset names: 1–31 letters, digits, spaces, - _ ( )", 6000)
            return None
        return name

    def _save_preset(self) -> None:
        name = self._preset_name()
        if name is None:
            return
        if name in self._preset_names and QMessageBox.question(
                self, "Replace preset", f"Replace the preset “{name}” with the current "
                "settings?") != QMessageBox.Yes:
            return
        self._preset_action = (Cmd.SAVE_PRESET, name)
        self.app.send(Cmd.SAVE_PRESET, name=name)
        self.app.send(Cmd.LIST_PRESETS)

    def _load_preset(self, only_known: bool = False) -> None:
        name = self.preset_box.currentText().strip()
        if only_known and name not in self._preset_names:
            return
        if self._preset_name() is None:
            return
        self._preset_action = (Cmd.LOAD_PRESET, name)
        self.app.send(Cmd.LOAD_PRESET, name=name)

    def _delete_preset(self) -> None:
        name = self._preset_name()
        if name is None or QMessageBox.question(
                self, "Delete preset", f"Delete the preset “{name}” from the SD card?"
        ) != QMessageBox.Yes:
            return
        self._preset_action = (Cmd.DELETE_PRESET, name)
        self.app.send(Cmd.DELETE_PRESET, name=name)
        self.app.send(Cmd.LIST_PRESETS)

    def preset_entry(self, e: Dict) -> None:
        self._incoming_presets.append(e["name"])

    def preset_list_end(self, e: Dict) -> None:
        self._preset_names = sorted(self._incoming_presets, key=str.lower)
        self._incoming_presets = []
        text = self.preset_box.currentText()
        self.preset_box.blockSignals(True)
        self.preset_box.clear()
        self.preset_box.addItems(self._preset_names)
        self.preset_box.setEditText(text)
        self.preset_box.blockSignals(False)
        if not e["card_present"]:
            self.preset_box.lineEdit().setPlaceholderText("no SD card")

    def preset_ack(self, command: int, status: int) -> None:
        """Reports the result of this tab's last preset command."""
        if self._preset_action is None or self._preset_action[0] != command:
            return
        name = self._preset_action[1]
        self._preset_action = None
        if status == Status.OK:
            verb = {Cmd.SAVE_PRESET: "Saved", Cmd.LOAD_PRESET: "Loaded",
                    Cmd.DELETE_PRESET: "Deleted"}[command]
            self.app.statusBar().showMessage(f"{verb} preset “{name}”", 4000)
            if command == Cmd.DELETE_PRESET:
                self.preset_box.setEditText("")
        elif command == Cmd.LOAD_PRESET and status == Status.FAILED:
            self.app.statusBar().showMessage(
                f"Loaded preset “{name}”, but some values were out of range and kept", 8000)
        elif command == Cmd.LOAD_PRESET and status == Status.BAD_REQUEST:
            self.app.statusBar().showMessage(
                f"“{name}” is damaged or from another firmware version", 8000)

    def _midi_controls(self) -> QHBoxLayout:
        """Pitch bend and mod wheels, sustain pedal, and MIDI options."""
        row = QHBoxLayout()
        row.addWidget(QLabel("Pitch bend"))
        self.bend = QSlider(Qt.Horizontal)
        self.bend.setRange(-8192, 8191)
        self.bend.setFixedWidth(180)
        self.bend.setPageStep(0)  # drag it: clicking the groove would leave it bent
        self.bend.setToolTip("Drag it; it springs back to center when released, like a "
                             "pitch wheel.")
        self._bend_sender = ThrottledSender(
            lambda: self._inject(0xE0, (self.bend.value() + 8192) & 0x7F,
                                 (self.bend.value() + 8192) >> 7), 10)
        self.bend.valueChanged.connect(self._bend_sender.trigger)
        self.bend.sliderReleased.connect(lambda: self.bend.setValue(0))
        row.addWidget(self.bend)
        self.bend_label = QLabel()
        self.bend_label.setMinimumWidth(70)
        self.bend.valueChanged.connect(self._show_bend)
        row.addWidget(self.bend_label)

        row.addSpacing(12)
        row.addWidget(QLabel("Mod wheel"))
        self.mod_wheel = QSlider(Qt.Horizontal)
        self.mod_wheel.setRange(0, 127)
        self.mod_wheel.setFixedWidth(140)
        self.mod_wheel.setToolTip("CC1. Scales any column whose Amplitude/Index is set to "
                                  "'Mod wheel'.")
        self._mod_sender = ThrottledSender(
            lambda: self._inject(0xB0, 1, self.mod_wheel.value()), 10)
        self.mod_wheel.valueChanged.connect(self._mod_sender.trigger)
        row.addWidget(self.mod_wheel)
        self.mod_label = QLabel("0")
        self.mod_label.setMinimumWidth(28)
        self.mod_wheel.valueChanged.connect(lambda v: self.mod_label.setText(str(v)))
        row.addWidget(self.mod_label)

        row.addSpacing(12)
        self.sustain = QPushButton("Sustain pedal")
        self.sustain.setCheckable(True)
        self.sustain.setStyleSheet(f"QPushButton:checked {{ background: {ACCENT}; color: black; }}")
        self.sustain.setToolTip("CC64. Lights up while a pedal on the MIDI keyboard is down, "
                                "too. Hold the space bar for it while typing notes.")
        self.sustain.toggled.connect(lambda down: self._inject(0xB0, 64, 127 if down else 0))
        row.addWidget(self.sustain)

        row.addStretch()
        row.addWidget(QLabel("Bend range ±"))
        self.bend_range = QSpinBox()
        self.bend_range.setRange(0, 24)
        self.bend_range.setValue(2)
        self.bend_range.setSuffix(" st")
        self.bend_range.setToolTip("Semitones the pitch wheel bends each way.")
        row.addWidget(self.bend_range)
        row.addWidget(QLabel("MIDI channel"))
        self.midi_channel = QComboBox()
        self.midi_channel.addItems(["All"] + [str(c) for c in range(1, 17)])
        self.midi_channel.setToolTip("Which DIN MIDI channel plays the synth. The monitor "
                                     "still shows every channel.")
        row.addWidget(self.midi_channel)
        self._options_sender = ThrottledSender(
            lambda: self.app.send(Cmd.SET_MIDI_OPTIONS, bend_range=self.bend_range.value(),
                                  midi_channel=self.midi_channel.currentIndex()))
        self.bend_range.valueChanged.connect(self._options_sender.trigger)
        self.midi_channel.currentIndexChanged.connect(self._options_sender.trigger)
        self._show_bend(0)
        return row

    def _show_bend(self, value: int) -> None:
        semitones = value / 8192 * self.bend_range.value()
        self.bend_label.setText(f"{semitones:+.2f} st")

    def _inject(self, kind: int, data1: int, data2: int) -> None:
        """Sends an on-screen controller as a MIDI message on the synth's channel."""
        channel = max(self.midi_channel.currentIndex(), 1) - 1
        self.app.send(Cmd.MIDI_INJECT, status=kind | channel, data1=data1, data2=data2)

    @staticmethod
    def _set_quietly(widget: QWidget, setter: Callable[[], None]) -> None:
        widget.blockSignals(True)
        setter()
        widget.blockSignals(False)

    def _flush_midi_log(self) -> None:
        if self._midi_lines:
            self.midi_log.appendPlainText("\n".join(self._midi_lines))
            self._midi_lines.clear()

    def _shift_octave(self, delta: int) -> None:
        self.octave_base = max(24, min(96, self.octave_base + delta))
        self.octave_label.setText(f"Typing keys start at {tp.note_name(self.octave_base)}")

    def _send_section(self, section: int, values: Dict) -> None:
        self.app.send(Cmd.SET_MODULATION, section=section, **values)

    def apply_settings(self, s: Dict) -> None:
        # While a control is moving, the board's reply to an earlier value would snap the
        # other sliders back; the reply to the last send updates them afterwards.
        if not (self._envelope_sender.busy() or self._filter_sender.busy()):
            self.shape.apply(s)  # quietly: the board's own settings don't echo back to it
            self.draw_shape()
        self._set_quietly(self.bend_range, lambda: self.bend_range.setValue(s["bend_range"]))
        self._set_quietly(self.midi_channel,
                          lambda: self.midi_channel.setCurrentIndex(s["midi_channel"]))
        self._show_bend(self.bend.value())
        self.modulation.apply(s["sections"])
        for section in s["sections"]:
            self._fetch_for_preview(section["recording_name"])
        self.draw_preview()

    def _load_recording(self, section: int, name: str) -> None:
        self.app.send(Cmd.LOAD_SECTION_RECORDING, section=section, name=name)
        self._fetch_for_preview(name)

    def _fetch_for_preview(self, name: str) -> None:
        """Downloads a column's recording once, so the preview can draw it."""
        if name and name not in self.modulation.recording_data and name not in self._fetching:
            self._fetching.add(name)
            self.app.request_download(name, PreviewFetcher(self, name))

    def preview_data_arrived(self, name: str, samples: np.ndarray) -> None:
        self._fetching.discard(name)
        # The board scales a loaded recording's peak to full scale.
        peak = max(1, int(np.abs(samples.astype(np.int32)).max())) if len(samples) else 1
        self.modulation.recording_data[name] = (samples.astype(np.int32) * 32767 // peak)
        self._preview_timer.start()

    def set_preview_note(self, note: int, velocity: int) -> None:
        if (note, velocity) != (self.preview_note, self.preview_velocity):
            self.preview_note, self.preview_velocity = note, velocity
            self._preview_timer.start()
            self._shape_timer.start()

    def draw_shape(self) -> None:
        """Volume level and filter cutoff over one held note, and the filter's response."""
        env, f = self.shape.envelope(), self.shape.filter()
        filter_on = f["type"] != tp.FilterType.OFF
        held = max(env["attack_ms"] + env["decay_ms"],
                   (f["attack_ms"] + f["decay_ms"]) if filter_on else 0) + 250
        t, volume = envelope_curve(env["attack_ms"], env["decay_ms"], env["sustain"],
                                   env["release_ms"], held)
        top, bottom = self.shape_axes
        for ax in self.shape_figure.axes[2:]:
            ax.remove()  # the cutoff axis from the last drawing
        for ax in (top, bottom):
            ax.clear()
            ax.grid(True, color="#353a44", linewidth=0.6)
        scale, unit = (1e-3, "s") if t[-1] >= 2000 else (1, "ms")
        top.plot(t * scale, volume, color=ACCENT, linewidth=1.2, label="volume")
        top.axvline(held * scale, color="#6b717c", linewidth=0.8, linestyle=":")
        top.set_ylim(0, 1.05)
        top.set_xlim(0, t[-1] * scale)
        label_axis(top, f"time ({unit}) · key up at the dotted line", "volume")
        note, velocity = self.preview_note, self.preview_velocity
        freqs = np.geomspace(20, 20000, 300)
        if filter_on:
            _, level = envelope_curve(f["attack_ms"], f["decay_ms"], f["sustain"],
                                      f["release_ms"], held, len(t))
            cutoffs = [voice_cutoff(f, note, velocity, x) for x in level]
            right = top.twinx()
            right.plot(t * scale, cutoffs, color="#ff9f43", linewidth=1.2)
            right.set_yscale("log")
            right.set_ylim(20, 20000)
            right.tick_params(colors="#ff9f43", labelsize=8)
            right.set_ylabel("cutoff (Hz)", color="#ff9f43", fontsize=8)
            for label, x, style in (("at the envelope's peak", 1.0, "-"),
                                    ("while held", f["sustain"], "--")):
                bottom.semilogx(freqs, filter_response(f, voice_cutoff(f, note, velocity, x),
                                                       freqs),
                                color="#ff9f43", linewidth=1.0, linestyle=style, label=label)
            bottom.legend(loc="lower left", fontsize=7, facecolor="#1e2127",
                          labelcolor="#9aa0aa", edgecolor="#4b515c")
        else:
            bottom.semilogx(freqs, np.zeros_like(freqs), color="#6b717c", linewidth=1.0)
        bottom.set_xlim(20, 20000)
        bottom.set_ylim(-48, 24)
        label_axis(bottom, f"frequency (Hz) · {tp.note_name(note)} at velocity {velocity}",
                   "filter (dB)")
        self.shape_figure.canvas.draw_idle()

    def draw_preview(self) -> None:
        sections = [self.modulation.section_for_preview(i) for i in range(3)]
        t, volts, envelope = simulate(sections, self.preview_note, self.preview_velocity)
        ax = self.preview_ax
        ax.clear()
        ax.set_facecolor("#1e2127")
        ax.grid(True, color="#353a44", linewidth=0.6)
        scale, unit = (1e3, "ms") if t[-1] < 1 else (1, "s")
        ax.plot(t * scale, volts, color=ACCENT, linewidth=0.7)
        if sections[2]["enabled"]:
            offset = sections[0]["offset"]
            ax.plot(t * scale, offset + envelope, color="#ff9f43", linewidth=0.8, alpha=0.8)
            ax.plot(t * scale, offset - envelope, color="#ff9f43", linewidth=0.8, alpha=0.8)
        limit = max(0.1, float(np.max(np.abs(volts))) * 1.15)
        ax.set_ylim(-limit, limit)
        ax.set_xlim(0, t[-1] * scale)
        label_axis(ax, f"time ({unit})", "volts at DAC")
        self.preview_figure.canvas.draw_idle()
        live = [name for name, s in zip(("carrier", "FM", "AM"), sections)
                if s["enabled"] and s["shape"] in LIVE_SHAPES]
        note = (f"  ·  live {', '.join(live)} input not shown" if live else "")
        if any(s["enabled"] and s["level_source"] == tp.LevelSource.MOD_WHEEL for s in sections):
            note += "  ·  mod wheel fully up"
        self.preview_label.setText(
            f"One voice playing {tp.note_name(self.preview_note)} at velocity "
            f"{self.preview_velocity} (last key played), before the envelope{note}")

    def gui_note_on(self, note: int) -> None:
        self.piano.gui_notes.add(note)
        self.piano.update()
        self.app.send(Cmd.NOTE_ON, note=note, velocity=self.gui_velocity.value())
        self.set_preview_note(note, self.gui_velocity.value())

    def gui_note_off(self, note: int) -> None:
        self.piano.gui_notes.discard(note)
        self.piano.update()
        self.app.send(Cmd.NOTE_OFF, note=note)

    def key_event(self, event: QKeyEvent, pressed: bool) -> bool:
        if event.key() == Qt.Key_Space:
            if not event.isAutoRepeat():
                self.sustain.setChecked(pressed)
            return True
        offset = KEYBOARD_NOTES.get(event.key())
        if offset is None or event.isAutoRepeat():
            return offset is not None
        note = self.octave_base + offset
        if pressed and note not in self.keys_down:
            self.keys_down.add(note)
            self.gui_note_on(note)
        elif not pressed and note in self.keys_down:
            self.keys_down.discard(note)
            self.gui_note_off(note)
        return True

    def midi_message(self, e: Dict) -> None:
        status, d1, d2 = e["status"], e["data1"], e["data2"]
        kind = status & 0xF0
        channel = self.midi_channel.currentIndex()
        ours = channel == 0 or (status & 0x0F) == channel - 1
        if kind == 0x90 and d2 > 0:
            self.piano.hardware_notes.add(d1)
            self.piano.update()
            self.set_preview_note(d1, d2)
        elif kind in (0x80, 0x90):
            self.piano.hardware_notes.discard(d1)
            self.piano.update()
        elif ours and kind == 0xE0 and not self.bend.isSliderDown():
            value = (d2 << 7 | d1) - 8192
            self._set_quietly(self.bend, lambda: self.bend.setValue(value))
            self._show_bend(value)
        elif ours and kind == 0xB0 and d1 == 1 and not self.mod_wheel.isSliderDown():
            self._set_quietly(self.mod_wheel, lambda: self.mod_wheel.setValue(d2))
            self.mod_label.setText(str(d2))
        elif ours and kind == 0xB0 and d1 == 64:
            self._set_quietly(self.sustain, lambda: self.sustain.setChecked(d2 >= 64))
        elif ours and kind == 0xB0 and d1 == 121:
            for widget, value in ((self.bend, 0), (self.mod_wheel, 0)):
                self._set_quietly(widget, lambda w=widget, v=value: w.setValue(v))
            self._set_quietly(self.sustain, lambda: self.sustain.setChecked(False))
            self._show_bend(0)
            self.mod_label.setText("0")
        self._midi_lines.append(f"{time.strftime('%H:%M:%S')}  "
                                f"{tp.describe_midi(status, d1, d2)}")
        if not self._midi_log_timer.isActive():
            self._midi_log_timer.start()


class RecorderTab(QWidget):
    AUTO_DOWNLOAD_SECONDS = 60
    COLUMNS = ["Name", "Length", "Recorded", "Size"]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.samples: Optional[np.ndarray] = None
        self.sample_rate = 44100
        self.samples_name = ""
        self._download: Optional[np.ndarray] = None
        self._download_name = ""
        self._download_received = 0
        self._entries: List[Dict] = []
        self._select_after_list: Optional[str] = None
        layout = QVBoxLayout(self)

        record_box = QGroupBox("Record to the SD card")
        record_row = QHBoxLayout(record_box)
        self.source = QComboBox()
        self.source.addItem("Microphone", int(tp.RecordSource.MICROPHONE))
        self.source.addItem("Synth output (resample)", int(tp.RecordSource.SYNTH))
        self.source.setToolTip(
            "Synth output records what you play, after the effects and limiter, starting "
            "exactly at the first sound (no silence before it). Record 1 s or less of a note "
            "and it can be loaded as a Recording waveform, like a sampler.")
        record_row.addWidget(self.source)
        record_row.addWidget(QLabel("Length"))
        self.length_edit = QLineEdit()
        self.length_edit.setPlaceholderText("until Stop")
        self.length_edit.setValidator(QDoubleValidator(0.1, 43200, 2, self))
        self.length_edit.setFixedWidth(90)
        self.length_edit.setToolTip("Seconds to record. Leave empty to record until you press Stop.")
        self.length_edit.returnPressed.connect(self.start_recording)
        record_row.addWidget(self.length_edit)
        record_row.addWidget(QLabel("s"))
        self.record_button = QPushButton("● Record")
        self.record_button.clicked.connect(self.start_recording)
        stop = QPushButton("■ Stop")
        stop.clicked.connect(lambda: app.send(Cmd.STOP_AUDIO))
        record_row.addWidget(self.record_button)
        record_row.addWidget(stop)
        self.progress = QProgressBar()
        self.progress.setFormat("idle")
        self.progress.setValue(0)
        self.progress.setMinimumWidth(260)
        record_row.addWidget(self.progress, 2)
        meters = QGridLayout()
        self.peak_meter = QProgressBar()
        self.rms_meter = QProgressBar()
        self.analog_meter = QProgressBar()
        for row, (name, meter) in enumerate((("Mic peak", self.peak_meter),
                                             ("Mic RMS", self.rms_meter),
                                             ("A0 peak", self.analog_meter))):
            meter.setRange(0, 100)
            meter.setTextVisible(True)
            meter.setFormat("")
            meters.addWidget(QLabel(name), row, 0)
            meters.addWidget(meter, row, 1)
        record_row.addLayout(meters, 1)
        layout.addWidget(record_box)

        files_box = QGroupBox("Recordings on the SD card")
        files_layout = QVBoxLayout(files_box)
        self.card_label = QLabel("SD card: —")
        files_layout.addWidget(self.card_label)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in range(1, len(self.COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.table.setSortingEnabled(True)
        self.table.doubleClicked.connect(lambda _: self.play_selected())
        self.table.itemSelectionChanged.connect(self._update_buttons)
        files_layout.addWidget(self.table)

        buttons = QHBoxLayout()
        self.play_button = QPushButton("▶ Play on board")
        self.download_button = QPushButton("⇩ Download && view")
        self.save_button = QPushButton("Save WAV to PC…")
        self.delete_button = QPushButton("Delete…")
        refresh = QPushButton("↻ Refresh")
        self.play_button.clicked.connect(self.play_selected)
        self.download_button.clicked.connect(self.download_selected)
        self.save_button.clicked.connect(self.save_selected)
        self.delete_button.clicked.connect(self.delete_selected)
        refresh.clicked.connect(self.refresh_list)
        for widget in (self.play_button, self.download_button, self.save_button,
                       self.delete_button, refresh):
            buttons.addWidget(widget)
        buttons.addStretch()
        self.auto_download = QCheckBox(
            f"Download new recordings automatically (up to {self.AUTO_DOWNLOAD_SECONDS} s)")
        self.auto_download.setChecked(True)
        buttons.addWidget(self.auto_download)
        files_layout.addLayout(buttons)
        layout.addWidget(files_box, 2)

        self.info = QLabel("Select a recording and press Download & view to plot it.")
        self.info.setFont(MONO_FONT)
        layout.addWidget(self.info)
        self.figure, (self.wave_ax, self.spectrum_ax), canvas = make_figure(2)
        label_axis(self.wave_ax, "time (s)", "level")
        label_axis(self.spectrum_ax, "frequency (Hz)", "dB")
        layout.addWidget(canvas, 3)
        self.canvas = canvas
        self._save_after_download = False
        self._update_buttons()

    # ----- commands -----

    def start_recording(self) -> None:
        text = self.length_edit.text().strip()
        if text:
            try:
                seconds = float(text)
            except ValueError:
                seconds = -1
            if not 0.1 <= seconds <= 43200:
                QMessageBox.warning(self, "Recording length",
                                    "Enter a length from 0.1 to 43200 seconds, or leave it "
                                    "empty to record until you press Stop.")
                return
        else:
            seconds = 0
        # The board names the file from this clock (local time).
        local_time = calendar.timegm(time.localtime())
        self.app.send(Cmd.RECORD_START, duration_ms=int(round(seconds * 1000)),
                      local_time=local_time, source=self.source.currentData())

    def selected_name(self) -> Optional[str]:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        return self.table.item(rows[0].row(), 0).text()

    def _update_buttons(self) -> None:
        selected = self.selected_name() is not None
        for button in (self.play_button, self.download_button, self.save_button,
                       self.delete_button):
            button.setEnabled(selected)

    def refresh_list(self) -> None:
        self._entries = []
        self.app.send(Cmd.LIST_RECORDINGS)

    def play_selected(self) -> None:
        name = self.selected_name()
        if name:
            self.app.send(Cmd.PLAY_FILE, name=name)

    def download_selected(self, save: bool = False) -> None:
        name = self.selected_name()
        if name:
            self._save_after_download = save
            self.app.request_download(name, self)

    def save_selected(self) -> None:
        name = self.selected_name()
        if name and self.samples is not None and self.samples_name == name:
            self.save_wav()
        else:
            self.download_selected(save=True)

    def delete_selected(self) -> None:
        name = self.selected_name()
        if name and QMessageBox.question(
                self, "Delete recording", f"Delete {name} from the SD card?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.app.send(Cmd.DELETE_RECORDING, name=name)
            self.refresh_list()

    # ----- events -----

    def telemetry(self, t: Dict) -> None:
        mode = t["audio_mode"]
        target = t["target_samples"]
        rate = self.sample_rate or 44100
        if mode == tp.AudioMode.RECORDING:
            done = t["recorded_samples"] / rate
            if target:
                self.progress.setValue(int(100 * t["recorded_samples"] / target))
                self.progress.setFormat(f"● recording  {done:.1f} / {target / rate:.1f} s")
            else:
                self.progress.setValue(100)
                self.progress.setFormat(f"● recording  {done:.1f} s — press Stop to finish")
        elif mode == tp.AudioMode.PLAYING:
            self.progress.setValue(int(100 * t["playback_position"] / max(1, target)))
            self.progress.setFormat(f"▶ playing  {t['playback_position'] / rate:.1f} / "
                                    f"{target / rate:.1f} s")
        elif mode == tp.AudioMode.TEST_SOUND:
            self.progress.setFormat("test sound playing")
        elif self._download is None:
            self.progress.setValue(0)
            self.progress.setFormat("idle")
        for meter, level in ((self.peak_meter, t["mic_peak"]), (self.rms_meter, t["mic_rms"]),
                             (self.analog_meter, t["analog_peak"])):
            meter.setValue(level_to_percent(level))
            meter.setFormat(f"{20 * np.log10(level):.0f} dBFS" if level > 1e-6 else "−∞")

    def recording_started(self, e: Dict) -> None:
        if self.source.currentData() == tp.RecordSource.SYNTH:
            self.info.setText(f"Recording to {e['name']}: starts when the synth makes a sound. "
                              f"Play a note (MIDI keyboard, or the Synth tab).")
        else:
            self.info.setText(f"Recording to {e['name']} …")

    def recording_done(self, e: Dict) -> None:
        result = tp.RecordingResult(e["result"])
        seconds = e["samples"] / 44100
        if e["samples"] == 0 and result != tp.RecordingResult.NO_MIC_DATA:
            self.info.setText("Nothing recorded: the synth made no sound before Stop.")
            self.progress.setFormat("idle")
            return
        if result == tp.RecordingResult.NO_MIC_DATA:
            self.info.setText("Recording failed: no I2S data from the microphone. "
                              "Check SD → pin 8, SCK → 21, WS → 20.")
            return
        peak_db = 20 * np.log10(max(e["peak"], 1) / 32768)
        text = (f"Saved {e['name']}  {seconds:.2f} s   peak {e['peak']} ({peak_db:.1f} dBFS)   "
                f"rms {e['rms']:.1f}")
        if result == tp.RecordingResult.CARD_ERROR:
            text = "SD card error (full or removed?) — kept what was written.  " + text
        if e["dropped_blocks"]:
            text += f"   ⚠ {e['dropped_blocks']} blocks lost (card too slow)"
        self.info.setText(text)
        self.progress.setValue(100)
        self.progress.setFormat("saved")
        self._select_after_list = e["name"]
        self.refresh_list()
        if (self.auto_download.isChecked() and e["samples"]
                and seconds <= self.AUTO_DOWNLOAD_SECONDS):
            self._save_after_download = False
            self.app.request_download(e["name"], self)

    def recording_entry(self, e: Dict) -> None:
        self._entries.append(e)

    def list_end(self, e: Dict) -> None:
        if not e["card_present"]:
            self.card_label.setText("SD card: not found — insert a card in the Teensy's "
                                    "built-in slot, then press Refresh.")
        else:
            free = (f"{e['free_bytes'] / 1e9:.2f} GB free of " if e["free_bytes"] else "")
            self.card_label.setText(f"SD card: {free}{e['total_bytes'] / 1e9:.2f} GB  ·  "
                                    f"{e['count']} recording(s) in /recordings")
        keep = self._select_after_list or self.selected_name()
        self._select_after_list = None
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        for entry in self._entries:
            row = self.table.rowCount()
            self.table.insertRow(row)
            rate = entry["sample_rate"]
            if rate:
                seconds = entry["samples"] / rate
                length = f"{seconds:.1f} s" if seconds < 60 else \
                    f"{int(seconds // 60)}:{seconds % 60:04.1f}"
                if rate != 44100:
                    length += f"  ({rate} Hz: can't play)"
            else:
                seconds, length = 0, "not a 16-bit WAV"
            created = (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(entry["created"]))
                       if entry["created"] else "")
            values = [(entry["name"], entry["name"]), (length, seconds),
                      (created, entry["created"]), (f"{entry['bytes'] / 1e6:.2f} MB",
                                                    entry["bytes"])]
            for column, (text, key) in enumerate(values):
                item = SortableItem(text, key)
                if column:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(row, column, item)
        self.table.setSortingEnabled(True)
        self.table.sortItems(2, Qt.DescendingOrder)  # newest first
        self.app.synth.modulation.set_available(self._entries)
        self._entries = []
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).text() == keep:
                self.table.selectRow(row)
                break
        self._update_buttons()

    def download_header(self, e: Dict, name: str) -> None:
        self._download_name = name
        self.sample_rate = e["sample_rate"]
        self._download = np.zeros(e["samples"], dtype=np.int16)
        self._download_received = 0
        self.progress.setValue(0)
        self.progress.setFormat("⇩ downloading… %p%")

    def download_chunk(self, offset: int, raw: bytes) -> None:
        if self._download is not None:
            chunk = np.frombuffer(raw, dtype="<i2")
            self._download[offset:offset + len(chunk)] = chunk
            self._download_received += len(chunk)
            if self._download_received % 65536 < len(chunk):
                self.progress.setValue(int(100 * self._download_received /
                                           max(1, len(self._download))))

    def download_failed(self) -> None:
        self._download = None
        self._save_after_download = False
        self.progress.setFormat("download failed")

    def download_end(self) -> None:
        if self._download is None:
            return
        self.samples, self._download = self._download, None
        self.samples_name = self._download_name
        self.progress.setValue(100)
        self.progress.setFormat("downloaded")
        self.plot()
        if self._save_after_download:
            self._save_after_download = False
            self.save_wav()

    def plot(self) -> None:
        samples = self.samples.astype(np.float32) / 32768
        t = np.arange(len(samples)) / self.sample_rate
        self.wave_ax.clear()
        self.spectrum_ax.clear()
        for ax in (self.wave_ax, self.spectrum_ax):
            ax.grid(True, color="#353a44", linewidth=0.6)
        if len(samples) < 2:
            self.canvas.draw_idle()
            return
        step = max(1, len(samples) // 20000)  # plenty of points for the screen
        self.wave_ax.plot(t[::step], samples[::step], color=ACCENT, linewidth=0.6)
        peak = max(np.abs(samples).max(), 1e-4)
        self.wave_ax.set_ylim(-peak * 1.1, peak * 1.1)
        self.wave_ax.set_xlim(0, t[-1])
        self.wave_ax.set_title(self.samples_name, color="#9aa0aa", fontsize=9)
        label_axis(self.wave_ax, "time (s)", "level (zoomed to peak)")

        # Average the spectra of up to 64 segments, so long files stay quick.
        segment = min(len(samples), 65536)
        starts = np.linspace(0, len(samples) - segment, min(64, max(1, len(samples) // segment)))
        window = np.hanning(segment)
        power = np.zeros(segment // 2 + 1)
        for start in starts.astype(int):
            piece = samples[start:start + segment]
            power += np.abs(np.fft.rfft((piece - piece.mean()) * window)) ** 2
        spectrum = np.sqrt(power)
        freqs = np.fft.rfftfreq(segment, 1 / self.sample_rate)
        db = 20 * np.log10(spectrum / max(spectrum.max(), 1e-12) + 1e-12)
        self.spectrum_ax.semilogx(freqs[1:], db[1:], color="#ff9f43", linewidth=0.6)
        self.spectrum_ax.set_xlim(20, self.sample_rate / 2)
        self.spectrum_ax.set_ylim(-100, 5)
        above = freqs > 50
        dominant = freqs[above][np.argmax(spectrum[above])]
        self.spectrum_ax.set_title(f"spectrum — strongest component {dominant:.0f} Hz",
                                   color="#9aa0aa", fontsize=9)
        label_axis(self.spectrum_ax, "frequency (Hz)", "dB re. peak")
        self.canvas.draw_idle()

    def save_wav(self) -> None:
        if self.samples is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save recording", self.samples_name or "recording.wav", "WAV files (*.wav)")
        if path:
            with wave.open(path, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(self.sample_rate)
                wav.writeframes(self.samples.astype("<i2").tobytes())
            self.app.statusBar().showMessage(f"Saved {path}", 5000)


class SortableItem(QTableWidgetItem):
    """Table cell that sorts by a hidden key (seconds, bytes, time) instead of its text."""

    def __init__(self, text: str, key):
        super().__init__(text)
        self.key = key

    def __lt__(self, other) -> bool:
        if isinstance(other, SortableItem):
            return self.key < other.key
        return super().__lt__(other)


class LatencyTab(QWidget):
    """Live estimate of the delay from pressing a key to hearing it.

    The firmware measures its own part on every note (note-on handled to the
    note's first sample entering the DAC); the rest is fixed physics or the
    datasheet, and the speaker distance is the player's to set.
    """

    MIDI_CABLE_MS = 30 * 32e-3      # 3 bytes x 10 bits at 31,250 baud
    DAC_FILTER_MS = 22 / 44.1       # PCM5102A normal-latency filter, ~22/fs (datasheet)
    SPEED_OF_SOUND_M_PER_MS = 0.343
    NOTES_KEPT = 300
    GOOD_MS, OK_MS = 7.0, 10.0      # colour thresholds for the total
    # The board starts every audio update at frame 17 of the DAC's 32-frame
    # half-buffer, leaving 15 frames (340 us) to queue its block; telemetry
    # reports the frame it actually measures.
    UPDATE_BUDGET_US = 340

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.notes: Deque = collections.deque(maxlen=self.NOTES_KEPT)  # (total_ms, wait_ms)
        self.loop_avg_ms = 0.0
        self.loop_max: Deque = collections.deque(maxlen=50)  # recent per-packet maxima
        self.attack_ms = 5.0
        self._dirty = True
        layout = QVBoxLayout(self)

        readouts = QHBoxLayout()
        self.typical = big_label()
        self.worst = big_label()
        self.firmware = big_label()
        self.deadline = big_label()
        self.deadline_detail = QLabel("")
        self.deadline_detail.setWordWrap(True)
        self.deadlines: Deque = collections.deque(maxlen=100)  # (late, max_us) per packet
        for title, label in (("Key → your ears, typical", self.typical),
                             ("Key → your ears, worst", self.worst),
                             ("Last note, inside the Teensy", self.firmware),
                             ("Audio update deadline", self.deadline)):
            box = QGroupBox(title)
            box_layout = QVBoxLayout(box)
            box_layout.addWidget(label)
            if label is self.deadline:
                box_layout.addWidget(self.deadline_detail)
                box.setToolTip(
                    "Each audio update must hand its block to the DAC within about "
                    f"{self.UPDATE_BUDGET_US} us of starting. One that runs late makes the "
                    "output play half a block (0.7 ms) later for as long as sound keeps "
                    "playing. Heavy settings (the ladder filter) cause this.")
            readouts.addWidget(box)
        layout.addLayout(readouts)

        options = QHBoxLayout()
        options.addWidget(QLabel("Speaker to your ears"))
        self.distance = QDoubleSpinBox()
        self.distance.setRange(0.0, 20.0)
        self.distance.setSingleStep(0.1)
        self.distance.setValue(1.0)
        self.distance.setSuffix(" m")
        self.distance.setToolTip("Sound takes 2.9 ms to travel 1 m. Use 0 for headphones.")
        self.distance.valueChanged.connect(self._mark_dirty)
        options.addWidget(self.distance)
        options.addStretch()
        reset = QPushButton("Reset")
        reset.clicked.connect(self.reset)
        options.addWidget(reset)
        layout.addLayout(options)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Stage", "Typical", "Worst", "How it's known"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        layout.addWidget(self.table)

        self.figure, (self.ax,), self.canvas = make_figure(1)
        self.canvas.setMinimumHeight(200)
        layout.addWidget(self.canvas, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: #8a909b")
        layout.addWidget(self.note)
        self.reset()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(250)

    def _mark_dirty(self) -> None:
        self._dirty = True

    def reset(self) -> None:
        self.notes.clear()
        self.loop_max.clear()
        self._dirty = True

    def note_latency(self, e: Dict) -> None:
        self.notes.append((e["total_us"] / 1000, e["wait_us"] / 1000))
        self._dirty = True

    def telemetry(self, t: Dict) -> None:
        self.loop_avg_ms = t["loop_avg_us"] / 1000
        self.loop_max.append(t["loop_max_us"] / 1000)
        self.deadlines.append((t["late_updates"], t["update_max_us"]))
        self.UPDATE_BUDGET_US = round((32 - t["update_start_frame"]) * 1e6 / 44100)
        late = sum(d[0] for d in self.deadlines)
        worst = max(d[1] for d in self.deadlines)
        self.deadline.setText(f"{worst} µs")
        colour = ("#ff6b6b" if late else "#ffcc4d" if worst > 0.85 * self.UPDATE_BUDGET_US
                  else "#4cd97b")
        self.deadline.setStyleSheet(f"color: {colour}")
        self.deadline_detail.setText(
            f"{late} late recently: +0.7 ms while sound plays" if late else
            f"of about {self.UPDATE_BUDGET_US} µs (worst recently)")

    def set_attack(self, attack_ms: float) -> None:
        if attack_ms != self.attack_ms:
            self.attack_ms = attack_ms
            self._dirty = True

    def stages(self) -> List[tuple]:
        """(stage, typical ms, worst ms, how it's known), in signal order."""
        totals = np.array([n[0] for n in self.notes]) if self.notes else None
        waits = np.array([n[1] for n in self.notes]) if self.notes else None
        if totals is None:
            # No note yet: the design values for 64-sample blocks.
            block = 64 / 44.1
            update = (block / 2, block, "expected (no notes yet)")
            buffer = (0.97, 0.97, "expected (no notes yet)")
        else:
            buffers = totals - waits
            count = f"measured, last {len(totals)} notes"
            update = (float(np.median(waits)), float(waits.max()), count)
            buffer = (float(np.median(buffers)), float(buffers.max()), count)
        loop_worst = max(self.loop_max) if self.loop_max else 0.0
        air = self.distance.value() / self.SPEED_OF_SOUND_M_PER_MS
        return [
            ("MIDI cable (3 bytes at 31,250 baud)", self.MIDI_CABLE_MS, self.MIDI_CABLE_MS,
             "fixed by the MIDI standard"),
            ("Firmware picks up the message", self.loop_avg_ms / 2, loop_worst,
             "measured main-loop time"),
            ("Waiting for the next audio block", update[0], update[1], update[2]),
            ("I2S output buffer to the DAC", buffer[0], buffer[1], buffer[2]),
            ("DAC's digital filter", self.DAC_FILTER_MS, self.DAC_FILTER_MS,
             "PCM5102A datasheet (normal filter)"),
            ("Sound travelling to your ears", air, air, "speaker distance above"),
        ]

    def summary(self) -> Tuple[float, float]:
        stages = self.stages()
        return sum(s[1] for s in stages), sum(s[2] for s in stages)

    def refresh(self) -> None:
        self._update_status()  # the status bar shows the total on every tab
        if not self._dirty or not self.isVisible():
            return
        self._dirty = False
        stages = self.stages()
        typical, worst = self.summary()
        self.table.setRowCount(len(stages) + 1)
        for row, (name, low, high, how) in enumerate(
                stages + [("Total", typical, worst, "")]):
            for col, text in enumerate((name, f"{low:.2f} ms", f"{high:.2f} ms", how)):
                item = QTableWidgetItem(text)
                if row == len(stages):
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.table.setItem(row, col, item)
        self.table.resizeRowsToContents()
        self.table.setFixedHeight(self.table.horizontalHeader().height() +
                                  sum(self.table.rowHeight(r) for r in range(len(stages) + 1)) + 4)
        for label, value in ((self.typical, typical), (self.worst, worst)):
            label.setText(f"{value:.1f} ms")
            label.setStyleSheet(f"color: {self._colour(value)}")
        self.firmware.setText(f"{self.notes[-1][0]:.2f} ms" if self.notes else "—")
        self._plot(typical - (self.notes[-1][0] if self.notes else 0))
        self.note.setText(
            f"Not included: your keyboard's own key scanning (often 1–3 ms, set by the "
            f"keyboard) and the attack ({self.attack_ms:.0f} ms: the sound starts at once and "
            f"reaches full level after that). For comparison, {typical:.1f} ms is like standing "
            f"{typical * self.SPEED_OF_SOUND_M_PER_MS:.1f} m from an amplifier with no delay at "
            f"all; many players start to feel a delay around {self.OK_MS:.0f} ms, which PC "
            f"DAW setups often exceed. Notes from the on-screen keyboard are measured too.")

    def _colour(self, ms: float) -> str:
        return "#4cd97b" if ms < self.GOOD_MS else "#ffcc4d" if ms < self.OK_MS else "#ff6b6b"

    def _update_status(self) -> None:
        typical, worst = self.summary()
        self.app.latency_status.setText(f"key→sound ≈ {typical:.1f} ms (worst {worst:.1f})")
        self.app.latency_status.setStyleSheet(f"color: {self._colour(worst)}")

    def _plot(self, outside_ms: float) -> None:
        ax = self.ax
        ax.clear()
        ax.set_facecolor("#1e2127")
        ax.grid(True, color="#353a44", linewidth=0.6)
        label_axis(ax, "note (most recent on the right)", "milliseconds")
        if self.notes:
            inside = np.array([n[0] for n in self.notes])
            x = np.arange(len(inside)) - len(inside) + 1
            ax.plot(x, inside + outside_ms, color=ACCENT, linewidth=1,
                    marker=".", markersize=3, label="key → your ears (estimated)")
            ax.plot(x, inside, color="#ff9f43", linewidth=1,
                    marker=".", markersize=3, label="inside the Teensy (measured)")
            ax.set_xlim(min(x[0], -10), 1)
        ax.axhline(self.OK_MS, color="#ff6b6b", linestyle="--", linewidth=0.8)
        ax.text(0.01, self.OK_MS, " where many players start to feel it", color="#ff6b6b",
                fontsize=8, va="bottom", transform=ax.get_yaxis_transform())
        ax.set_ylim(0, max(self.OK_MS * 1.3, (self.summary()[1]) * 1.2))
        if self.notes:
            ax.legend(loc="upper left", fontsize=8, facecolor="#1e2127", edgecolor="#4b515c",
                      labelcolor="#c8ccd4")
        self.canvas.draw_idle()


class PowerTab(QWidget):
    HISTORY_SECONDS = 30

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.history: Deque = collections.deque()
        self.log: List[tuple] = []
        layout = QVBoxLayout(self)

        readouts = QHBoxLayout()
        self.bus = big_label()
        self.current = big_label()
        self.power = big_label()
        for title, label in (("Bus voltage", self.bus), ("Current", self.current),
                             ("Power", self.power)):
            box = QGroupBox(title)
            QVBoxLayout(box).addWidget(label)
            readouts.addWidget(box)
        layout.addLayout(readouts)

        stats_row = QHBoxLayout()
        self.stats = QLabel("")
        self.stats.setFont(MONO_FONT)
        stats_row.addWidget(self.stats, 1)
        stats_row.addWidget(QLabel("Update rate"))
        self.rate = QComboBox()
        for hz in (5, 10, 20, 50):
            self.rate.addItem(f"{hz} Hz", 1000 // hz)
        self.rate.setCurrentIndex(2)
        self.rate.currentIndexChanged.connect(lambda _: app.apply_telemetry_rate())
        stats_row.addWidget(self.rate)
        reset = QPushButton("Reset stats")
        reset.clicked.connect(self.reset)
        export = QPushButton("Export CSV…")
        export.clicked.connect(self.export_csv)
        stats_row.addWidget(reset)
        stats_row.addWidget(export)
        layout.addLayout(stats_row)

        self.figure, (self.current_ax, self.bus_ax), self.canvas = make_figure(2)
        label_axis(self.current_ax, "", "current (mA)")
        label_axis(self.bus_ax, "seconds ago", "bus (V)")
        (self.current_line,) = self.current_ax.plot([], [], color=ACCENT, linewidth=1)
        (self.bus_line,) = self.bus_ax.plot([], [], color="#ff9f43", linewidth=1)
        layout.addWidget(self.canvas, 1)
        self.note = QLabel("The INA226 measures the 5 V supply to the PCM5102A DAC. "
                           "About 21 mA idle, about 32 mA while sound plays.")
        self.note.setStyleSheet("color: #8a909b")
        layout.addWidget(self.note)
        self.reset()

    def period_ms(self) -> int:
        return self.rate.currentData()

    def reset(self) -> None:
        self.history.clear()
        self.log = []

    def telemetry(self, t: Dict) -> None:
        if not t["power_valid"]:
            self.bus.setText("no sensor")
            return
        now = time.monotonic()
        volts, ma = t["bus_volts"], t["current_ma"]
        self.history.append((now, volts, ma))
        self.log.append((time.time(), volts, ma))
        while self.history and now - self.history[0][0] > self.HISTORY_SECONDS:
            self.history.popleft()
        self.bus.setText(f"{volts:.3f} V")
        self.current.setText(f"{ma:.2f} mA")
        self.power.setText(f"{volts * ma:.1f} mW")

    def refresh_plot(self) -> None:
        if not self.history or not self.isVisible():
            return
        now = time.monotonic()
        data = np.array(self.history)
        ago = data[:, 0] - now
        self.current_line.set_data(ago, data[:, 2])
        self.bus_line.set_data(ago, data[:, 1])
        for ax, column in ((self.current_ax, 2), (self.bus_ax, 1)):
            low, high = data[:, column].min(), data[:, column].max()
            pad = max((high - low) * 0.15, 0.5 if column == 2 else 0.01)
            ax.set_xlim(-self.HISTORY_SECONDS, 0)
            ax.set_ylim(low - pad, high + pad)
        ma = data[:, 2]
        self.stats.setText(f"last {ago[0] * -1:4.0f} s   current min {ma.min():6.2f}  "
                           f"avg {ma.mean():6.2f}  max {ma.max():6.2f} mA")
        self.canvas.draw_idle()

    def export_csv(self) -> None:
        if not self.log:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export power log", time.strftime("power_%Y%m%d_%H%M%S.csv"),
            "CSV files (*.csv)")
        if path:
            with open(path, "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["unix_time", "bus_volts", "current_ma", "power_mw"])
                for stamp, volts, ma in self.log:
                    writer.writerow([f"{stamp:.3f}", f"{volts:.4f}", f"{ma:.3f}",
                                     f"{volts * ma:.2f}"])
            self.app.statusBar().showMessage(f"Saved {path}", 5000)


class DiagnosticsTab(QWidget):
    TESTS = [
        (Cmd.DAC_TEST, "DAC current test",
         "Measures the DAC's supply current in silence, with a sine, and in silence "
         "again. Needs the INA226."),
        (Cmd.LOOPBACK_TEST, "Digital loopback",
         "Checks the I2S data the Teensy sends. Needs a jumper from pin 7 to pin 8 "
         "with the microphone disconnected."),
        (Cmd.MIDI_PROBE, "MIDI timing probe",
         "Times every edge on pin 0 for 8 s. Play keys the whole time."),
        (Cmd.MIDI_RAW, "MIDI raw bytes",
         "Shows every byte received on the MIDI input for 8 s. Play keys the whole time."),
    ]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.running: Optional[Cmd] = None
        self.started_at = 0.0
        self.duration = 1.0
        self.raw_bytes = bytearray()
        layout = QHBoxLayout(self)

        left = QVBoxLayout()
        self.buttons: List[QPushButton] = []
        for command, title, description in self.TESTS:
            box = QFrame()
            box.setFrameShape(QFrame.StyledPanel)
            box_layout = QVBoxLayout(box)
            button = QPushButton(title)
            button.clicked.connect(lambda _, c=command: self.start(c))
            text = QLabel(description)
            text.setWordWrap(True)
            text.setStyleSheet("color: #8a909b")
            box_layout.addWidget(button)
            box_layout.addWidget(text)
            left.addWidget(box)
            self.buttons.append(button)
        left.addStretch()
        layout.addLayout(left, 1)

        right = QVBoxLayout()
        self.verdict = QLabel("Run a test.")
        font = self.verdict.font()
        font.setPointSize(16)
        font.setBold(True)
        self.verdict.setFont(font)
        right.addWidget(self.verdict)
        self.progress = QProgressBar()
        self.progress.setValue(0)
        right.addWidget(self.progress)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(MONO_FONT)
        right.addWidget(self.output, 1)
        layout.addLayout(right, 2)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

    def start(self, command: Cmd) -> None:
        if self.running is not None:
            return
        self.running = command
        self.raw_bytes = bytearray()
        title = next(t for c, t, _ in self.TESTS if c == command)
        self.set_verdict(f"{title}: running…", "#dcdfe4")
        self.output.clear()
        self.progress.setValue(0)
        for button in self.buttons:
            button.setEnabled(False)
        self.app.send(command)

    def test_started(self, e: Dict) -> None:
        if self.running is not None and e["command"] == self.running:
            self.started_at = time.monotonic()
            self.duration = max(0.1, e["duration_ms"] / 1000)
            self.timer.start(50)

    def _tick(self) -> None:
        fraction = (time.monotonic() - self.started_at) / self.duration
        self.progress.setValue(int(min(1.0, fraction) * 100))

    def finish(self, command: int, status: int) -> None:
        if self.running is None or command != self.running:
            return
        self.timer.stop()
        self.progress.setValue(100)
        self.running = None
        for button in self.buttons:
            button.setEnabled(True)
        if status != Status.OK:
            reason = {Status.BUSY: "the board is busy (recording, playing, or a test sound)",
                      Status.FAILED: "measurement failed (sensor missing, or no I2S input "
                                     "data at all)"}.get(Status(status), Status(status).name)
            self.set_verdict("Could not run", "#ff6b6b")
            self.output.appendPlainText(f"Not run: {reason}.")

    def show_result(self, verdict: tp.Verdict) -> None:
        self.set_verdict("PASS" if verdict.passed else "FAIL",
                         "#4cd97b" if verdict.passed else "#ff6b6b")
        self.output.setPlainText("\n".join(verdict.lines))

    def raw_data(self, data: bytes) -> None:
        self.raw_bytes += data
        self.output.setPlainText(self._format_raw())

    def raw_end(self, count: int) -> None:
        self.set_verdict(f"{count} bytes received", "#dcdfe4")
        text = self._format_raw()
        self.output.setPlainText(text + "\n\nExpected per key: 9n kk vv (Note On), then "
                                 "8n kk vv or 9n kk 00 (Note Off).")

    def _format_raw(self) -> str:
        hex_bytes = [f"{b:02X}" for b in self.raw_bytes]
        return "\n".join(" ".join(hex_bytes[i:i + 24]) for i in range(0, len(hex_bytes), 24))

    def set_verdict(self, text: str, color: str) -> None:
        self.verdict.setText(text)
        self.verdict.setStyleSheet(f"color: {color}")


class UsbSpeedTab(QWidget):
    """Measures how fast the board can push data to the PC over USB."""

    # (mode, write size, megabytes)
    SUITE = [(0, 16384, 64), (0, 4096, 32), (0, 512, 16), (0, 64, 4),
             (1, 2048, 32), (1, 256, 8), (1, 32, 2)]
    MODES = ["Raw stream", "Protocol packets"]

    def __init__(self, app: "MainWindow"):
        super().__init__()
        self.app = app
        self.queue: Deque[Tuple[int, int, int]] = collections.deque()
        self.current: Optional[Tuple[int, int, int]] = None
        self.results: List[tp.ThroughputResult] = []
        layout = QHBoxLayout(self)

        left = QVBoxLayout()
        box = QGroupBox("One test")
        grid = QGridLayout(box)
        self.mode = QComboBox()
        self.mode.addItems(self.MODES)
        self.mode.currentIndexChanged.connect(self._limit_chunk)
        self.chunk = QSpinBox()
        self.chunk.setRange(1, tp.THROUGHPUT_MAX_RAW_CHUNK)
        self.chunk.setValue(16384)
        self.chunk.setSuffix(" B")
        self.megabytes = QSpinBox()
        self.megabytes.setRange(1, tp.THROUGHPUT_MAX_TOTAL // 1_000_000)
        self.megabytes.setValue(32)
        self.megabytes.setSuffix(" MB")
        grid.addWidget(QLabel("Data"), 0, 0)
        grid.addWidget(self.mode, 0, 1)
        grid.addWidget(QLabel("Write size"), 1, 0)
        grid.addWidget(self.chunk, 1, 1)
        grid.addWidget(QLabel("Amount"), 2, 0)
        grid.addWidget(self.megabytes, 2, 1)
        self.run_button = QPushButton("Run")
        self.run_button.clicked.connect(self.run_one)
        grid.addWidget(self.run_button, 3, 0, 1, 2)
        left.addWidget(box)
        self.suite_button = QPushButton("Run all test cases")
        self.suite_button.clicked.connect(self.run_suite)
        left.addWidget(self.suite_button)
        text = QLabel(
            "The board sends junk (1, 2 … 255 repeating) as fast as USB takes it, and "
            "the PC counts and checks every byte.\n\n"
            "Raw stream: bare bytes, the fastest the link can go.\n"
            "Protocol packets: the same COBS packets the app uses for everything else, "
            "so this is the speed real data (like recording downloads) can reach.\n\n"
            "USB 2.0 High Speed signals at 480 Mbit/s = 60 MB/s; protocol overhead "
            "leaves about 53 MB/s for bulk data at best.\n\n"
            "MIDI keys answer up to 2 ms late while a test runs; audio is unaffected.")
        text.setWordWrap(True)
        text.setStyleSheet("color: #8a909b")
        left.addWidget(text)
        left.addStretch()
        layout.addLayout(left, 1)

        right = QVBoxLayout()
        self.verdict = QLabel("Run a test.")
        font = self.verdict.font()
        font.setPointSize(16)
        font.setBold(True)
        self.verdict.setFont(font)
        right.addWidget(self.verdict)
        self.progress = QProgressBar()
        right.addWidget(self.progress)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(MONO_FONT)
        self.output.setLineWrapMode(QPlainTextEdit.NoWrap)
        right.addWidget(self.output, 1)
        layout.addLayout(right, 3)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

    def _limit_chunk(self) -> None:
        self.chunk.setMaximum(tp.THROUGHPUT_MAX_RAW_CHUNK if self.mode.currentIndex() == 0
                              else tp.THROUGHPUT_MAX_FRAMED_CHUNK)

    def run_one(self) -> None:
        self._start([(self.mode.currentIndex(), self.chunk.value(), self.megabytes.value())])

    def run_suite(self) -> None:
        self._start(list(self.SUITE))

    def _start(self, cases: List[Tuple[int, int, int]]) -> None:
        if self.current is not None or self.app.link is None:
            return
        self.queue = collections.deque(cases)
        self.results = []
        self.output.clear()
        self.run_button.setEnabled(False)
        self.suite_button.setEnabled(False)
        self._next()

    def _next(self) -> None:
        if not self.queue or self.app.link is None:
            self._done()
            return
        self.current = self.queue.popleft()
        mode, chunk, megabytes = self.current
        self.verdict.setText(f"{self.MODES[mode]}, {chunk} B writes: running…")
        self.verdict.setStyleSheet("color: #dcdfe4")
        self.progress.setValue(0)
        self.app.send(Cmd.USB_THROUGHPUT, total_bytes=megabytes * 1_000_000,
                      chunk_bytes=chunk, mode=mode)
        self.timer.start(100)

    def _tick(self) -> None:
        capture = self.app.link._capture if self.app.link else None
        if capture is not None and self.current is not None:
            self.progress.setValue(int(100 * capture.received / (self.current[2] * 1_000_000)))

    def ack(self, command: int, status: int) -> None:
        if command == Cmd.USB_THROUGHPUT and status != Status.OK and self.current is not None:
            self.output.appendPlainText(f"refused by the board: {Status(status).name}")
            self.queue.clear()
            self._done()

    def result(self, e: tp.Event) -> None:
        if self.current is None:
            return
        mode, chunk, megabytes = self.current
        result = tp.ThroughputResult(mode, chunk, megabytes * 1_000_000, e.fields)
        self.results.append(result)
        self.output.appendPlainText(result.line())
        self._next()

    def _done(self) -> None:
        self.timer.stop()
        self.current = None
        self.run_button.setEnabled(True)
        self.suite_button.setEnabled(True)
        if not self.results:
            self.verdict.setText("Not run")
            self.verdict.setStyleSheet("color: #ff6b6b")
            return
        self.progress.setValue(100)
        best = max(self.results, key=lambda r: r.mb_per_s)
        intact = all(r.intact for r in self.results)
        self.verdict.setText(
            f"Best {best.mb_per_s:.1f} MB/s = {best.mb_per_s * 8:.0f} Mbit/s "
            f"({best.mb_per_s * 8e6 / tp.USB_HIGH_SPEED_BITS:.0%} of 480)"
            + ("" if intact else "  ·  DATA ERRORS"))
        self.verdict.setStyleSheet(f"color: {'#4cd97b' if intact else '#ff6b6b'}")


# -------------------------------------------------------- main window -----

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Teensy Synth Lab")
        self.resize(1150, 820)
        self.link: Optional[tp.TeensyLink] = None
        self.pong: Dict = {}
        # The board streams one file at a time: (name, handler) waiting, the
        # first one in progress once started.
        self._downloads: Deque[tuple] = collections.deque()
        self._download_active = False

        central = QWidget()
        root = QVBoxLayout(central)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Port"))
        self.port_box = QComboBox()
        self.port_box.setMinimumWidth(120)
        bar.addWidget(self.port_box)
        refresh = QPushButton("↻")
        refresh.setToolTip("Rescan serial ports")
        refresh.clicked.connect(self.refresh_ports)
        bar.addWidget(refresh)
        self.connect_button = QPushButton("Connect")
        self.connect_button.clicked.connect(self.toggle_connection)
        bar.addWidget(self.connect_button)
        self.connection_label = QLabel("Disconnected")
        bar.addWidget(self.connection_label)
        bar.addStretch()
        root.addLayout(bar)

        self.tabs = QTabWidget()
        self.synth = SynthTab(self)
        self.effects = EffectsPanel()
        self._master_sender = ThrottledSender(
            lambda: self.send(Cmd.SET_MASTER, **self.effects.values()))
        self.effects.changed.connect(self._master_sender.trigger)
        self._crusher_sender = ThrottledSender(
            lambda: self.send(Cmd.SET_CRUSHER, **self.effects.crusher_values()))
        self.effects.crusherChanged.connect(self._crusher_sender.trigger)
        self.effects.panic.connect(lambda: self.send(Cmd.STOP_AUDIO))
        self.sequencer = SequencerPanel()
        self._tempo_sender = ThrottledSender(
            lambda: self.send(Cmd.SET_TEMPO, **self.sequencer.tempo()))
        self._arp_sender = ThrottledSender(lambda: self.send(Cmd.SET_ARP, **self.sequencer.arp()))
        self._pattern_sender = ThrottledSender(
            lambda: self.send(Cmd.SET_SEQUENCER, **self.sequencer.pattern()))
        self.sequencer.tempoChanged.connect(self._tempo_sender.trigger)
        self.sequencer.arpChanged.connect(self._arp_sender.trigger)
        self.sequencer.patternChanged.connect(self._pattern_sender.trigger)
        self.sequencer.runRequested.connect(lambda run: self.send(Cmd.SEQUENCER_RUN, run=int(run)))
        self.sequencer.recordRequested.connect(
            lambda action: self.send(Cmd.SEQUENCER_RECORD, action=action))
        self.recorder = RecorderTab(self)
        self.power = PowerTab(self)
        self.latency_status = QLabel("")
        self.latency = LatencyTab(self)
        self.diagnostics = DiagnosticsTab(self)
        self.usb_speed = UsbSpeedTab(self)
        self.tabs.addTab(self.synth, "Synth")
        self.tabs.addTab(self.effects, "Effects")
        self.tabs.addTab(self.sequencer, "Sequencer")
        self.tabs.addTab(self.recorder, "Recorder")
        self.tabs.addTab(self.latency, "Latency")
        self.tabs.addTab(self.power, "Power")
        self.tabs.addTab(self.diagnostics, "Diagnostics")
        self.tabs.addTab(self.usb_speed, "USB speed")
        root.addWidget(self.tabs, 1)
        self.setCentralWidget(central)

        self.audio_status = QLabel("")
        self.statusBar().addPermanentWidget(self.latency_status)
        self.statusBar().addPermanentWidget(self.audio_status)
        self.tabs.setEnabled(False)

        self._ping_timer = QTimer(self)
        self._ping_timer.timeout.connect(self._retry_handshake)
        self._ping_tries = 0
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.poll)
        self.poll_timer.start(15)
        self.plot_timer = QTimer(self)
        self.plot_timer.timeout.connect(self.power.refresh_plot)
        self.plot_timer.start(250)

        self.refresh_ports()
        if self.port_box.count() == 1:
            QTimer.singleShot(100, self.toggle_connection)

    # ----- connection -----

    def refresh_ports(self) -> None:
        self.port_box.clear()
        for port in tp.find_teensy_ports():
            self.port_box.addItem(port)
        if self.port_box.count() == 0:
            self.port_box.addItem("(no Teensy found)")

    def toggle_connection(self) -> None:
        if self.link is not None:
            self.disconnect_board()
            return
        port = self.port_box.currentText()
        if not port.upper().startswith("COM") and not port.startswith("/dev"):
            QMessageBox.warning(self, "No board", "No Teensy found. Plug it in and press ↻.")
            return
        try:
            self.link = tp.TeensyLink(port)
        except Exception as error:  # serial errors vary by platform
            QMessageBox.critical(self, "Could not open port",
                                 f"{port}: {error}\n\nIs a serial monitor still open?")
            self.link = None
            return
        self.connect_button.setText("Disconnect")
        self.connection_label.setText(f"Connecting to {port}…")
        self.send(Cmd.PING)
        # The board drops replies until it sees the port open (DTR), so the
        # first Ping can go unanswered: repeat it until a Pong arrives.
        self._ping_tries = 0
        self._ping_timer.start(700)
        self.send(Cmd.GET_SETTINGS)
        self.send(Cmd.LIST_RECORDINGS)
        self.send(Cmd.LIST_PRESETS)
        self.apply_telemetry_rate()

    def _retry_handshake(self) -> None:
        if self.link is None:
            self._ping_timer.stop()
            return
        self._ping_tries += 1
        if self._ping_tries > 8:
            self._ping_timer.stop()
            self.connection_label.setText(f"No answer from {self.link.port}: is the firmware "
                                          "flashed?")
            return
        for command in (Cmd.PING, Cmd.GET_SETTINGS, Cmd.LIST_RECORDINGS, Cmd.LIST_PRESETS):
            self.send(command)
        self.apply_telemetry_rate()

    def disconnect_board(self, reason: str = "Disconnected") -> None:
        self._ping_timer.stop()
        if self.link is None:
            return
        try:
            self.link.send(Cmd.ALL_NOTES_OFF)
            self.link.send(Cmd.SET_TELEMETRY, period_ms=0)
        except Exception:
            pass
        self.link.close()
        self.link = None
        for _, handler in self._downloads:
            handler.download_failed()
        self._downloads.clear()
        self._download_active = False
        self.tabs.setEnabled(False)
        self.connect_button.setText("Connect")
        self.connection_label.setText(reason)
        self.audio_status.setText("")

    def apply_telemetry_rate(self) -> None:
        if self.link is not None:
            self.send(Cmd.SET_TELEMETRY, period_ms=self.power.period_ms())

    def send(self, command: Cmd, **values) -> None:
        if self.link is None:
            return
        try:
            self.link.send(command, **values)
        except Exception as error:
            self.disconnect_board(f"Connection lost: {error}")

    # ----- downloads -----

    def request_download(self, name: str, handler) -> None:
        """Streams a file from the SD card to handler.download_header(fields, name),
        download_chunk(offset, raw), and download_end(); or download_failed() if
        the board refuses it or the link drops."""
        self._downloads.append((name, handler))
        self._start_next_download()

    def _start_next_download(self) -> None:
        if not self._download_active and self._downloads and self.link is not None:
            self._download_active = True
            self.send(Cmd.DOWNLOAD_FILE, name=self._downloads[0][0])

    def _finish_download(self) -> None:
        if self._downloads:
            self._downloads.popleft()
        self._download_active = False
        self._start_next_download()

    def _download_handler(self):
        return self._downloads[0][1] if self._download_active and self._downloads else None

    # ----- events -----

    def poll(self) -> None:
        if self.link is None:
            return
        for _ in range(3000):  # a 1-minute download is ~2600 packets
            try:
                event = self.link.queue.get_nowait()
            except Exception:
                break
            self.handle(event)
            if self.link is None:
                break

    def handle(self, e: tp.Event) -> None:
        kind = e.type
        if kind == Evt.TELEMETRY:
            self.recorder.telemetry(e.fields)
            self.power.telemetry(e.fields)
            self.latency.telemetry(e.fields)
            self.effects.telemetry(e.fields)
            self.sequencer.telemetry(e.fields)
            self.synth.voice_leds.set_masks(e["voices_sounding"], e["voices_held"])
            self.audio_status.setText(
                f"audio CPU {e['audio_cpu']:.1f}% (max {e['audio_cpu_max']:.1f}%)   "
                f"memory {e['audio_memory']}/120 (max {e['audio_memory_max']})   "
                f"loop max {e['loop_max_us'] / 1000:.1f} ms   "
                f"uptime {e['uptime_ms'] / 1000:.0f} s")
        elif kind == Evt.MIDI_MESSAGE:
            self.synth.midi_message(e.fields)
        elif kind == Evt.RECORDING_CHUNK:
            handler = self._download_handler()
            if handler:
                handler.download_chunk(e["offset"], e.raw)
        elif kind == Evt.ACK:
            self.handle_ack(e["command"], e["status"])
        elif kind == Evt.PONG:
            self._ping_timer.stop()
            self.pong = e.fields
            if e["protocol_version"] != tp.PROTOCOL_VERSION:
                QMessageBox.warning(self, "Firmware mismatch",
                                    f"Board speaks protocol v{e['protocol_version']}, this app "
                                    f"v{tp.PROTOCOL_VERSION}. Re-flash the firmware.")
            sensor = "INA226 found" if e["power_sensor_found"] else "INA226 NOT found"
            card = "SD card found" if e["sd_card_present"] else "no SD card"
            self.connection_label.setText(
                f"Connected to {self.link.port}  ·  {e['voice_count']} voices  ·  "
                f"{e['sample_rate']} Hz  ·  {sensor}  ·  {card}")
            self.tabs.setEnabled(True)
        elif kind == Evt.NOTE_LATENCY:
            self.latency.note_latency(e.fields)
        elif kind == Evt.SETTINGS:
            self.synth.apply_settings(e.fields)
            if not self._master_sender.busy():  # a reply to an older value: see ThrottledSender
                self.effects.apply(e["master"])
            if not self._crusher_sender.busy():
                self.effects.apply_crusher(e["crusher"])
            if not self._tempo_sender.busy():
                self.sequencer.apply_tempo(e["tempo"])
            if not self._arp_sender.busy():
                self.sequencer.apply_arp(e["arp"])
            if not self._pattern_sender.busy():
                self.sequencer.apply_pattern(e["sequencer"])
            self.latency.set_attack(e["attack_ms"])
        elif kind == Evt.RECORDING_DONE:
            self.recorder.recording_done(e.fields)
        elif kind == Evt.RECORDING_STARTED:
            self.recorder.recording_started(e.fields)
        elif kind == Evt.RECORDING_ENTRY:
            self.recorder.recording_entry(e.fields)
        elif kind == Evt.RECORDING_LIST_END:
            self.recorder.list_end(e.fields)
        elif kind == Evt.PLAYBACK_STARTED:
            self.statusBar().showMessage(
                f"Playing {e['name']} ({e['samples'] / 44100:.1f} s), gain ×{e['gain']:.1f}", 4000)
        elif kind == Evt.PLAYBACK_DONE:
            self.statusBar().showMessage("Playback finished", 3000)
        elif kind == Evt.RECORDING_HEADER:
            handler = self._download_handler()
            if handler:
                handler.download_header(e.fields, self._downloads[0][0])
        elif kind == Evt.RECORDING_END:
            handler = self._download_handler()
            if handler:
                handler.download_end()
            self._finish_download()
        elif kind == Evt.TEST_STARTED:
            self.diagnostics.test_started(e.fields)
        elif kind == Evt.DAC_TEST_RESULT:
            self.diagnostics.show_result(tp.judge_dac_test(e.fields))
        elif kind == Evt.LOOPBACK_RESULT:
            self.diagnostics.show_result(tp.judge_loopback(e.fields))
        elif kind == Evt.MIDI_PROBE_RESULT:
            self.diagnostics.show_result(tp.judge_midi_probe(e.fields))
        elif kind == Evt.MIDI_RAW_DATA:
            self.diagnostics.raw_data(e.raw)
        elif kind == Evt.PRESET_ENTRY:
            self.synth.preset_entry(e.fields)
        elif kind == Evt.PRESET_LIST_END:
            self.synth.preset_list_end(e.fields)
        elif kind == Evt.THROUGHPUT_END:
            self.usb_speed.result(e)
        elif kind == Evt.MIDI_RAW_END:
            self.diagnostics.raw_end(e["count"])
        elif kind == Evt.LOG:
            text = e.raw.decode(errors="replace")
            if text == "connection lost":
                self.disconnect_board("Connection lost (board unplugged or reset)")
            else:
                QMessageBox.information(self, "Message from board", text)

    def handle_ack(self, command: int, status: int) -> None:
        self.diagnostics.finish(command, status)
        self.usb_speed.ack(command, status)
        self.synth.preset_ack(command, status)
        if command == Cmd.LOAD_PRESET and status in (Status.FAILED, Status.BAD_REQUEST):
            return  # preset_ack explained it
        if command == Cmd.DOWNLOAD_FILE and status != Status.OK:
            handler = self._download_handler()
            if handler:
                handler.download_failed()
            self._finish_download()
        if status == Status.OK:
            return
        try:
            name = Cmd(command).name.replace("_", " ").lower()
        except ValueError:
            name = f"command 0x{command:02X}"
        reason = {
            Status.BUSY: "busy — wait for the current recording, playback, or test sound",
            Status.NO_CARD: "no SD card — insert one in the Teensy's built-in slot",
            Status.NOT_FOUND: "file not found on the SD card",
            Status.BAD_REQUEST: "rejected (value out of range, or not a 16-bit 44.1 kHz WAV)",
            Status.FAILED: "failed",
            Status.UNKNOWN_COMMAND: "not supported by this firmware",
        }.get(status, f"status {status}")
        self.statusBar().showMessage(f"{name}: {reason}", 6000)

    # ----- keyboard piano -----

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not (self.tabs.currentWidget() is self.synth and self.synth.key_event(event, True)):
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if not (self.tabs.currentWidget() is self.synth and self.synth.key_event(event, False)):
            super().keyReleaseEvent(event)

    def closeEvent(self, event) -> None:
        self.disconnect_board()
        super().closeEvent(event)


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
