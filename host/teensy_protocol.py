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

PROTOCOL_VERSION = 14
NAME_LENGTH = 40  # recording file and preset names, NUL-padded
TEENSY_USB_VID = 0x16C0
THROUGHPUT_MAX_RAW_CHUNK = 16384  # USB throughput test limits (src/protocol.h)
THROUGHPUT_MAX_FRAMED_CHUNK = 2048
THROUGHPUT_MAX_TOTAL = 256 * 1024 * 1024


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
    SET_FILTER = 0x12
    SET_ENVELOPE = 0x13
    NOTE_ON = 0x14
    NOTE_OFF = 0x15
    ALL_NOTES_OFF = 0x16
    TEST_SOUND = 0x17
    SET_MIDI_OPTIONS = 0x18
    MIDI_INJECT = 0x19
    SET_MASTER = 0x1A
    SET_TEMPO = 0x1B
    SET_ARP = 0x1C
    SET_SEQUENCER = 0x1D
    SEQUENCER_RUN = 0x1E
    SET_CRUSHER = 0x1F
    RECORD_START = 0x20
    PLAY_FILE = 0x21
    DOWNLOAD_FILE = 0x22
    STOP_AUDIO = 0x23
    LIST_RECORDINGS = 0x24
    DELETE_RECORDING = 0x25
    SEQUENCER_RECORD = 0x26
    DAC_TEST = 0x30
    LOOPBACK_TEST = 0x31
    MIDI_PROBE = 0x33
    MIDI_RAW = 0x34
    USB_THROUGHPUT = 0x35
    SAVE_PRESET = 0x40
    LOAD_PRESET = 0x41
    LIST_PRESETS = 0x42
    DELETE_PRESET = 0x43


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
    MIDI_PROBE_RESULT = 0x93
    MIDI_RAW_DATA = 0x94
    MIDI_RAW_END = 0x95
    THROUGHPUT_START = 0x96
    THROUGHPUT_DATA = 0x97
    THROUGHPUT_END = 0x98
    PRESET_ENTRY = 0xA0
    PRESET_LIST_END = 0xA1
    NOTE_LATENCY = 0xA2
    LOG = 0x9F


class Status(IntEnum):
    OK = 0
    BUSY = 1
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
    MICROPHONE = 11  # live microphone
    ANALOG_IN = 12  # live signal on A0


class LevelSource(IntEnum):
    """What scales a column's Amplitude/Index (the value is the maximum)."""
    FIXED = 0
    VELOCITY = 1
    MOD_WHEEL = 2


class FilterType(IntEnum):
    OFF = 0
    LADDER = 1      # 24 dB/octave low-pass (Moog-style)
    LOW_PASS = 2    # 12 dB/octave state variable
    BAND_PASS = 3
    HIGH_PASS = 4
    LOW_PASS_24 = 5  # two state-variable stages: a 24 dB slope at a tenth of the ladder's CPU


# The per-voice filter and its envelope (FilterWire in protocol.h).
FILTER_FORMAT = "<Bfffffffff"
FILTER_FIELDS = ("type", "cutoff_hz", "resonance", "key_track", "env_octaves", "velocity",
                 "attack_ms", "decay_ms", "sustain", "release_ms")
FILTER_SIZE = struct.calcsize(FILTER_FORMAT)

# Master volume, output safety, and effects (MasterWire in protocol.h).
MASTER_FORMAT = "<fBBfBfffBffffBBfff"
MASTER_FIELDS = ("volume", "dc_block", "limiter", "ceiling_db",
                 "chorus_on", "chorus_rate_hz", "chorus_depth", "chorus_mix",
                 "delay_on", "delay_ms", "delay_feedback", "delay_tone", "delay_mix",
                 "delay_ping_pong", "reverb_on", "reverb_size", "reverb_damping", "reverb_mix")
MASTER_SIZE = struct.calcsize(MASTER_FORMAT)
MASTER_FLAGS = ("dc_block", "limiter", "chorus_on", "delay_on", "delay_ping_pong", "reverb_on")

# The bitcrusher (CrusherWire): bits 1..16, rate_hz 1000..44100, drive and mix 0..1.
CRUSHER_FORMAT = "<Bffff"
CRUSHER_FIELDS = ("on", "bits", "rate_hz", "drive", "mix")
CRUSHER_SIZE = struct.calcsize(CRUSHER_FORMAT)


# The clock shared by the arpeggiator and the sequencer (TempoWire).
TEMPO_FORMAT = "<ff"
TEMPO_FIELDS = ("bpm", "swing")
TEMPO_SIZE = struct.calcsize(TEMPO_FORMAT)


class RecordAction(IntEnum):
    """SequencerRecord actions."""
    STOP = 0
    START = 1
    REST = 2
    BACK = 3


class ArpMode(IntEnum):
    UP = 0
    DOWN = 1
    UP_DOWN = 2
    RANDOM = 3
    AS_PLAYED = 4


# Note lengths of a step, and how many fit in a beat.
DIVISIONS = (("1/4", 1), ("1/8", 2), ("1/8 triplet", 3), ("1/16", 4), ("1/16 triplet", 6),
             ("1/32", 8))

# The arpeggiator (ArpWire).
ARP_FORMAT = "<BBBBfB"
ARP_FIELDS = ("enabled", "mode", "octaves", "division", "gate", "latch")
ARP_SIZE = struct.calcsize(ARP_FORMAT)

# The step sequencer (SequencerWire): a header, then on/note/velocity per step.
SEQUENCER_STEPS = 16
SEQUENCER_HEAD_FORMAT = "<BBfB"
SEQUENCER_HEAD_FIELDS = ("length", "division", "gate", "key_transpose")
SEQUENCER_FORMAT = SEQUENCER_HEAD_FORMAT + f"{3 * SEQUENCER_STEPS}B"
SEQUENCER_SIZE = struct.calcsize(SEQUENCER_FORMAT)


def pack_sequencer(length: int, division: int, gate: float, key_transpose: int,
                   steps: List[Dict[str, int]]) -> bytes:
    flat = [value for step in steps for value in (step["on"], step["note"], step["velocity"])]
    return struct.pack(SEQUENCER_FORMAT, length, division, gate, key_transpose, *flat)


def unpack_sequencer(body: bytes, offset: int = 0) -> Dict[str, Any]:
    values = struct.unpack_from(SEQUENCER_FORMAT, body, offset)
    result: Dict[str, Any] = dict(zip(SEQUENCER_HEAD_FIELDS, values))
    flat = values[len(SEQUENCER_HEAD_FIELDS):]
    result["steps"] = [{"on": flat[i], "note": flat[i + 1], "velocity": flat[i + 2]}
                       for i in range(0, len(flat), 3)]
    return result


class RecordSource(IntEnum):
    MICROPHONE = 0
    SYNTH = 1  # the synth's output (resampling), starting at its first sound


class Section(IntEnum):
    CARRIER = 0
    FM = 1
    AM = 2


# One column of the modulation table (ModSectionWire in protocol.h).
SECTION_FORMAT = "<BBBfBffff"
SECTION_FIELDS = ("enabled", "shape", "frequency_from_midi", "frequency",
                  "level_source", "level", "offset", "symmetry", "phase_degrees")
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
    Cmd.SET_ENVELOPE: ("<ffff", ("attack_ms", "decay_ms", "sustain", "release_ms")),
    Cmd.SET_FILTER: (FILTER_FORMAT, FILTER_FIELDS),
    Cmd.SET_MASTER: (MASTER_FORMAT, MASTER_FIELDS),
    Cmd.SET_TEMPO: (TEMPO_FORMAT, TEMPO_FIELDS),
    Cmd.SET_CRUSHER: (CRUSHER_FORMAT, CRUSHER_FIELDS),
    Cmd.SET_ARP: (ARP_FORMAT, ARP_FIELDS),
    Cmd.SEQUENCER_RUN: ("<B", ("run",)),
    Cmd.NOTE_ON: ("<BB", ("note", "velocity")),
    Cmd.NOTE_OFF: ("<B", ("note",)),
    Cmd.TEST_SOUND: ("<B", ("kind",)),
    Cmd.SET_MIDI_OPTIONS: ("<BB", ("bend_range", "midi_channel")),
    Cmd.MIDI_INJECT: ("<BBB", ("status", "data1", "data2")),
    Cmd.LOAD_SECTION_RECORDING: (f"<B{NAME_LENGTH}s", ("section", "name")),
    Cmd.RECORD_START: ("<IIB", ("duration_ms", "local_time", "source")),
    Cmd.PLAY_FILE: (f"<{NAME_LENGTH}s", ("name",)),
    Cmd.DOWNLOAD_FILE: (f"<{NAME_LENGTH}s", ("name",)),
    Cmd.DELETE_RECORDING: (f"<{NAME_LENGTH}s", ("name",)),
    Cmd.SEQUENCER_RECORD: ("<B", ("action",)),
    Cmd.USB_THROUGHPUT: ("<IHB", ("total_bytes", "chunk_bytes", "mode")),
    Cmd.SAVE_PRESET: (f"<{NAME_LENGTH}s", ("name",)),
    Cmd.LOAD_PRESET: (f"<{NAME_LENGTH}s", ("name",)),
    Cmd.DELETE_PRESET: (f"<{NAME_LENGTH}s", ("name",)),
}

_STATS = ("mean", "minimum", "maximum")

# Fixed-size event bodies.
EVENT_FORMATS: Dict[Evt, Tuple[str, Tuple[str, ...]]] = {
    Evt.PONG: ("<IIBIBB", ("protocol_version", "uptime_ms", "power_sensor_found",
                           "sample_rate", "sd_card_present", "voice_count")),
    Evt.ACK: ("<BB", ("command", "status")),
    Evt.TELEMETRY: ("<IBffffHHBIIIffBBfhBBIHfffHHBBBBB", (
        "uptime_ms", "power_valid", "bus_volts", "current_ma", "audio_cpu",
        "audio_cpu_max", "audio_memory", "audio_memory_max", "audio_mode",
        "recorded_samples", "playback_position", "target_samples",
        "mic_peak", "mic_rms", "voices_sounding", "voices_held", "analog_peak",
        "pitch_bend", "mod_wheel", "sustain", "loop_max_us", "loop_avg_us",
        "bus_peak", "output_peak", "limiter_db", "late_updates", "update_max_us",
        "sequencer_step", "arp_note", "update_start_frame", "sequencer_record",
        "record_cursor")),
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
    Evt.MIDI_PROBE_RESULT: ("<II10Iffff", ("edges", "glitches") +
                            tuple(f"bits_{b}" for b in range(1, 11)) +
                            ("shortest_low_us", "shortest_high_us",
                             "low_error_us", "high_error_us")),
    Evt.MIDI_RAW_END: ("<I", ("count",)),
    Evt.PRESET_ENTRY: (f"<{NAME_LENGTH}s", ("name",)),
    Evt.PRESET_LIST_END: ("<IB", ("count", "card_present")),
    Evt.NOTE_LATENCY: ("<HH", ("total_us", "wait_us")),
    Evt.THROUGHPUT_START: ("<IHB", ("total_bytes", "chunk_bytes", "mode")),
    Evt.THROUGHPUT_END: ("<IIIII", ("bytes_sent", "elapsed_us", "write_calls",
                                     "max_write_us", "short_writes")),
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
    if command == Cmd.SET_SEQUENCER:
        body = pack_sequencer(**values)
    elif command in COMMAND_FORMATS:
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
        # section's loaded recording: names, then sample counts; then the
        # MIDI options.
        names_at = 8 + 3 * SECTION_SIZE
        counts_at = names_at + 3 * NAME_LENGTH
        options_at = counts_at + 12
        adsr_at = options_at + 2
        filter_at = adsr_at + 8
        master_at = filter_at + FILTER_SIZE
        tempo_at = master_at + MASTER_SIZE
        arp_at = tempo_at + TEMPO_SIZE
        sequencer_at = arp_at + ARP_SIZE
        crusher_at = sequencer_at + SEQUENCER_SIZE
        if len(body) != crusher_at + CRUSHER_SIZE:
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
        bend_range, midi_channel = struct.unpack_from("<BB", body, options_at)
        decay_ms, sustain = struct.unpack_from("<ff", body, adsr_at)
        filter_ = dict(zip(FILTER_FIELDS, struct.unpack_from(FILTER_FORMAT, body, filter_at)))
        master = dict(zip(MASTER_FIELDS, struct.unpack_from(MASTER_FORMAT, body, master_at)))
        for flag in MASTER_FLAGS:
            master[flag] = bool(master[flag])
        tempo = dict(zip(TEMPO_FIELDS, struct.unpack_from(TEMPO_FORMAT, body, tempo_at)))
        arp = dict(zip(ARP_FIELDS, struct.unpack_from(ARP_FORMAT, body, arp_at)))
        sequencer = unpack_sequencer(body, sequencer_at)
        crusher = dict(zip(CRUSHER_FIELDS, struct.unpack_from(CRUSHER_FORMAT, body, crusher_at)))
        crusher["on"] = bool(crusher["on"])
        return Event(kind, {"attack_ms": attack_ms, "decay_ms": decay_ms, "sustain": sustain,
                            "release_ms": release_ms, "sections": sections,
                            "bend_range": bend_range, "midi_channel": midi_channel,
                            "filter": filter_, "master": master, "tempo": tempo,
                            "arp": arp, "sequencer": sequencer, "crusher": crusher})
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
        self._capture: Optional[ThroughputCapture] = None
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
                # Everything waiting at once, or else the next byte as soon as
                # it comes (a bigger read would wait out the timeout for it).
                waiting = self.serial.in_waiting
                data = self.serial.read(min(1 << 20, waiting) if waiting else 1)
            except (serial.SerialException, OSError):
                self.queue.put(Event(Evt.LOG, {}, b"connection lost"))
                return
            capture = self._capture
            if capture is not None and capture.raw_left and not data \
                    and time.perf_counter() - capture.last_at > 2.0:
                capture.stalled = True  # bytes went missing: give up and resync
                capture.raw_left = 0
            index, length = 0, len(data)
            while index < length:
                capture = self._capture
                if capture is not None and capture.raw_left:
                    take = min(capture.raw_left, length - index)
                    capture.take_raw(data[index:index + take])
                    index += take
                    continue
                end = data.find(0, index)
                if end < 0:
                    buffer += data[index:]
                    break
                buffer += data[index:end]
                index = end + 1
                if buffer:
                    self._dispatch(bytes(buffer))
                    buffer.clear()

    def _dispatch(self, frame: bytes) -> None:
        try:
            event = decode_event(cobs_decode(frame))
        except ValueError:
            event = None
        if event is None:
            if self._capture is not None:
                self._capture.broken_frames += 1  # bytes went missing in between
            return
        if event.type == Evt.THROUGHPUT_START:
            self._capture = ThroughputCapture(event.fields)
            return
        capture = self._capture
        if capture is not None:
            if event.type == Evt.THROUGHPUT_DATA:
                capture.take_frame(event.raw)
                return  # counted here: the GUI never sees thousands of these
            if event.type == Evt.THROUGHPUT_END:
                event.fields.update(capture.result())
                self._capture = None
        self.queue.put(event)


# The junk the board sends: 1, 2 .. 255 over and over.
_PATTERN = bytes(range(1, 256)) * 258  # 65790 bytes


class ThroughputCapture:
    """Counts and checks the data of one USB throughput test, in the reader thread."""

    def __init__(self, request: Dict[str, Any]):
        self.mode = request["mode"]
        self.raw_left = request["total_bytes"] if self.mode == 0 else 0
        self.received = 0
        self.frames = 0
        self.bad_bytes = 0
        self.broken_frames = 0
        self.stalled = False
        self.started_at = self.last_at = time.perf_counter()

    def _check(self, data: bytes, offset: int) -> None:
        view = memoryview(data)
        for at in range(0, len(view), 65535):
            piece = view[at:at + 65535]
            start = (offset + at) % 255
            if piece != _PATTERN[start:start + len(piece)]:
                expected = _PATTERN[start:start + len(piece)]
                self.bad_bytes += sum(1 for a, b in zip(piece, expected) if a != b)

    def take_raw(self, data: bytes) -> None:
        self._check(data, self.received)
        self.received += len(data)
        self.raw_left -= len(data)
        self.last_at = time.perf_counter()

    def take_frame(self, payload: bytes) -> None:
        self._check(payload, 0)
        self.received += len(payload)
        self.frames += 1
        self.last_at = time.perf_counter()

    def result(self) -> Dict[str, Any]:
        seconds = max(1e-9, self.last_at - self.started_at)
        return {"host_bytes": self.received, "host_seconds": seconds,
                "host_frames": self.frames, "bad_bytes": self.bad_bytes,
                "broken_frames": self.broken_frames,
                "stalled": self.stalled}


USB_HIGH_SPEED_BITS = 480_000_000  # USB 2.0 High Speed signalling rate


@dataclass
class ThroughputResult:
    mode: int
    chunk_bytes: int
    total_bytes: int
    fields: Dict[str, Any]

    @property
    def mb_per_s(self) -> float:
        """Megabytes (10^6 bytes) per second, as the PC received them."""
        return self.fields["host_bytes"] / self.fields["host_seconds"] / 1e6

    @property
    def board_mb_per_s(self) -> float:
        return self.fields["bytes_sent"] / max(1, self.fields["elapsed_us"])

    @property
    def intact(self) -> bool:
        f = self.fields
        return (f["host_bytes"] == f["bytes_sent"] == self.total_bytes
                and f["bad_bytes"] == 0 and f["short_writes"] == 0 and f["broken_frames"] == 0
                and not f["stalled"])

    def line(self) -> str:
        mode = "raw   " if self.mode == 0 else "framed"
        mbit = self.mb_per_s * 8
        return (f"{mode} {self.chunk_bytes:6d} B writes  {self.total_bytes / 1e6:7.1f} MB  "
                f"{self.mb_per_s:6.2f} MB/s = {mbit:6.1f} Mbit/s "
                f"({mbit * 1e6 / USB_HIGH_SPEED_BITS:5.1%} of 480)  "
                f"board {self.board_mb_per_s:6.2f} MB/s, longest write "
                f"{self.fields['max_write_us'] / 1000:.1f} ms  "
                f"{'data intact' if self.intact else 'DATA ERRORS'}")


def run_throughput(link: "TeensyLink", total_bytes: int, chunk_bytes: int, mode: int,
                   timeout: float = 120.0) -> ThroughputResult:
    """Runs one test and waits for its result (for scripts; the GUI is event driven)."""
    link.send(Cmd.USB_THROUGHPUT, total_bytes=total_bytes, chunk_bytes=chunk_bytes, mode=mode)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            event = link.queue.get(timeout=0.5)
        except queue.Empty:
            continue
        if event.type == Evt.ACK and event["command"] == Cmd.USB_THROUGHPUT \
                and event["status"] != Status.OK:
            raise RuntimeError(f"board refused the test: {Status(event['status']).name}")
        if event.type == Evt.THROUGHPUT_END:
            return ThroughputResult(mode, chunk_bytes, total_bytes, event.fields)
    raise TimeoutError("no throughput result")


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


CONTROLLER_NAMES = {1: "Mod wheel", 7: "Volume", 10: "Pan", 11: "Expression",
                    64: "Sustain pedal", 120: "All sound off", 121: "Reset controllers",
                    123: "All notes off"}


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
        name = CONTROLLER_NAMES.get(data1)
        if name:
            return f"Ch {channel:2d}  {name} ({data1})  value {data2}"
        return f"Ch {channel:2d}  Control change {data1}  value {data2}"
    if kind == 0xC0:
        return f"Ch {channel:2d}  Program change {data1}"
    if kind == 0xD0:
        return f"Ch {channel:2d}  Channel pressure {data1}"
    if kind == 0xE0:
        return f"Ch {channel:2d}  Pitch bend {(data2 << 7 | data1) - 8192:+d}"
    return f"{status:02X} {data1:02X} {data2:02X}"


PRESET_NAME_CHARACTERS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -_()")
PRESET_NAME_MAX = 31


def valid_preset_name(name: str) -> bool:
    """Preset names the board accepts: 1-31 letters, digits, spaces, - _ ( ),
    not starting with a space."""
    return (0 < len(name) <= PRESET_NAME_MAX and not name.startswith(" ")
            and set(name) <= PRESET_NAME_CHARACTERS)
