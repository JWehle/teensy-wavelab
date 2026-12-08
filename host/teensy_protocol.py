"""Binary USB protocol for the Teensy synth board (mirror of src/protocol.h).

Every packet is ``[type:u8][body...]``, COBS-encoded and terminated by 0x00.
Bodies are packed little-endian structs. See PROTOCOL.md.

The module also holds the PASS/FAIL rules for the board's self-tests, so a
script can use the board without the GUI::

    link = TeensyLink.open()          # auto-detects the Teensy
    link.send(Cmd.TEST_SOUND, kind=TestSound.CHORD)
    for event in link.events(timeout=4):
        print(event)
"""

from __future__ import annotations

import queue
import struct
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Dict, Iterator, List, Optional, Tuple

import serial
from serial.tools import list_ports

PROTOCOL_VERSION = 4
NAME_LENGTH = 40  # recording file names, NUL-padded
TEENSY_USB_VID = 0x16C0


# ---------------------------------------------------------------- COBS -----

def cobs_encode(data: bytes) -> bytes:
    out = bytearray([0])
    code_index = 0
    code = 1
    for byte in data:
        if byte == 0:
            out[code_index] = code
            code = 1
            code_index = len(out)
            out.append(0)
        else:
            out.append(byte)
            code += 1
            if code == 0xFF:
                out[code_index] = code
                code = 1
                code_index = len(out)
                out.append(0)
    out[code_index] = code
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        code = data[i]
        i += 1
        if code == 0 or i + code - 1 > len(data):
            raise ValueError("malformed COBS frame")
        out += data[i:i + code - 1]
        i += code - 1
        if code < 0xFF and i < len(data):
            out.append(0)
    return bytes(out)


# ------------------------------------------------------------ messages -----

class Cmd(IntEnum):
    PING = 0x01
    GET_SETTINGS = 0x02
    SET_TELEMETRY = 0x03
    SET_MODULATION = 0x10
    LOAD_SECTION_RECORDING = 0x11
    SET_ENVELOPE = 0x13
    NOTE_ON = 0x14
    NOTE_OFF = 0x15
    ALL_NOTES_OFF = 0x16
    TEST_SOUND = 0x17
    RECORD_START = 0x20
    PLAY_FILE = 0x21
    DOWNLOAD_FILE = 0x22
    STOP_AUDIO = 0x23
    LIST_RECORDINGS = 0x24
    DELETE_RECORDING = 0x25
    DAC_TEST = 0x30
    LOOPBACK_TEST = 0x31
    ANALOG_TEST = 0x32
    MIDI_PROBE = 0x33
    MIDI_RAW = 0x34


class Evt(IntEnum):
    PONG = 0x81
    SETTINGS = 0x82
    ACK = 0x83
    TELEMETRY = 0x84
    MIDI_MESSAGE = 0x85
    RECORDING_DONE = 0x86
    PLAYBACK_STARTED = 0x87
    PLAYBACK_DONE = 0x88
    RECORDING_HEADER = 0x89
    RECORDING_CHUNK = 0x8A
    RECORDING_END = 0x8B
    RECORDING_STARTED = 0x8C
    RECORDING_ENTRY = 0x8D
    RECORDING_LIST_END = 0x8E
    TEST_STARTED = 0x8F
    DAC_TEST_RESULT = 0x90
    LOOPBACK_RESULT = 0x91
    ANALOG_TEST_RESULT = 0x92
    MIDI_PROBE_RESULT = 0x93
    MIDI_RAW_DATA = 0x94
    MIDI_RAW_END = 0x95
    LOG = 0x9F


class Status(IntEnum):
    OK = 0
    BUSY = 1
    NO_RECORDING = 2
    BAD_REQUEST = 3
    FAILED = 4
    UNKNOWN_COMMAND = 5
    NO_CARD = 6
    NOT_FOUND = 7


class RecordingResult(IntEnum):
    LENGTH_REACHED = 0
    STOPPED = 1
    NO_MIC_DATA = 2
    CARD_ERROR = 3


class Shape(IntEnum):
    DC = 0
    SINE = 1
    SQUARE = 2
    TRIANGLE = 3
    RAMP_UP = 4
    RAMP_DOWN = 5
    NOISE = 6
    PULSE = 7
    TRAPEZIUM = 8
    SINE_POWER = 9
    RECORDING = 10  # a recording from the SD card, as one period


class Section(IntEnum):
    CARRIER = 0
    FM = 1
    AM = 2


# One column of the modulation table (ModSectionWire in protocol.h).
SECTION_FORMAT = "<BBBfBffff"
SECTION_FIELDS = ("enabled", "shape", "frequency_from_midi", "frequency",
                  "level_from_velocity", "level", "offset", "symmetry", "phase_degrees")
SECTION_SIZE = struct.calcsize(SECTION_FORMAT)


class TestSound(IntEnum):
    TONE = 0
    CHORD = 1
    LEFT = 2
    RIGHT = 3
    SWEEP = 4


class AudioMode(IntEnum):
    IDLE = 0
    RECORDING = 1
    PLAYING = 2
    TEST_SOUND = 3


# Command bodies: struct format and field names, in order.
COMMAND_FORMATS: Dict[Cmd, Tuple[str, Tuple[str, ...]]] = {
    Cmd.SET_TELEMETRY: ("<H", ("period_ms",)),
    Cmd.SET_MODULATION: ("<B" + SECTION_FORMAT[1:], ("section",) + SECTION_FIELDS),
    Cmd.SET_ENVELOPE: ("<ff", ("attack_ms", "release_ms")),
    Cmd.NOTE_ON: ("<BB", ("note", "velocity")),
    Cmd.NOTE_OFF: ("<B", ("note",)),
    Cmd.TEST_SOUND: ("<B", ("kind",)),
    Cmd.LOAD_SECTION_RECORDING: (f"<B{NAME_LENGTH}s", ("section", "name")),
    Cmd.RECORD_START: ("<II", ("duration_ms", "local_time")),
    Cmd.PLAY_FILE: (f"<{NAME_LENGTH}s", ("name",)),
    Cmd.DOWNLOAD_FILE: (f"<{NAME_LENGTH}s", ("name",)),
    Cmd.DELETE_RECORDING: (f"<{NAME_LENGTH}s", ("name",)),
}

_STATS = ("mean", "minimum", "maximum")

# Fixed-size event bodies.
EVENT_FORMATS: Dict[Evt, Tuple[str, Tuple[str, ...]]] = {
    Evt.PONG: ("<IIBIBB", ("protocol_version", "uptime_ms", "power_sensor_found",
                           "sample_rate", "sd_card_present", "voice_count")),
    Evt.ACK: ("<BB", ("command", "status")),
    Evt.TELEMETRY: ("<IBffffHHBIIIffBB", (
        "uptime_ms", "power_valid", "bus_volts", "current_ma", "audio_cpu",
        "audio_cpu_max", "audio_memory", "audio_memory_max", "audio_mode",
        "recorded_samples", "playback_position", "target_samples",
        "mic_peak", "mic_rms", "voices_sounding", "voices_held")),
    Evt.MIDI_MESSAGE: ("<BBB", ("status", "data1", "data2")),
    Evt.RECORDING_DONE: (f"<BIHfhhI{NAME_LENGTH}s", (
        "result", "samples", "peak", "rms", "minimum", "maximum", "dropped_blocks", "name")),
    Evt.PLAYBACK_STARTED: (f"<fI{NAME_LENGTH}s", ("gain", "samples", "name")),
    Evt.RECORDING_STARTED: (f"<{NAME_LENGTH}sI", ("name", "target_samples")),
    Evt.RECORDING_ENTRY: (f"<{NAME_LENGTH}sIIBHII", (
        "name", "samples", "sample_rate", "channels", "peak", "created", "bytes")),
    Evt.RECORDING_LIST_END: ("<IBQQ", ("count", "card_present", "total_bytes", "free_bytes")),
    Evt.RECORDING_HEADER: ("<II", ("samples", "sample_rate")),
    Evt.TEST_STARTED: ("<BH", ("command", "duration_ms")),
    Evt.DAC_TEST_RESULT: ("<9f", tuple(f"{phase}_{stat}" for phase in
                                       ("silence", "signal", "after") for stat in _STATS)),
    Evt.LOOPBACK_RESULT: ("<12f", tuple(f"p{p}_{ch}_{q}" for p in range(3)
                                        for ch in ("left", "right") for q in ("rms", "hz"))),
    Evt.ANALOG_TEST_RESULT: ("<24f", tuple(f"p{p}_{ch}_{q}" for p in range(3)
                                           for ch in ("left", "right")
                                           for q in ("adc_v", "dc_v", "ac_rms_v", "hz"))),
    Evt.MIDI_PROBE_RESULT: ("<II10Iffff", ("edges", "glitches") +
                            tuple(f"bits_{b}" for b in range(1, 11)) +
                            ("shortest_low_us", "shortest_high_us",
                             "low_error_us", "high_error_us")),
    Evt.MIDI_RAW_END: ("<I", ("count",)),
}


@dataclass
class Event:
    type: Evt
    fields: Dict[str, Any] = field(default_factory=dict)
    raw: bytes = b""  # variable-length payloads (recording chunk, MIDI bytes, log)

    def __getitem__(self, key: str) -> Any:
        return self.fields[key]

    def __repr__(self) -> str:
        if self.fields:
            return f"{self.type.name}({self.fields})"
        return f"{self.type.name}({len(self.raw)} bytes)"


def _to_wire(value: Any) -> Any:
    """File names travel as NUL-padded bytes."""
    if isinstance(value, str):
        encoded = value.encode()
        if len(encoded) >= NAME_LENGTH:
            raise ValueError(f"name longer than {NAME_LENGTH - 1} bytes: {value}")
        return encoded
    return value


def _from_wire(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.split(b"\0", 1)[0].decode(errors="replace")
    return value


def encode_command(command: Cmd, **values: Any) -> bytes:
    body = b""
    if command in COMMAND_FORMATS:
        fmt, names = COMMAND_FORMATS[command]
        body = struct.pack(fmt, *(_to_wire(values[name]) for name in names))
    elif values:
        raise ValueError(f"{command.name} takes no arguments")
    return cobs_encode(bytes([command]) + body) + b"\x00"


def decode_event(packet: bytes) -> Optional[Event]:
    if not packet:
        return None
    try:
        kind = Evt(packet[0])
    except ValueError:
        return None
    body = packet[1:]
    if kind in EVENT_FORMATS:
        fmt, names = EVENT_FORMATS[kind]
        if len(body) != struct.calcsize(fmt):
            return None
        return Event(kind, {name: _from_wire(value)
                            for name, value in zip(names, struct.unpack(fmt, body))})
    if kind == Evt.SETTINGS:
        # attack, release, the carrier, FM, and AM sections, then each
        # section's loaded recording: names, then sample counts.
        names_at = 8 + 3 * SECTION_SIZE
        counts_at = names_at + 3 * NAME_LENGTH
        if len(body) != counts_at + 12:
            return None
        attack_ms, release_ms = struct.unpack_from("<ff", body)
        sections = [dict(zip(SECTION_FIELDS, struct.unpack_from(SECTION_FORMAT, body,
                                                                8 + i * SECTION_SIZE)))
                    for i in range(3)]
        counts = struct.unpack_from("<3I", body, counts_at)
        for i, section in enumerate(sections):
            raw = body[names_at + i * NAME_LENGTH:names_at + (i + 1) * NAME_LENGTH]
            section["recording_name"] = _from_wire(raw)
            section["recording_samples"] = counts[i]
        return Event(kind, {"attack_ms": attack_ms, "release_ms": release_ms,
                            "sections": sections})
    if kind == Evt.RECORDING_CHUNK:
        (offset,) = struct.unpack_from("<I", body)
        return Event(kind, {"offset": offset}, body[4:])
    return Event(kind, {}, body)


# ---------------------------------------------------------------- link -----

def find_teensy_ports() -> List[str]:
    return [p.device for p in list_ports.comports() if p.vid == TEENSY_USB_VID]


class TeensyLink:
    """Serial connection with a background reader thread.

    Decoded events go into ``self.queue``; ``events()`` iterates over them.
    """

    def __init__(self, port: str):
        self.port = port
        self.serial = serial.Serial(port, 115200, timeout=0.05)
        self.serial.dtr = True  # the board only transmits while DTR is set
        self.queue: "queue.Queue[Event]" = queue.Queue()
        self._running = True
        self._write_lock = threading.Lock()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    @classmethod
    def open(cls, port: Optional[str] = None) -> "TeensyLink":
        if port is None:
            ports = find_teensy_ports()
            if not ports:
                raise IOError("no Teensy found; is it plugged in?")
            port = ports[0]
        return cls(port)

    def close(self) -> None:
        self._running = False
        self._reader.join(timeout=1)
        self.serial.close()

    def send(self, command: Cmd, **values: Any) -> None:
        frame = encode_command(command, **values)
        with self._write_lock:
            self.serial.write(frame)

    def events(self, timeout: float) -> Iterator[Event]:
        """Yields events until none arrives for ``timeout`` seconds."""
        while True:
            try:
                yield self.queue.get(timeout=timeout)
            except queue.Empty:
                return

    def wait_for(self, kind: Evt, timeout: float) -> Event:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                event = self.queue.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                break
            if event.type == kind:
                return event
        raise TimeoutError(f"no {kind.name} within {timeout} s")

    def _read_loop(self) -> None:
        buffer = bytearray()
        while self._running:
            try:
                data = self.serial.read(4096)
            except (serial.SerialException, OSError):
                self.queue.put(Event(Evt.LOG, {}, b"connection lost"))
                return
            for byte in data:
                if byte != 0:
                    buffer.append(byte)
                    continue
                if buffer:
                    try:
                        event = decode_event(cobs_decode(bytes(buffer)))
                    except ValueError:
                        event = None
                    if event is not None:
                        self.queue.put(event)
                buffer.clear()


# ------------------------------------------------- test interpretation -----
# The board only measures; these rules decide PASS/FAIL.

TEST_SINE_AMPLITUDE = 0.3
DAC_FULL_SCALE_RMS_VOLTS = 2.1  # PCM5102A datasheet
MIDI_BIT_US = 32.0


@dataclass
class Verdict:
    passed: bool
    lines: List[str]


def judge_dac_test(r: Dict[str, float]) -> Verdict:
    rise = r["signal_mean"] - r["silence_mean"]
    spans = [r[f"{p}_maximum"] - r[f"{p}_minimum"] for p in ("silence", "signal", "after")]
    rises = rise > 5.0
    steady = max(spans) < 1.5
    returns = abs(r["after_mean"] - r["silence_mean"]) < 1.0
    lines = [
        f"Silence:        {r['silence_mean']:6.2f} mA  (range {spans[0]:.2f})",
        f"Sine playing:   {r['signal_mean']:6.2f} mA  (range {spans[1]:.2f})",
        f"Silence again:  {r['after_mean']:6.2f} mA  (range {spans[2]:.2f})",
        "",
        f"{'PASS' if rises else 'FAIL'}  output stage turns on with signal (+{rise:.1f} mA)"
        + ("" if rises else " - check XSMT high, SCK/FMT to GND, clocks"),
        f"{'PASS' if steady else 'FAIL'}  current steady in each state"
        + ("" if steady else " - a config pin may be floating"),
        f"{'PASS' if returns else 'FAIL'}  returns to idle after signal"
        + ("" if returns else " - DAC state depends on history"),
    ]
    return Verdict(rises and steady and returns, lines)


def judge_loopback(r: Dict[str, float]) -> Verdict:
    present, absent = 3000.0, 100.0
    left_ok = r["p1_left_rms"] > present and r["p1_right_rms"] < absent
    right_ok = r["p2_right_rms"] > present and r["p2_left_rms"] < absent
    lines = []
    for p, name in enumerate(("silence", "440 Hz on LEFT", "1 kHz on RIGHT")):
        lines.append(f"{name:15s}  L: rms {r[f'p{p}_left_rms']:6.0f} ~{r[f'p{p}_left_hz']:5.0f} Hz"
                     f"   R: rms {r[f'p{p}_right_rms']:6.0f} ~{r[f'p{p}_right_hz']:5.0f} Hz")
    lines += ["", f"{'PASS' if left_ok else 'FAIL'}  left channel data",
              f"{'PASS' if right_ok else 'FAIL'}  right channel data"]
    if r["p1_left_rms"] < absent and r["p2_right_rms"] < absent:
        lines.append("No signal at all: is the jumper from pin 7 to pin 8 in place "
                     "(and the mic disconnected)?")
    return Verdict(left_ok and right_ok, lines)


def judge_analog(r: Dict[str, float]) -> Verdict:
    expected = TEST_SINE_AMPLITUDE * DAC_FULL_SCALE_RMS_VOLTS
    lines = []
    for p, name in enumerate(("silence", "440 Hz on LEFT", "1 kHz on RIGHT")):
        for ch, pin in (("left", "LROUT"), ("right", "ROUT ")):
            hz = f", ~{r[f'p{p}_{ch}_hz']:.0f} Hz" if r[f"p{p}_{ch}_ac_rms_v"] > 0.05 else ""
            lines.append(f"{name:15s} {pin}  adc {r[f'p{p}_{ch}_adc_v']:.3f} V | DAC DC "
                         f"{r[f'p{p}_{ch}_dc_v']:+.2f} V, AC {r[f'p{p}_{ch}_ac_rms_v']:.3f} Vrms{hz}")
    lines.append("")

    def channel(ch: str, own: int, other: int, hz: float) -> bool:
        label = "left  (LROUT)" if ch == "left" else "right (ROUT) "
        silent_adc = r[f"p0_{ch}_adc_v"]
        level = r[f"p{own}_{ch}_ac_rms_v"]
        if 1.5 < silent_adc < 1.8 and level < 0.05:
            lines.append(f"FAIL  {label}: reads 1.65 V - DAC output not reaching the resistor network")
            return False
        if abs(r[f"p0_{ch}_dc_v"]) > 0.3:
            lines.append(f"FAIL  {label}: DC {r[f'p0_{ch}_dc_v']:+.2f} V in silence (expected ~0 V)")
            return False
        if not 0.75 * expected <= level <= 1.25 * expected:
            lines.append(f"FAIL  {label}: level {level:.3f} Vrms, expected ~{expected:.2f}")
            return False
        if abs(r[f"p{own}_{ch}_hz"] - hz) > 0.05 * hz:
            lines.append(f"FAIL  {label}: {r[f'p{own}_{ch}_hz']:.0f} Hz, expected {hz:.0f}")
            return False
        # Crosstalk = level while the other channel plays, above this pin's
        # own noise floor in silence.
        leak = r[f"p{other}_{ch}_ac_rms_v"]
        floor = r[f"p0_{ch}_ac_rms_v"]
        if leak > max(0.08, 2.0 * floor):
            lines.append(f"FAIL  {label}: other channel leaks in ({leak:.3f} Vrms, "
                         f"noise floor {floor:.3f})")
            return False
        lines.append(f"PASS  {label}")
        return True

    left_ok = channel("left", 1, 2, 440.0)
    right_ok = channel("right", 2, 1, 1000.0)
    return Verdict(left_ok and right_ok, lines)


def judge_midi_probe(r: Dict[str, float]) -> Verdict:
    edges, glitches = r["edges"], r["glitches"]
    histogram = "  ".join(f"{b if b < 10 else '>9'}:{r[f'bits_{b}']}" for b in range(1, 11))
    lines = [
        f"Edges: {edges}   glitches (<4 us): {glitches}",
        f"Low pulses by length in bits: {histogram}",
        f"Shortest low {r['shortest_low_us']:.1f} us, shortest high "
        f"{r['shortest_high_us']:.1f} us  (one bit = 32 us)",
        f"Median timing error: lows {r['low_error_us']:+.1f} us, highs {r['high_error_us']:+.1f} us",
        "",
    ]
    if edges == 0:
        lines.append("FAIL  no activity on pin 0 - play keys during the 8 s probe; "
                     "check the optocoupler input side")
        return Verdict(False, lines)
    if glitches > edges / 20:
        lines.append("FAIL  edges chatter - the signal crosses the threshold slowly or noisily")
        return Verdict(False, lines)
    if r["low_error_us"] > 6 or r["high_error_us"] < -6 or r["bits_1"] == 0:
        lines.append("FAIL  lows stretched / highs shortened - the optocoupler switches "
                     "off too slowly; use a smaller pull-up")
        return Verdict(False, lines)
    lines.append("PASS  clean MIDI timing")
    return Verdict(True, lines)


NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def note_name(note: int) -> str:
    return f"{NOTE_NAMES[note % 12]}{note // 12 - 1}"


def describe_midi(status: int, data1: int, data2: int) -> str:
    kind, channel = status & 0xF0, (status & 0x0F) + 1
    if kind == 0x90 and data2 > 0:
        return f"Ch {channel:2d}  Note On   {note_name(data1):4s} ({data1:3d})  velocity {data2}"
    if kind in (0x80, 0x90):
        return f"Ch {channel:2d}  Note Off  {note_name(data1):4s} ({data1:3d})"
    if kind == 0xA0:
        return f"Ch {channel:2d}  Poly aftertouch {note_name(data1)}  pressure {data2}"
    if kind == 0xB0:
        return f"Ch {channel:2d}  Control change {data1}  value {data2}"
    if kind == 0xC0:
        return f"Ch {channel:2d}  Program change {data1}"
    if kind == 0xD0:
        return f"Ch {channel:2d}  Channel pressure {data1}"
    if kind == 0xE0:
        return f"Ch {channel:2d}  Pitch bend {(data2 << 7 | data1) - 8192:+d}"
    return f"{status:02X} {data1:02X} {data2:02X}"
