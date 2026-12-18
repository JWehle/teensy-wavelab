"""Hardware regression test for Teensy Synth Lab.

Runs against the connected board (close the GUI first: it holds the port) and
prints PASS/FAIL for each check plus audio CPU and loop timing figures:

    python host/hardware_test.py [--port COM6] [--skip-sd]

It records short clips from the microphone and the synth to the SD card and
deletes them afterwards (the sequencer timing is measured from recordings). Your synth settings are saved to a temporary preset first
and restored at the end (the board autosaves its settings, so the test
mustn't leave its own behind). Don't play the MIDI keyboard while it runs: the voice checks
count sounding voices.
"""

from __future__ import annotations

import argparse
import calendar
import math
import queue
import sys
import time
from typing import Callable, Dict, List, Optional, Tuple

import teensy_protocol as tp
from teensy_protocol import Cmd, Evt, Status


class Tester:
    def __init__(self, link: tp.TeensyLink):
        self.link = link
        self.failures: List[str] = []
        self.count = 0

    # ----- plumbing -----

    def collect(self, seconds: float, until: Optional[Callable[[tp.Event], bool]] = None
                ) -> List[tp.Event]:
        """Events for a fixed time (telemetry never goes quiet), or until one matches."""
        events: List[tp.Event] = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                event = self.link.queue.get(timeout=max(0.005, end - time.monotonic()))
            except queue.Empty:
                continue
            events.append(event)
            if until and until(event):
                break
        return events

    def command(self, command: Cmd, wait: float = 0.5, **values) -> List[tp.Event]:
        """Sends a command and returns events up to and including its Ack."""
        self.link.send(command, **values)
        return self.collect(wait, lambda e: e.type == Evt.ACK and e["command"] == command)

    @staticmethod
    def status(events: List[tp.Event], command: Cmd) -> Optional[int]:
        for e in events:
            if e.type == Evt.ACK and e["command"] == command:
                return e["status"]
        return None

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.count += 1
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
        if not ok:
            self.failures.append(name)
        return ok

    def telemetry(self, seconds: float = 0.35) -> Dict:
        self.link.send(Cmd.SET_TELEMETRY, period_ms=50)
        samples = [e.fields for e in self.collect(seconds) if e.type == Evt.TELEMETRY]
        return samples[-1] if samples else {}

    def inject(self, status: int, data1: int, data2: int) -> None:
        self.link.send(Cmd.MIDI_INJECT, status=status, data1=data1, data2=data2)

    def section(self, index: int, **overrides) -> List[tp.Event]:
        values = dict(enabled=1, shape=tp.Shape.SINE, frequency_from_midi=0, frequency=5.0,
                      level_source=tp.LevelSource.FIXED, level=0.02, offset=0.0,
                      symmetry=0.5, phase_degrees=0.0)
        values.update(overrides)
        return self.command(Cmd.SET_MODULATION, section=index, **values)

    def filter(self, **overrides) -> List[tp.Event]:
        values = dict(type=tp.FilterType.LADDER, cutoff_hz=1000.0, resonance=0.2,
                      key_track=0.5, env_octaves=3.0, velocity=0.5, attack_ms=2.0,
                      decay_ms=300.0, sustain=0.3, release_ms=200.0)
        values.update(overrides)
        return self.command(Cmd.SET_FILTER, **values)

    MASTER_DEFAULTS = dict(volume=1.0, dc_block=0, limiter=1, ceiling_db=0.0, chorus_on=0,
                           chorus_rate_hz=0.8, chorus_depth=0.5, chorus_mix=0.5, delay_on=0,
                           delay_ms=350.0, delay_feedback=0.35, delay_tone=0.6, delay_mix=0.3,
                           delay_ping_pong=1, reverb_on=0, reverb_size=0.6,
                           reverb_damping=0.5, reverb_mix=0.25)

    def master(self, **overrides) -> List[tp.Event]:
        values = dict(self.MASTER_DEFAULTS)
        values.update(overrides)
        return self.command(Cmd.SET_MASTER, **values)

    CRUSHER_DEFAULTS = dict(on=0, bits=8.0, rate_hz=11025.0, drive=0.0, mix=1.0)

    def crusher(self, **overrides) -> List[tp.Event]:
        values = dict(self.CRUSHER_DEFAULTS)
        values.update(overrides)
        return self.command(Cmd.SET_CRUSHER, **values)

    def peaks(self, seconds: float) -> Dict[str, float]:
        """The highest bus and output peaks and limiter reduction over a time."""
        self.link.send(Cmd.SET_TELEMETRY, period_ms=50)
        samples = [e.fields for e in self.collect(seconds) if e.type == Evt.TELEMETRY]
        result = {key: max((x[key] for x in samples), default=0.0)
                  for key in ("bus_peak", "output_peak", "limiter_db", "audio_cpu_max",
                              "update_max_us")}
        result["late_updates"] = sum(x["late_updates"] for x in samples)
        return result

    ARP_DEFAULTS = dict(enabled=0, mode=tp.ArpMode.UP, octaves=1, division=3, gate=0.5, latch=0)

    def arp(self, **overrides) -> List[tp.Event]:
        values = dict(self.ARP_DEFAULTS)
        values.update(overrides)
        return self.command(Cmd.SET_ARP, **values)

    def pattern(self, notes: List[int], **overrides) -> List[tp.Event]:
        """A sequencer pattern of the given notes, every step on."""
        values = dict(length=len(notes), division=3, gate=0.5, key_transpose=0,
                      steps=[{"on": 1, "note": n, "velocity": 100} for n in notes]
                      + [{"on": 0, "note": 60, "velocity": 100}] * (16 - len(notes)))
        values.update(overrides)
        return self.command(Cmd.SET_SEQUENCER, **values)

    def resample(self, ms: int, start: Callable[[], None]) -> Optional[List[int]]:
        """Records the synth while start() plays something; returns the samples."""
        self.link.send(Cmd.RECORD_START, duration_ms=ms,
                       local_time=calendar.timegm(time.localtime()), source=tp.RecordSource.SYNTH)
        self.collect(0.05)
        start()
        events = self.collect(ms / 1000 + 4, lambda e: e.type == Evt.RECORDING_DONE)
        done = next((e for e in events if e.type == Evt.RECORDING_DONE), None)
        if done is None or not done["name"]:
            return None
        self.link.send(Cmd.DOWNLOAD_FILE, name=done["name"])
        events = self.collect(8, lambda e: e.type == Evt.RECORDING_END)
        raw = b"".join(e.raw for e in events if e.type == Evt.RECORDING_CHUNK)
        self.command(Cmd.DELETE_RECORDING, wait=2, name=done["name"])
        return list(memoryview(raw).cast("h"))

    @staticmethod
    def notes_in(samples: List[int], rate: int = 44100) -> List[Tuple[float, int]]:
        """(onset ms, MIDI note) of each separate square-wave note in a recording."""
        loud = [abs(s) > 500 for s in samples]
        result = []
        i, n = 0, len(samples)
        while i < n:
            if not loud[i]:
                i += 1
                continue
            j, quiet = i, 0
            while j < n and quiet < 200:  # 4.5 ms of silence ends a note
                quiet = 0 if loud[j] else quiet + 1
                j += 1
            body = samples[i + 300:j - quiet - 100]
            crossings = [k for k in range(1, len(body)) if (body[k] < 0) != (body[k - 1] < 0)]
            if len(crossings) >= 3:
                hz = (len(crossings) - 1) / 2 / ((crossings[-1] - crossings[0]) / rate)
                result.append((i / rate * 1000, round(69 + 12 * math.log2(hz / 440))))
            i = j
        return result

    def note_latencies(self, notes: int = 60) -> List[float]:
        """Plays quick notes; returns the firmware's note-on-to-DAC times in ms."""
        latencies = []
        for i in range(notes):
            self.link.send(Cmd.NOTE_ON, note=60 + i % 12, velocity=90)
            time.sleep(0.004 + (i % 7) * 0.0013)  # land at different points of a block
            self.link.send(Cmd.NOTE_OFF, note=60 + i % 12)
            latencies += [e["total_us"] / 1000 for e in self.collect(0.003)
                          if e.type == Evt.NOTE_LATENCY]
        latencies += [e["total_us"] / 1000 for e in self.collect(0.2)
                      if e.type == Evt.NOTE_LATENCY]
        return sorted(latencies)

    def default_patch(self) -> None:
        self.section(0, shape=tp.Shape.SQUARE, frequency_from_midi=1, frequency=1.0,
                     level_source=tp.LevelSource.VELOCITY, level=0.75)
        self.section(1, enabled=0)
        self.section(2, enabled=0, frequency=6.0, level=0.3)
        self.command(Cmd.SET_ENVELOPE, attack_ms=5.0, decay_ms=100.0, sustain=1.0,
                     release_ms=30.0)
        self.filter(type=tp.FilterType.OFF)
        self.master()
        self.crusher()
        self.command(Cmd.SET_MIDI_OPTIONS, bend_range=2, midi_channel=0)
        self.command(Cmd.SEQUENCER_RUN, run=0)
        self.command(Cmd.SET_TEMPO, bpm=120.0, swing=0.0)
        self.arp()
        self.command(Cmd.SEQUENCER_RECORD, action=tp.RecordAction.STOP)

    def record_action(self, action: tp.RecordAction) -> List[tp.Event]:
        return self.command(Cmd.SEQUENCER_RECORD, wait=0.15, action=action)

    def key(self, note: int, velocity: int = 100, hold: float = 0.03) -> None:
        self.link.send(Cmd.NOTE_ON, note=note, velocity=velocity)
        time.sleep(hold)
        self.link.send(Cmd.NOTE_OFF, note=note)
        time.sleep(0.02)

    def current_pattern(self) -> Optional[Dict]:
        events = self.command(Cmd.GET_SETTINGS)
        settings = next((e for e in events if e.type == Evt.SETTINGS), None)
        return settings["sequencer"] if settings else None

    def quiet(self) -> None:
        self.link.send(Cmd.STOP_AUDIO)
        self.inject(0xB0, 121, 0)
        self.collect(0.3)

    # ----- tests -----

    def basics(self) -> None:
        print("Link and settings")
        events = self.command(Cmd.PING)
        pong = next((e for e in events if e.type == Evt.PONG), None)
        self.check("pong received", pong is not None)
        if pong:
            self.check("protocol version matches", pong["protocol_version"] == tp.PROTOCOL_VERSION,
                       f"board {pong['protocol_version']}, host {tp.PROTOCOL_VERSION}")
            self.check("8 voices at 44.1 kHz",
                       pong["voice_count"] == 8 and pong["sample_rate"] == 44100)
        frame = self.telemetry().get("update_start_frame")
        self.check("audio updates start at frame 17 of the DAC's half-buffer (340 µs budget)",
                   frame == 17, f"frame {frame}")
        events = self.command(Cmd.GET_SETTINGS)
        self.check("settings decode", any(e.type == Evt.SETTINGS for e in events))
        self.link.serial.write(tp.cobs_encode(bytes([0x7E])) + b"\0")
        events = self.collect(0.5, lambda e: e.type == Evt.ACK and e["command"] == 0x7E)
        self.check("unknown command reported",
                   self.status(events, 0x7E) == Status.UNKNOWN_COMMAND)
        events = self.command(Cmd.NOTE_ON, note=200, velocity=100)
        self.check("note 200 rejected", self.status(events, Cmd.NOTE_ON) == Status.BAD_REQUEST)
        events = self.section(1, level=99.0)
        self.check("FM index 9900 % rejected",
                   self.status(events, Cmd.SET_MODULATION) == Status.BAD_REQUEST)
        events = self.section(1, level_source=3)
        self.check("level source 3 rejected",
                   self.status(events, Cmd.SET_MODULATION) == Status.BAD_REQUEST)
        events = self.command(Cmd.SET_ENVELOPE, attack_ms=float("nan"), decay_ms=10.0,
                              sustain=1.0, release_ms=10.0)
        self.check("NaN attack rejected", self.status(events, Cmd.SET_ENVELOPE) == Status.BAD_REQUEST)

    def voices(self) -> None:
        print("Voices")
        self.quiet()
        for n in range(8):
            self.link.send(Cmd.NOTE_ON, note=48 + 3 * n, velocity=90)
        t = self.telemetry()
        self.check("8 notes sound 8 voices", t.get("voices_sounding") == 0xFF,
                   f"mask {t.get('voices_sounding', 0):08b}")
        self.link.send(Cmd.NOTE_ON, note=90, velocity=90)
        t = self.telemetry()
        self.check("9th note steals a voice", t.get("voices_held") == 0xFF)
        self.link.send(Cmd.ALL_NOTES_OFF)
        time.sleep(0.15)
        t = self.telemetry()
        self.check("all notes off releases and fades", t.get("voices_sounding") == 0,
                   f"mask {t.get('voices_sounding', 0):08b}")
        # Quick taps that steal a still-sounding voice: the envelope ignores a
        # note-off during its 5 ms steal fade, which used to leave notes stuck.
        for n in range(8):
            self.link.send(Cmd.NOTE_ON, note=40 + n, velocity=90)
        for i in range(16):
            self.link.send(Cmd.NOTE_ON, note=60 + i, velocity=90)
            self.link.send(Cmd.NOTE_OFF, note=60 + i)
        for n in range(8):
            self.link.send(Cmd.NOTE_OFF, note=40 + n)
        time.sleep(0.3)
        t = self.telemetry()
        self.check("quick taps on stolen voices don't stick", t.get("voices_sounding") == 0,
                   f"still sounding {t.get('voices_sounding', 0):08b}")

    def midi_controls(self) -> None:
        print("MIDI controls (injected)")
        self.quiet()
        self.inject(0x90, 60, 100)
        self.inject(0xB0, 64, 127)
        self.inject(0x80, 60, 0)
        t = self.telemetry()
        self.check("sustain holds a released key", t.get("sustain") == 1 and t.get("voices_held"))
        self.inject(0xB0, 64, 0)
        t = self.telemetry()
        self.check("pedal up releases it", t.get("sustain") == 0 and t.get("voices_held") == 0)
        self.inject(0xB0, 64, 127)
        self.inject(0x90, 62, 100)
        self.inject(0xB0, 64, 0)
        t = self.telemetry()
        self.check("key still down survives pedal up", bool(t.get("voices_held")))
        self.inject(0x80, 62, 0)
        self.inject(0xB0, 64, 127)
        for _ in range(5):
            self.inject(0x90, 64, 100)
            self.inject(0x80, 64, 0)
        t = self.telemetry()
        self.check("repeated note under pedal reuses one voice",
                   bin(t.get("voices_held", 0)).count("1") == 1)
        self.inject(0xB0, 123, 0)
        t = self.telemetry()
        self.check("CC123 releases sustained notes", t.get("voices_held") == 0)
        self.inject(0xE0, 0x7F, 0x7F)
        self.inject(0xB0, 1, 99)
        t = self.telemetry()
        self.check("pitch bend and mod wheel read back",
                   t.get("pitch_bend") == 8191 and t.get("mod_wheel") == 99)
        self.inject(0xB0, 121, 0)
        t = self.telemetry()
        self.check("CC121 resets controllers", (t.get("pitch_bend"), t.get("mod_wheel"),
                                                t.get("sustain")) == (0, 0, 0))
        self.command(Cmd.SET_MIDI_OPTIONS, bend_range=12, midi_channel=3)
        self.inject(0x90, 60, 100)
        t = self.telemetry()
        self.check("channel 3 ignores channel 1", t.get("voices_held") == 0)
        self.inject(0x92, 60, 100)
        t = self.telemetry()
        self.check("channel 3 plays channel 3", bool(t.get("voices_held")))
        self.inject(0x82, 60, 0)
        events = self.command(Cmd.SET_MIDI_OPTIONS, bend_range=25, midi_channel=0)
        self.check("bend range 25 rejected",
                   self.status(events, Cmd.SET_MIDI_OPTIONS) == Status.BAD_REQUEST)
        events = self.command(Cmd.MIDI_INJECT, status=0xF0, data1=0, data2=0)
        self.check("system message inject rejected",
                   self.status(events, Cmd.MIDI_INJECT) == Status.BAD_REQUEST)
        self.command(Cmd.SET_MIDI_OPTIONS, bend_range=2, midi_channel=0)
        events = self.section(1, level_source=tp.LevelSource.MOD_WHEEL, level=0.03, frequency=6.0)
        settings = next((e for e in events if e.type == Evt.SETTINGS), None)
        self.check("mod-wheel FM column accepted",
                   settings is not None and settings["sections"][1]["level_source"] == 2)
        self.section(1, enabled=0)

    def filters(self) -> None:
        print("Filter and envelopes")
        self.quiet()
        events = self.filter()
        settings = next((e for e in events if e.type == Evt.SETTINGS), None)
        self.check("ladder filter accepted", self.status(events, Cmd.SET_FILTER) == Status.OK
                   and settings is not None and settings["filter"]["cutoff_hz"] == 1000.0)
        for label, bad in (("cutoff 5 Hz", dict(cutoff_hz=5.0)), ("type 9", dict(type=9)),
                           ("envelope 8 octaves", dict(env_octaves=8.0)),
                           ("sustain 1.5", dict(sustain=1.5))):
            if self.status(self.filter(**bad), Cmd.SET_FILTER) != Status.BAD_REQUEST:
                self.check(f"filter {label} rejected", False)
                break
        else:
            self.check("out-of-range filter values rejected", True)
        events = self.command(Cmd.SET_ENVELOPE, attack_ms=5.0, decay_ms=200.0, sustain=0.4,
                              release_ms=30.0)
        self.check("volume ADSR accepted", self.status(events, Cmd.SET_ENVELOPE) == Status.OK)
        for kind in tp.FilterType:
            if kind == tp.FilterType.OFF:
                continue
            self.filter(type=kind)
            for n in range(8):
                self.link.send(Cmd.NOTE_ON, note=48 + 3 * n, velocity=90)
            self.link.send(Cmd.SET_TELEMETRY, period_ms=100)
            self.collect(0.25)
            self.link.send(Cmd.SET_TELEMETRY, period_ms=100)
            samples = [e.fields for e in self.collect(1.0) if e.type == Evt.TELEMETRY]
            cpu = max(x["audio_cpu_max"] for x in samples)
            print(f"        8 voices through {kind.name.lower():10s} CPU max {cpu:5.1f} %")
            limit = 60.0 if kind == tp.FilterType.LADDER else 30.0  # the ladder is heavy
            self.check(f"{kind.name.lower()} filter: 8 voices under {limit:.0f} % CPU",
                       cpu < limit)
            self.link.send(Cmd.ALL_NOTES_OFF)
            self.collect(0.3)
        # The filters filter: a sine 3.3 octaves from a fixed cutoff.
        self.section(0, shape=tp.Shape.SINE, frequency_from_midi=1, frequency=1.0,
                     level_source=tp.LevelSource.FIXED, level=1.0)

        def level(note: int, **f) -> float:
            if f:
                self.filter(key_track=0.0, env_octaves=0.0, sustain=1.0, resonance=0.0, **f)
            else:
                self.filter(type=tp.FilterType.OFF)
            self.link.send(Cmd.NOTE_ON, note=note, velocity=100)
            self.collect(0.15)
            peak = self.peaks(0.3)["bus_peak"]
            self.link.send(Cmd.ALL_NOTES_OFF)
            self.collect(0.15)
            return peak

        for kind, note, cutoff, label in (
                (tp.FilterType.LOW_PASS, 95, 200.0, "low-pass 12 dB"),
                (tp.FilterType.LOW_PASS_24, 95, 200.0, "low-pass 24 dB"),
                (tp.FilterType.HIGH_PASS, 43, 2000.0, "high-pass")):
            dry, wet = level(note), level(note, type=kind, cutoff_hz=cutoff)
            drop = 20 * math.log10(max(wet, 1e-6) / max(dry, 1e-6))
            want = -50.0 if kind == tp.FilterType.LOW_PASS_24 else -30.0
            self.check(f"{label} cuts 3.3 octaves past the cutoff by over {-want:.0f} dB",
                       drop < want, f"{drop:.1f} dB")
            passed = level(72 if kind == tp.FilterType.HIGH_PASS else 48, type=kind,
                           cutoff_hz=200.0 if kind == tp.FilterType.HIGH_PASS else 2000.0)
            base = level(72 if kind == tp.FilterType.HIGH_PASS else 48)
            self.check(f"{label} passes the other side", passed > 0.8 * base,
                       f"{20 * math.log10(max(passed, 1e-6) / max(base, 1e-6)):.1f} dB")
        self.default_patch()

        # Latency with 7 notes held through the 24 dB filter, tapping the 8th.
        self.filter(type=tp.FilterType.LOW_PASS_24, sustain=1.0)
        for n in range(7):
            self.link.send(Cmd.NOTE_ON, note=40 + n, velocity=90)
        self.collect(0.2)
        latencies = []
        for i in range(40):
            self.link.send(Cmd.NOTE_ON, note=72, velocity=90)
            time.sleep(0.004 + (i % 7) * 0.0013)
            self.link.send(Cmd.NOTE_OFF, note=72)
            latencies += [e["total_us"] / 1000 for e in self.collect(0.04)
                          if e.type == Evt.NOTE_LATENCY]
        latencies.sort()
        self.link.send(Cmd.ALL_NOTES_OFF)
        self.collect(0.4)
        if latencies:
            print(f"        8 voices through low_pass_24: note-on to DAC median "
                  f"{latencies[len(latencies) // 2]:.2f} ms, max {latencies[-1]:.2f} ms")
        self.check("filtered full polyphony stays under 3 ms",
                   bool(latencies) and latencies[-1] < 3.0)
        self.filter()
        for n in range(8):
            self.link.send(Cmd.NOTE_ON, note=40 + n, velocity=90)
        for i in range(16):
            self.link.send(Cmd.NOTE_ON, note=60 + i, velocity=90)
            self.link.send(Cmd.NOTE_OFF, note=60 + i)
        for n in range(8):
            self.link.send(Cmd.NOTE_OFF, note=40 + n)
        time.sleep(0.6)  # filter release is 200 ms
        t = self.telemetry()
        self.check("quick taps with the filter on don't stick", t.get("voices_sounding") == 0,
                   f"still sounding {t.get('voices_sounding', 0):08b}")
        self.default_patch()

    def master_bus(self) -> None:
        print("Master bus and effects")
        self.quiet()
        events = self.master()
        settings = next((e for e in events if e.type == Evt.SETTINGS), None)
        self.check("master settings accepted", self.status(events, Cmd.SET_MASTER) == Status.OK
                   and settings is not None and settings["master"]["limiter"] is True)
        for label, bad in (("volume 1.5", dict(volume=1.5)), ("delay 1200 ms", dict(delay_ms=1200.0)),
                           ("ping-pong 700 ms", dict(delay_ms=700.0, delay_ping_pong=1)),
                           ("feedback 0.99", dict(delay_feedback=0.99)),
                           ("ceiling +3 dB", dict(ceiling_db=3.0))):
            if self.status(self.master(**bad), Cmd.SET_MASTER) != Status.BAD_REQUEST:
                self.check(f"master {label} rejected", False)
                break
        else:
            self.check("out-of-range master values rejected", True)
        events = self.crusher(on=1, bits=6.5, rate_hz=8000.0, drive=0.25, mix=0.75)
        settings = next((e for e in events if e.type == Evt.SETTINGS), None)
        self.check("crusher settings accepted", self.status(events, Cmd.SET_CRUSHER) == Status.OK
                   and settings is not None and settings["crusher"]["on"] is True
                   and settings["crusher"]["bits"] == 6.5
                   and settings["crusher"]["rate_hz"] == 8000.0)
        for label, bad in (("0.5 bits", dict(bits=0.5)), ("17 bits", dict(bits=17.0)),
                           ("rate 999 Hz", dict(rate_hz=999.0)),
                           ("rate 44101 Hz", dict(rate_hz=44101.0)),
                           ("drive 1.5", dict(drive=1.5)), ("mix -0.1", dict(mix=-0.1)),
                           ("on 2", dict(on=2))):
            if self.status(self.crusher(**bad), Cmd.SET_CRUSHER) != Status.BAD_REQUEST:
                self.check(f"crusher {label} rejected", False)
                break
        else:
            self.check("out-of-range crusher values rejected", True)
        self.crusher()

        # Four full-scale sines sum to about 4x full scale.
        self.section(0, shape=tp.Shape.SINE, frequency_from_midi=1, frequency=1.0, level=2.97)

        def chord(seconds: float = 0.6) -> Dict[str, float]:
            for n in (48, 52, 55, 60):
                self.link.send(Cmd.NOTE_ON, note=n, velocity=100)
            self.collect(0.1)
            result = self.peaks(seconds)
            self.link.send(Cmd.ALL_NOTES_OFF)
            self.collect(0.2)
            return result

        p = chord()
        self.check("limiter holds a 4-note full-scale chord at full scale",
                   p["bus_peak"] > 2.0 and p["output_peak"] <= 1.0 and p["limiter_db"] > 3.0,
                   f"bus {p['bus_peak']:.2f}, out {p['output_peak']:.2f}, "
                   f"reduction {p['limiter_db']:.1f} dB")
        self.master(ceiling_db=-6.0)
        p = chord()
        self.check("ceiling -6 dB caps the output at half scale", p["output_peak"] <= 0.502,
                   f"out {p['output_peak']:.3f}")
        self.master(limiter=0)
        p = chord()
        self.check("limiter off: the chord clips at full scale",
                   p["output_peak"] >= 0.999 and p["limiter_db"] == 0.0,
                   f"out {p['output_peak']:.3f}")

        def single(**master) -> Dict[str, float]:
            self.master(**master)
            self.link.send(Cmd.NOTE_ON, note=60, velocity=100)
            self.collect(0.1)
            result = self.peaks(0.4)
            self.link.send(Cmd.ALL_NOTES_OFF)
            self.collect(0.2)
            return result

        self.section(0, shape=tp.Shape.SINE, frequency_from_midi=1, frequency=1.0, level=0.75)
        full, half = single()["bus_peak"], single(volume=0.5)["bus_peak"]
        self.check("volume 50 % halves the level", abs(half / max(full, 1e-6) - 0.5) < 0.03,
                   f"{full:.3f} -> {half:.3f}")

        def tail(**master) -> float:
            """Output peak 0.15-0.5 s after a short note ends (its release is 30 ms)."""
            self.master(**master)
            self.link.send(Cmd.NOTE_ON, note=60, velocity=100)
            time.sleep(0.08)
            self.link.send(Cmd.NOTE_OFF, note=60)
            self.collect(0.15)
            return self.peaks(0.35)["output_peak"]

        dry = tail()
        self.check("dry: silent after the release", dry < 0.002, f"peak {dry:.4f}")
        echo = tail(delay_on=1, delay_ms=300.0, delay_feedback=0.5, delay_mix=1.0)
        self.check("delay: echoes after the note ends", echo > 0.05, f"peak {echo:.3f}")
        room = tail(reverb_on=1, reverb_mix=1.0, reverb_size=0.8)
        self.check("reverb: rings after the note ends", room > 0.01, f"peak {room:.3f}")
        self.master(delay_on=1, delay_ms=300.0, delay_feedback=0.9, delay_mix=1.0,
                    reverb_on=1, reverb_mix=1.0, reverb_size=1.0)
        self.link.send(Cmd.NOTE_ON, note=60, velocity=100)
        time.sleep(0.1)
        self.link.send(Cmd.NOTE_OFF, note=60)
        self.collect(0.2)
        self.link.send(Cmd.STOP_AUDIO)
        self.collect(0.1)
        cut = self.peaks(0.4)["output_peak"]
        self.check("Stop all sound cuts the effect tails", cut < 0.002, f"peak {cut:.4f}")

        # Every effect on, 8 voices with FM and AM: CPU and latency.
        everything = dict(dc_block=1, chorus_on=1, delay_on=1, reverb_on=1)
        self.master(**everything)
        self.default_patch()
        self.master(**everything)
        self.crusher(on=1, bits=7.5, rate_hz=9000.0, drive=0.3, mix=0.8)
        self.section(1, shape=tp.Shape.SINE, frequency=5.0, level=0.02)
        self.section(2, shape=tp.Shape.SINE, frequency=6.0, level=0.3)
        self.filter(type=tp.FilterType.LOW_PASS_24, sustain=1.0)
        for n in range(8):
            self.link.send(Cmd.NOTE_ON, note=48 + 3 * n, velocity=90)
        self.collect(0.25)
        p = self.peaks(1.5)
        cpu = p["audio_cpu_max"]
        self.link.send(Cmd.ALL_NOTES_OFF)
        print(f"        8 voices, FM + AM, 24 dB filter, every effect + crusher   "
              f"CPU max {cpu:5.1f} %   "
              f"update to DAC queue max {p['update_max_us']} us")
        self.check("full patch: 8 voices under 30 % CPU", cpu < 30.0)
        # Each update must queue its block within about 0.25 ms of starting, or
        # the output falls half a block (0.7 ms) behind while sound plays on.
        self.check("full patch: no audio update misses the DAC deadline",
                   p["late_updates"] == 0, f"{p['late_updates']} late")
        self.filter(type=tp.FilterType.OFF)
        self.collect(0.3)
        latencies = self.note_latencies(40)
        if latencies:
            print(f"        every effect on: note-on to DAC median "
                  f"{latencies[len(latencies) // 2]:.2f} ms, max {latencies[-1]:.2f} ms")
        # Without effects the max is 2.38 ms. One slow audio update (say, clearing a
        # buffer) leaves the output a half block behind while sound keeps streaming,
        # which shows up here as a max near 2.95 ms.
        self.check("effects add no latency (max under 2.5 ms)",
                   bool(latencies) and latencies[-1] < 2.5)
        # Once the tails have died away the bus stops computing.
        self.master(**everything, delay_feedback=0.2, reverb_size=0.3)  # tails about 4 s
        self.collect(5.0)
        self.link.send(Cmd.SET_TELEMETRY, period_ms=100)
        self.collect(0.25)
        idle = self.peaks(0.6)["audio_cpu_max"]
        self.check("effects on but silent: idle CPU under 5 %", idle < 5.0, f"{idle:.1f} %")
        self.default_patch()

    def performance(self) -> None:
        print("Performance")
        self.quiet()

        def measure(label: str, seconds: float = 1.2) -> Dict:
            self.link.send(Cmd.SET_TELEMETRY, period_ms=100)  # also resets the maxima
            self.collect(0.25)
            self.link.send(Cmd.SET_TELEMETRY, period_ms=100)
            samples = [e.fields for e in self.collect(seconds) if e.type == Evt.TELEMETRY]
            result = {"cpu": max(s["audio_cpu_max"] for s in samples),
                      "memory": max(s["audio_memory_max"] for s in samples),
                      "loop": max(s["loop_max_us"] for s in samples)}
            print(f"        {label:32s} CPU max {result['cpu']:5.1f} %   blocks max "
                  f"{result['memory']:3d}   loop max {result['loop'] / 1000:.2f} ms")
            return result

        # Key-to-sound inside the Teensy, measured by the firmware on each
        # note. Low latency is the project's point: this guards it.
        latencies = self.note_latencies()
        if self.check("note latency measured", len(latencies) >= 50, f"{len(latencies)} notes"):
            print(f"        note-on to DAC: median {latencies[len(latencies) // 2]:.2f} ms, "
                  f"max {latencies[-1]:.2f} ms")
            self.check("note-on to DAC under 3 ms", latencies[-1] < 3.0)
        idle = measure("idle")
        self.check("idle audio CPU under 5 %", idle["cpu"] < 5.0)
        for n in range(8):
            self.link.send(Cmd.NOTE_ON, note=48 + 3 * n, velocity=90)
        self.section(1)
        self.section(2, frequency=6.0, level=0.3)
        busy = measure("8 voices, FM + AM")
        self.check("8-voice audio CPU under 30 %", busy["cpu"] < 30.0)
        self.check("audio blocks under half the pool", busy["memory"] < 60)
        # A wheel moving flat out while 8 voices play.
        start = time.monotonic()
        i = 0
        while time.monotonic() - start < 1.0:
            bend = int(8192 + 8000 * math.sin(i / 15))
            self.inject(0xE0, bend & 0x7F, bend >> 7)
            self.inject(0xB0, 1, i % 128)
            i += 1
            if i % 20 == 0:
                time.sleep(0.001)
        swept = measure(f"same, after {2 * i} wheel messages")
        self.check("loop stays under 2 ms", swept["loop"] < 2000)
        self.link.send(Cmd.ALL_NOTES_OFF)
        self.section(1, enabled=0)
        self.section(2, enabled=0, frequency=6.0, level=0.3)
        self.inject(0xB0, 121, 0)

    def sequencer(self) -> None:
        print("Arpeggiator and sequencer")
        self.quiet()
        bad = [
            ("tempo 20 BPM", Cmd.SET_TEMPO, dict(bpm=20.0, swing=0.0)),
            ("tempo 301 BPM", Cmd.SET_TEMPO, dict(bpm=301.0, swing=0.0)),
            ("swing 0.6", Cmd.SET_TEMPO, dict(bpm=120.0, swing=0.6)),
            ("arp mode 5", Cmd.SET_ARP, dict(self.ARP_DEFAULTS, mode=5)),
            ("arp 5 octaves", Cmd.SET_ARP, dict(self.ARP_DEFAULTS, octaves=5)),
            ("arp 0 octaves", Cmd.SET_ARP, dict(self.ARP_DEFAULTS, octaves=0)),
            ("division 6", Cmd.SET_ARP, dict(self.ARP_DEFAULTS, division=6)),
            ("gate 0.01", Cmd.SET_ARP, dict(self.ARP_DEFAULTS, gate=0.01)),
            ("run 2", Cmd.SEQUENCER_RUN, dict(run=2)),
        ]
        rejected = [label for label, command, values in bad
                    if self.status(self.command(command, **values), command) == Status.BAD_REQUEST]
        for label, notes, overrides in (("length 0", [], {}), ("17 steps", [60] * 16, dict(length=17)),
                                        ("note 128", [128], {}),
                                        ("velocity 0", [60], {})):
            values = dict(overrides)
            if label == "velocity 0":
                values["steps"] = [{"on": 1, "note": 60, "velocity": 0}] * 16
            if self.status(self.pattern(notes, **values), Cmd.SET_SEQUENCER) == Status.BAD_REQUEST:
                rejected.append(label)
        self.check("out-of-range tempo, arp and pattern values rejected",
                   len(rejected) == len(bad) + 4,
                   "accepted: " + ", ".join(label for label, _, _ in bad if label not in rejected))
        events = self.command(Cmd.SET_TEMPO, bpm=133.0, swing=0.25)
        settings = next((e for e in events if e.type == Evt.SETTINGS), None)
        self.check("tempo in settings", settings is not None
                   and settings["tempo"]["bpm"] == 133.0 and settings["tempo"]["swing"] == 0.25)
        self.command(Cmd.SET_TEMPO, bpm=120.0, swing=0.0)

        def watch(seconds: float) -> List[Dict]:
            self.link.send(Cmd.SET_TELEMETRY, period_ms=20)
            return [e.fields for e in self.collect(seconds) if e.type == Evt.TELEMETRY]

        self.pattern([48, 55, 60, 63, 67, 70, 72, 75])
        self.command(Cmd.SEQUENCER_RUN, run=1)
        samples = watch(1.3)
        steps = [s["sequencer_step"] for s in samples]
        self.check("sequencer steps through the pattern",
                   set(steps) <= set(range(8)) and len(set(steps)) == 8, str(sorted(set(steps))))
        self.command(Cmd.SEQUENCER_RUN, run=0)
        samples = watch(0.2)
        self.check("stop: no step, no held notes",
                   samples and samples[-1]["sequencer_step"] == 0xFF
                   and samples[-1]["voices_held"] == 0)
        self.command(Cmd.SEQUENCER_RUN, run=1)
        self.collect(0.2)
        self.link.send(Cmd.ALL_NOTES_OFF)
        samples = watch(0.2)
        self.check("all notes off stops the sequencer",
                   samples and samples[-1]["sequencer_step"] == 0xFF
                   and samples[-1]["voices_held"] == 0)

        direct = self.note_latencies(40)
        self.arp(enabled=1, octaves=2)
        arped = self.note_latencies(40)
        self.collect(0.3)
        ok = len(direct) > 30 and len(arped) > 30
        self.check("arpeggio's first note is as fast as a key",
                   ok and arped[len(arped) // 2] <= direct[len(direct) // 2] + 0.3,
                   f"median {arped[len(arped) // 2]:.2f} ms vs {direct[len(direct) // 2]:.2f} ms"
                   if ok else f"{len(arped)} latencies")
        samples = watch(0.3)
        self.check("arpeggio stops when the keys are released",
                   samples and samples[-1]["arp_note"] == 0xFF and samples[-1]["voices_held"] == 0)

        def arp_notes(seconds: float) -> set:
            return {s["arp_note"] for s in watch(seconds)} - {0xFF}

        for n in (60, 64):
            self.link.send(Cmd.NOTE_ON, note=n, velocity=100)
        self.collect(0.1)
        self.inject(0xB0, 64, 127)
        for n in (60, 64):
            self.link.send(Cmd.NOTE_OFF, note=n)
        held = arp_notes(0.6)
        self.inject(0xB0, 64, 0)
        self.collect(0.2)
        after = arp_notes(0.4)
        self.check("sustain pedal holds the arpeggio",
                   held == {60, 64, 72, 76} and not after, f"{sorted(held)}, then {sorted(after)}")
        self.arp(enabled=1, latch=1)
        for n in (60, 64):
            self.link.send(Cmd.NOTE_ON, note=n, velocity=100)
        self.collect(0.05)
        for n in (60, 64):
            self.link.send(Cmd.NOTE_OFF, note=n)
        latched = arp_notes(0.6)
        self.link.send(Cmd.NOTE_ON, note=67, velocity=100)
        self.link.send(Cmd.NOTE_OFF, note=67)
        self.collect(0.2)
        replaced = arp_notes(0.6)
        self.check("latch keeps playing; a new chord replaces it",
                   latched == {60, 64} and replaced == {67}, f"{sorted(latched)}, then {sorted(replaced)}")
        self.command(Cmd.SEQUENCER_RUN, run=1)
        result = self.peaks(2.0)
        self.check("sequencer + latched arpeggio: no late audio updates",
                   result["late_updates"] == 0,
                   f"{result['late_updates']} late, worst {result['update_max_us']:.0f} µs")
        self.link.send(Cmd.STOP_AUDIO)
        samples = watch(0.3)
        self.check("Stop ends the sequencer and the latched arpeggio",
                   samples and samples[-1]["sequencer_step"] == 0xFF
                   and samples[-1]["arp_note"] == 0xFF and samples[-1]["voices_held"] == 0)
        self.default_patch()

        # Step recording.
        self.check("Rest and Back rejected when not recording",
                   self.status(self.record_action(tp.RecordAction.REST), Cmd.SEQUENCER_RECORD)
                   == Status.BAD_REQUEST and
                   self.status(self.record_action(tp.RecordAction.BACK), Cmd.SEQUENCER_RECORD)
                   == Status.BAD_REQUEST)
        self.pattern([50] * 16)
        self.arp(enabled=1)  # recording bypasses it: keys go into the pattern as played
        self.record_action(tp.RecordAction.START)
        self.key(60, 90)
        self.key(62, 100)
        self.record_action(tp.RecordAction.REST)
        self.key(64, 110)
        self.key(67, 120)
        self.record_action(tp.RecordAction.BACK)
        self.key(65, 80)
        t = self.telemetry()
        p = self.current_pattern()
        steps = [(s["on"], s["note"], s["velocity"]) for s in p["steps"][:5]] if p else []
        self.check("step recording: keys, Rest and Back fill the steps in order",
                   p is not None and p["length"] == 5 and
                   [(on, n) for on, n, _ in steps] == [(1, 60), (1, 62), (0, 62), (1, 64), (1, 65)]
                   and [v for on, _, v in steps if on] == [90, 100, 110, 80],
                   f"length {p and p['length']}, {steps}")
        self.check("step recording shows its state and next step",
                   t.get("sequencer_record") == 1 and t.get("record_cursor") == 5,
                   f"state {t.get('sequencer_record')}, cursor {t.get('record_cursor')}")
        self.check("recording keys sound directly, not through the arpeggiator",
                   t.get("arp_note") == 0xFF)
        latencies = self.note_latencies(11)  # steps 6-16
        self.check("keys still sound at once while recording (max under 2.5 ms)",
                   bool(latencies) and latencies[-1] < 2.5,
                   f"max {latencies[-1]:.2f} ms" if latencies else "none")
        t = self.telemetry()
        p = self.current_pattern()
        self.check("16 steps fill the pattern and end the recording",
                   t.get("sequencer_record") == 0 and p is not None and p["length"] == 16,
                   f"state {t.get('sequencer_record')}, length {p and p['length']}")
        self.record_action(tp.RecordAction.START)
        self.command(Cmd.SEQUENCER_RUN, run=1)
        t1 = self.telemetry()
        self.command(Cmd.SEQUENCER_RUN, run=0)
        t2 = self.telemetry()
        self.check("Play turns step recording live; Stop ends it",
                   t1.get("sequencer_record") == 2 and t2.get("sequencer_record") == 0,
                   f"{t1.get('sequencer_record')}, then {t2.get('sequencer_record')}")
        self.default_patch()

    def sequencer_timing(self) -> None:
        print("Sequencer timing (from recordings of the synth)")
        self.quiet()
        try:
            self.pattern(list(range(60, 76)))
            samples = self.resample(2100, lambda: self.link.send(Cmd.SEQUENCER_RUN, run=1))
            self.command(Cmd.SEQUENCER_RUN, run=0)
            played = self.notes_in(samples or [])
            gaps = [b[0] - a[0] for a, b in zip(played, played[1:])]
            self.check("16 steps play in order",
                       [n for _, n in played[:16]] == list(range(60, 76)),
                       str([n for _, n in played]))
            if gaps:
                mean = sum(gaps) / len(gaps)
                worst = max(abs(g - 125.0) for g in gaps)
                # Notes start on audio blocks: up to 1.45 ms early or late.
                self.check("120 BPM sixteenths: 125 ms apart, within one audio block",
                           abs(mean - 125.0) < 0.1 and worst < 1.6,
                           f"mean {mean:.3f} ms, worst {worst:.2f} ms off")
            self.command(Cmd.SET_TEMPO, bpm=120.0, swing=0.3)
            self.pattern(list(range(60, 76)), gate=0.2)  # short notes: the short steps stay apart
            samples = self.resample(1100, lambda: self.link.send(Cmd.SEQUENCER_RUN, run=1))
            self.command(Cmd.SEQUENCER_RUN, run=0)
            self.command(Cmd.SET_TEMPO, bpm=120.0, swing=0.0)
            played = self.notes_in(samples or [])
            gaps = [b[0] - a[0] for a, b in zip(played, played[1:])]
            expected = [162.5 if i % 2 == 0 else 87.5 for i in range(len(gaps))]
            self.check("swing 0.3: long-short pairs",
                       len(gaps) >= 6 and all(abs(g - e) < 1.6 for g, e in zip(gaps, expected)),
                       str([round(g, 1) for g in gaps]))

            self.command(Cmd.SET_TEMPO, bpm=150.0, swing=0.0)
            self.arp(enabled=1, octaves=2)

            def chord() -> None:
                for n in (64, 60, 67):
                    self.link.send(Cmd.NOTE_ON, note=n, velocity=100)

            samples = self.resample(1300, chord)
            for n in (64, 60, 67):
                self.link.send(Cmd.NOTE_OFF, note=n)
            played = self.notes_in(samples or [])
            gaps = [b[0] - a[0] for a, b in zip(played, played[1:])]
            # The first key sounds at once; the rest join from the next step.
            self.check("arpeggio up, 2 octaves, from the first key",
                       [n for _, n in played[:7]] == [64, 67, 72, 76, 79, 60, 64],
                       str([n for _, n in played]))
            self.check("arpeggio at 150 BPM sixteenths: 100 ms apart",
                       bool(gaps) and max(abs(g - 100.0) for g in gaps) < 1.6,
                       f"{min(gaps, default=0):.2f}..{max(gaps, default=0):.2f} ms")
            self.arp()
            self.command(Cmd.SET_TEMPO, bpm=120.0, swing=0.0)

            self.pattern([60, 60, 60, 60], key_transpose=1)

            def transpose() -> None:
                self.link.send(Cmd.SEQUENCER_RUN, run=1)
                time.sleep(0.6)
                self.link.send(Cmd.NOTE_ON, note=67, velocity=100)
                self.link.send(Cmd.NOTE_OFF, note=67)

            samples = self.resample(1300, transpose)
            self.command(Cmd.SEQUENCER_RUN, run=0)
            played = [n for _, n in self.notes_in(samples or [])]
            self.check("keys transpose the running pattern",
                       len(played) >= 8 and played[:3] == [60] * 3 and played[-3:] == [67] * 3,
                       str(played))

            # Live recording into an empty 4-step bar (500 ms at 120 BPM).
            self.pattern([60] * 4, key_transpose=1,  # recording takes the keys over
                         steps=[{"on": 0, "note": 60, "velocity": 100}] * 16)
            self.command(Cmd.SEQUENCER_RUN, run=1)
            time.sleep(0.3)
            self.record_action(tp.RecordAction.START)
            samples = self.resample(1700, lambda: self.key(72, 100, hold=0.04))
            p = self.current_pattern()
            self.command(Cmd.SEQUENCER_RUN, run=0)
            played = self.notes_in(samples or [])
            gaps = [b[0] - a[0] for a, b in zip(played, played[1:])]
            recorded = [s for s in (p["steps"][:4] if p else []) if s["on"]]
            self.check("live recording: the key goes into one step",
                       len(recorded) == 1 and recorded[0]["note"] == 72, str(recorded))
            # The key sounds at once; the step then repeats every bar. Quantized to
            # the nearest step, the first repeat is 437.5-562.5 ms later, never a
            # double note right after the key.
            self.check("live recording: plays back once a bar, no double note",
                       [n for _, n in played] == [72] * len(played) and len(gaps) >= 2
                       and 437.0 <= gaps[0] <= 563.0
                       and all(abs(g - 500.0) < 1.6 for g in gaps[1:]),
                       f"notes {[n for _, n in played]}, gaps {[round(g, 1) for g in gaps]}")
        finally:
            self.default_patch()

    def crusher_sound(self) -> None:
        print("Bitcrusher (from recordings of the synth)")
        self.quiet()
        # One sine at 0.67 of full scale. The recording is the bus after the
        # limiter, which leaves it alone (it never exceeds full scale).
        self.section(0, shape=tp.Shape.SINE, frequency_from_midi=1, frequency=1.0, level=2.0)

        def note(**crusher) -> List[int]:
            self.crusher(**crusher)

            def play() -> None:
                self.link.send(Cmd.NOTE_ON, note=60, velocity=100)
                time.sleep(0.3)
                self.link.send(Cmd.NOTE_OFF, note=60)

            return self.resample(500, play) or []

        try:
            samples = note(on=1, bits=4.0, rate_hz=44100.0)
            # 4 bits: steps of 1/8 full scale; 0 is a step, so silence stays 0.
            step = 32767 / 8
            off_grid = sum(1 for s in samples if abs(s / step - round(s / step)) * step > 1.5)
            levels = sorted(set(samples))
            self.check("4 bits: every sample on a 1/8 full-scale step",
                       len(samples) > 10000 and off_grid == 0 and 5 <= len(levels) <= 17,
                       f"{len(levels)} levels, {off_grid} samples off the steps")
            self.check("4 bits: silence after the note is exactly 0",
                       bool(samples) and all(s == 0 for s in samples[-2000:]))
            samples = note(on=1, bits=16.0, rate_hz=4410.0)
            loud = samples[2000:12000]
            runs, length = [], 1
            for a, b in zip(loud, loud[1:]):
                if a == b:
                    length += 1
                else:
                    runs.append(length)
                    length = 1
            runs = runs[1:]  # the first may be cut short
            tens = sum(1 for r in runs if r == 10)
            self.check("4410 Hz: each sample held for 10",
                       len(runs) > 500 and tens >= 0.9 * len(runs)
                       and all(9 <= r <= 11 for r in runs),
                       f"{len(runs)} runs, {tens} of 10, {min(runs, default=0)}.."
                       f"{max(runs, default=0)}")
            samples = note(on=1, bits=4.0, rate_hz=44100.0, mix=0.0)
            self.check("mix 0: the clean sound", len(set(samples)) > 1000,
                       f"{len(set(samples))} levels")
            self.section(0, shape=tp.Shape.SINE, frequency_from_midi=1, frequency=1.0, level=0.5)
            samples = note(on=1, bits=16.0, rate_hz=44100.0, drive=1.0)
            clipped = sum(1 for s in samples[2000:12000] if abs(s) >= 32700)
            self.check("drive +24 dB: a quarter-scale sine clips at full scale",
                       clipped > 5000, f"{clipped} of 10000 samples at full scale")
            # Its cost: notes still reach the DAC as fast as without it.
            self.crusher(on=1, bits=6.0, rate_hz=6000.0)
            latencies = self.note_latencies(40)
            if latencies:
                print(f"        crusher on: note-on to DAC median "
                      f"{latencies[len(latencies) // 2]:.2f} ms, max {latencies[-1]:.2f} ms")
            self.check("crusher adds no latency (max under 2.5 ms)",
                       bool(latencies) and latencies[-1] < 2.5)
        finally:
            self.default_patch()

    def record(self, ms: int) -> Optional[Dict]:
        local = calendar.timegm(time.localtime())
        self.link.send(Cmd.RECORD_START, duration_ms=ms, local_time=local, source=0)
        events = self.collect(ms / 1000 + 4, lambda e: e.type == Evt.RECORDING_DONE)
        done = next((e for e in events if e.type == Evt.RECORDING_DONE), None)
        return done.fields if done else None

    def sd_card(self) -> None:
        print("SD card")
        self.quiet()
        events = self.command(Cmd.PING)
        pong = next((e for e in events if e.type == Evt.PONG), None)
        if not (pong and pong["sd_card_present"]):
            self.check("SD card present", False)
            return
        made: List[str] = []
        try:
            done = self.record(2000)
            if not self.check("2 s recording finishes", done is not None):
                return
            made.append(done["name"])
            self.check("2 s recording has 88200 samples", done["samples"] == 88200,
                       str(done["samples"]))
            self.check("no blocks dropped", done["dropped_blocks"] == 0,
                       str(done["dropped_blocks"]))
            self.check("result is length reached",
                       done["result"] == tp.RecordingResult.LENGTH_REACHED)
            self.check("microphone data present", done["peak"] > 0, f"peak {done['peak']}")

            self.link.send(Cmd.RECORD_START, duration_ms=0,
                           local_time=calendar.timegm(time.localtime()) + 2, source=0)
            time.sleep(0.8)  # under the Recording type's 1 s limit, which it is loaded into below
            self.link.send(Cmd.STOP_AUDIO)
            events = self.collect(3, lambda e: e.type == Evt.RECORDING_DONE)
            stopped = next((e for e in events if e.type == Evt.RECORDING_DONE), None)
            if self.check("open-ended recording stops", stopped is not None):
                made.append(stopped["name"])
                self.check("stopped near 0.8 s", 25000 < stopped["samples"] < 44100,
                           f"{stopped['samples'] / 44100:.2f} s")

            self.link.send(Cmd.LIST_RECORDINGS)
            events = self.collect(5, lambda e: e.type == Evt.RECORDING_LIST_END)
            names = [e["name"] for e in events if e.type == Evt.RECORDING_ENTRY]
            self.check("list shows the new files", all(n in names for n in made))

            self.link.send(Cmd.PLAY_FILE, name=made[0])
            events = self.collect(4, lambda e: e.type == Evt.PLAYBACK_DONE)
            self.check("playback starts and finishes",
                       any(e.type == Evt.PLAYBACK_STARTED for e in events)
                       and any(e.type == Evt.PLAYBACK_DONE for e in events))

            self.link.send(Cmd.DOWNLOAD_FILE, name=made[0])
            events = self.collect(6, lambda e: e.type == Evt.RECORDING_END)
            received = sum(len(e.raw) // 2 for e in events if e.type == Evt.RECORDING_CHUNK)
            self.check("download delivers every sample", received == 88200, str(received))

            # Resampling: record the synth from its first sound.
            self.link.send(Cmd.RECORD_START, duration_ms=500,
                           local_time=calendar.timegm(time.localtime()) + 4,
                           source=tp.RecordSource.SYNTH)
            time.sleep(0.4)  # silence first: the recording must not start yet
            self.link.send(Cmd.NOTE_ON, note=69, velocity=100)
            time.sleep(0.2)
            self.link.send(Cmd.NOTE_OFF, note=69)
            events = self.collect(3, lambda e: e.type == Evt.RECORDING_DONE)
            synth = next((e for e in events if e.type == Evt.RECORDING_DONE), None)
            if self.check("synth resample finishes", synth is not None):
                made.append(synth["name"])
                self.check("resample is named syn_… and lasts 0.5 s",
                           synth["name"].startswith("syn_") and synth["samples"] == 22050,
                           f"{synth['name']}, {synth['samples']} samples")
                self.check("resample has the note in it", synth["peak"] > 2000,
                           f"peak {synth['peak']}")
                self.link.send(Cmd.DOWNLOAD_FILE, name=synth["name"])
                events = self.collect(4, lambda e: e.type == Evt.RECORDING_END)
                raw = b"".join(e.raw for e in events if e.type == Evt.RECORDING_CHUNK)
                first = int.from_bytes(raw[:2], "little", signed=True) if raw else 0
                # The first sample of a square wave's attack is small but not zero.
                self.check("resample starts at the note: no leading silence",
                           first != 0 and len(raw) == 44100, f"first sample {first}")
            self.link.send(Cmd.RECORD_START, duration_ms=0,
                           local_time=calendar.timegm(time.localtime()) + 6,
                           source=tp.RecordSource.SYNTH)
            time.sleep(0.5)
            self.link.send(Cmd.STOP_AUDIO)
            events = self.collect(3, lambda e: e.type == Evt.RECORDING_DONE)
            empty = next((e for e in events if e.type == Evt.RECORDING_DONE), None)
            self.check("resample stopped before any sound saves nothing",
                       empty is not None and empty["samples"] == 0)

            if len(made) > 1:
                events = self.command(Cmd.LOAD_SECTION_RECORDING, wait=3, section=0, name=made[1])
                self.check("≤1 s recording loads into the carrier",
                           self.status(events, Cmd.LOAD_SECTION_RECORDING) == Status.OK)
                events = self.section(0, shape=tp.Shape.RECORDING, frequency=1.0,
                                      frequency_from_midi=1, level=0.75,
                                      level_source=tp.LevelSource.VELOCITY)
                self.check("Recording type accepted",
                           self.status(events, Cmd.SET_MODULATION) == Status.OK)
                self.link.send(Cmd.NOTE_ON, note=60, velocity=100)
                t = self.telemetry()
                self.check("Recording carrier plays", bool(t.get("voices_sounding")))
                self.link.send(Cmd.ALL_NOTES_OFF)
                events = self.command(Cmd.LOAD_SECTION_RECORDING, wait=3, section=0,
                                      name=made[0])
                self.check("2 s recording refused for the Recording type",
                           self.status(events, Cmd.LOAD_SECTION_RECORDING) != Status.OK)
        finally:
            self.default_patch()
            for name in made:
                self.command(Cmd.DELETE_RECORDING, wait=2, name=name)
            events = self.command(Cmd.DELETE_RECORDING, name="no_such_file.wav")
            self.check("deleting a missing file reports not found",
                       self.status(events, Cmd.DELETE_RECORDING) == Status.NOT_FOUND)

    def live_inputs(self) -> None:
        print("Live inputs")
        self.quiet()
        for shape, label in ((tp.Shape.MICROPHONE, "microphone"),
                             (tp.Shape.ANALOG_IN, "analog in")):
            events = self.section(0, shape=shape, frequency_from_midi=1, frequency=1.0, level=0.5)
            self.check(f"{label} carrier accepted",
                       self.status(events, Cmd.SET_MODULATION) == Status.OK)
            for n in range(8):
                self.link.send(Cmd.NOTE_ON, note=60 + n, velocity=90)
            t = self.telemetry()
            self.check(f"{label}: 8 voices sound", t.get("voices_sounding") == 0xFF)
            self.link.send(Cmd.ALL_NOTES_OFF)
            self.collect(0.1)
        self.default_patch()

    def usb_throughput(self) -> None:
        print("USB throughput")
        for name, values in (("write size 0", (1000, 0, 0)),
                             ("raw write over 16384 B", (100000, 16385, 0)),
                             ("framed write over 2048 B", (100000, 2049, 1)),
                             ("unknown mode", (1000, 64, 2)),
                             ("nothing to send", (0, 64, 0))):
            total, chunk, mode = values
            events = self.command(Cmd.USB_THROUGHPUT, total_bytes=total, chunk_bytes=chunk,
                                  mode=mode)
            self.check(f"{name} rejected",
                       self.status(events, Cmd.USB_THROUGHPUT) == Status.BAD_REQUEST)
        raw = tp.run_throughput(self.link, 32_000_000, 16384, 0)
        print(f"        {raw.line()}")
        self.check("raw stream: every byte arrives in order", raw.intact)
        self.check("raw stream: faster than 20 MB/s", raw.mb_per_s > 20,
                   f"{raw.mb_per_s:.1f} MB/s")
        framed = tp.run_throughput(self.link, 8_000_000, 2048, 1)
        print(f"        {framed.line()}")
        # Not a check: on Windows a packet occasionally goes missing (about one
        # per 100 MB) although the board hands USB every byte.
        print(f"        protocol packets lost on the way: {framed.fields['broken_frames']}")
        self.check("protocol packets: faster than 15 MB/s", framed.mb_per_s > 15,
                   f"{framed.mb_per_s:.1f} MB/s")
        events = self.command(Cmd.PING, wait=1)
        self.check("events flow again after the test",
                   any(e.type == Evt.PONG for e in events))

    def presets(self) -> None:
        print("Presets")
        self.quiet()
        name = "hardware test preset"
        self.command(Cmd.SET_ENVELOPE, attack_ms=123.0, decay_ms=50.0, sustain=0.5,
                     release_ms=456.0)
        self.filter(cutoff_hz=777.0)
        self.master(volume=0.6, reverb_on=1, delay_ms=222.0)
        self.section(1, level=0.07, frequency=7.0)
        self.command(Cmd.SET_MIDI_OPTIONS, bend_range=5, midi_channel=9)
        self.command(Cmd.SET_TEMPO, bpm=133.0, swing=0.25)
        self.arp(mode=tp.ArpMode.DOWN, octaves=3, latch=1)
        self.crusher(on=1, bits=5.5, rate_hz=7000.0, drive=0.5, mix=0.6)
        self.pattern([40, 41, 42], gate=0.75)
        events = self.command(Cmd.SAVE_PRESET, wait=2, name=name)
        self.check("save preset", self.status(events, Cmd.SAVE_PRESET) == Status.OK)
        self.default_patch()
        events = self.command(Cmd.LOAD_PRESET, wait=3, name=name)
        self.check("load preset", self.status(events, Cmd.LOAD_PRESET) == Status.OK)
        settings = next((e for e in events if e.type == Evt.SETTINGS), None)
        restored = settings is not None and (
            settings["attack_ms"] == 123.0 and settings["release_ms"] == 456.0
            and settings["bend_range"] == 5 and settings["midi_channel"] == 9
            and settings["sections"][1]["enabled"] == 1
            and abs(settings["sections"][1]["level"] - 0.07) < 1e-6
            and settings["sections"][1]["frequency"] == 7.0
            and settings["decay_ms"] == 50.0 and settings["sustain"] == 0.5
            and settings["filter"]["type"] == tp.FilterType.LADDER
            and settings["filter"]["cutoff_hz"] == 777.0
            and abs(settings["master"]["volume"] - 0.6) < 1e-6
            and settings["master"]["reverb_on"] and settings["master"]["delay_ms"] == 222.0
            and settings["tempo"]["bpm"] == 133.0 and settings["arp"]["octaves"] == 3
            and settings["arp"]["mode"] == tp.ArpMode.DOWN and settings["arp"]["latch"] == 1
            and settings["sequencer"]["length"] == 3 and settings["sequencer"]["gate"] == 0.75
            and settings["sequencer"]["steps"][2]["note"] == 42
            and settings["crusher"]["on"] and settings["crusher"]["bits"] == 5.5
            and settings["crusher"]["rate_hz"] == 7000.0 and settings["crusher"]["drive"] == 0.5
            and abs(settings["crusher"]["mix"] - 0.6) < 1e-6)
        self.check("preset restores every value", restored)
        self.link.send(Cmd.LIST_PRESETS)
        events = self.collect(3, lambda e: e.type == Evt.PRESET_LIST_END)
        names = [e["name"] for e in events if e.type == Evt.PRESET_ENTRY]
        self.check("list shows the preset", name in names)
        self.check("list hides the autosave", not any(n.startswith(".") for n in names))
        for bad in ("../escape", ".last", " leading space", "x" * 32, ""):
            events = self.command(Cmd.SAVE_PRESET, name=bad)
            if self.status(events, Cmd.SAVE_PRESET) != Status.BAD_REQUEST:
                self.check(f"bad preset name {bad!r} rejected", False)
                break
        else:
            self.check("bad preset names rejected", True)
        events = self.command(Cmd.DELETE_PRESET, wait=2, name=name)
        self.check("delete preset", self.status(events, Cmd.DELETE_PRESET) == Status.OK)
        events = self.command(Cmd.LOAD_PRESET, wait=2, name=name)
        self.check("deleted preset is gone",
                   self.status(events, Cmd.LOAD_PRESET) == Status.NOT_FOUND)
        self.default_patch()

    def dac(self) -> None:
        print("DAC current test")
        self.quiet()
        self.link.send(Cmd.DAC_TEST)
        events = self.collect(6, lambda e: e.type == Evt.DAC_TEST_RESULT)
        result = next((e for e in events if e.type == Evt.DAC_TEST_RESULT), None)
        if self.check("DAC test result received", result is not None):
            verdict = tp.judge_dac_test(result.fields)
            self.check("DAC verdict", verdict.passed, "; ".join(
                line.strip() for line in verdict.lines if line.startswith("FAIL")))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--port", help="serial port (default: auto-detect)")
    parser.add_argument("--skip-sd", action="store_true", help="skip the SD card tests")
    args = parser.parse_args()
    link = tp.TeensyLink.open(args.port)
    tester = Tester(link)
    backup = "hardware test backup"
    backed_up = False
    try:
        link.send(Cmd.SET_TELEMETRY, period_ms=0)
        tester.collect(0.3)
        backed_up = tester.status(tester.command(Cmd.SAVE_PRESET, wait=2, name=backup),
                                  Cmd.SAVE_PRESET) == Status.OK
        tester.default_patch()
        tester.basics()
        tester.voices()
        tester.midi_controls()
        tester.performance()
        tester.filters()
        tester.master_bus()
        tester.sequencer()
        tester.live_inputs()
        if not args.skip_sd:
            tester.sd_card()
            tester.sequencer_timing()
            tester.crusher_sound()
            tester.presets()
        tester.dac()
        tester.usb_throughput()
    finally:
        tester.quiet()
        if backed_up:
            tester.command(Cmd.LOAD_PRESET, wait=3, name=backup)
            tester.command(Cmd.DELETE_PRESET, wait=2, name=backup)
            print("Your synth settings are restored.")
        else:
            tester.default_patch()
        link.send(Cmd.SET_TELEMETRY, period_ms=0)
        time.sleep(0.1)
        link.close()
    print()
    if tester.failures:
        print(f"{len(tester.failures)} of {tester.count} checks FAILED:")
        for name in tester.failures:
            print(f"  - {name}")
        return 1
    print(f"All {tester.count} checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
