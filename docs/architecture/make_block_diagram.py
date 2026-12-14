"""Draws the Teensy Synth Lab software block diagram: a 3-sheet tabloid PDF
(17 x 11 in) plus one PNG per sheet, next to this script.

    python docs/architecture/make_block_diagram.py

Sheet 1: the whole system (PC, USB, Teensy firmware, chip peripherals, external
hardware). Sheet 2: the audio engine inside the audio interrupt. Sheet 3:
timing and the USB protocol.
"""
from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle

from diagram_kit import TRACE_KEY, TRACE_SLIDER, Sheet

HERE = Path(__file__).resolve().parent
SHEETS = 3


def revision_text() -> str:
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=HERE,
                                capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = "unknown"
    return (f"Protocol version 13  ·  firmware commit {commit}\n"
            f"Drawn {date.today().isoformat()} by docs/architecture/make_block_diagram.py")


# =========================================================================
# Sheet 1: system overview
# =========================================================================

def sheet_overview() -> Sheet:
    s = Sheet("TEENSY SYNTH LAB — SOFTWARE BLOCK DIAGRAM",
              "Sheet 1: System overview — the PC program and the Teensy firmware, joined by USB, "
              "and every hardware input and output")

    # ---------------- PC ----------------
    s.region(0.2, 1.2, 4.85, 9.12, "PC  —  host/  (Python 3, PyQt5, numpy, matplotlib, pyserial)",
             "os", alpha=0.25, label_color="#303030")
    s.region(0.35, 6.55, 4.55, 3.42, "teensy_gui.py — the window's tabs  (all run on the Qt GUI thread)",
             "gui", alpha=0.3, lsize=6.4)

    s.box(0.45, 8.42, 2.15, 1.25, "Synth tab", [
        ("modulation.py, envelope_filter.py", "dim"),
        "Modulation table: Carrier / FM / AM columns",
        "Envelope + filter panels, curves from numpy",
        "On-screen piano · voice LEDs · MIDI monitor",
        "Presets · MIDI channel and bend range",
        ("→ SET_MODULATION, SET_ENVELOPE,", "cmd"),
        ("  SET_FILTER, NOTE_ON/OFF, presets", "cmd"),
    ], style="gui")
    s.box(0.45, 7.57, 2.15, 0.78, "Effects tab", [
        ("effects.py", "dim"),
        "Volume · DC block · limiter · bitcrusher",
        "Chorus · delay · reverb · meters · Panic",
        ("→ SET_MASTER, SET_CRUSHER, STOP_AUDIO", "cmd"),
    ], style="gui")
    s.box(0.45, 6.65, 2.15, 0.85, "Sequencer tab", [
        ("sequencer_panel.py", "dim"),
        "Tempo · arpeggiator · 16-step grid",
        "Play / Stop · ● Record, Rest, Back",
        ("→ SET_TEMPO, SET_ARP, SET_SEQUENCER,", "cmd"),
        ("  SEQUENCER_RUN, SEQUENCER_RECORD", "cmd"),
    ], style="gui")
    s.box(2.7, 9.0, 2.1, 0.67, "Recorder tab", [
        "Record mic or resample the synth to SD",
        "List · play · download (saves WAV on PC)",
        ("→ RECORD_START, PLAY_FILE, DOWNLOAD…", "cmd"),
    ], style="gui")
    s.box(2.7, 8.38, 2.1, 0.55, "Latency tab", [
        "Per-note delay from NoteLatency events",
        "Late audio updates · update start frame",
    ], style="gui")
    s.box(2.7, 7.76, 2.1, 0.55, "Power tab", [
        "INA226 volts / mA plot, CSV log",
        ("→ SET_TELEMETRY (period)", "cmd"),
    ], style="gui")
    s.box(2.7, 6.65, 2.1, 1.04, "Diagnostics tab", [
        "Test sounds · DAC current test",
        "Loopback test · MIDI probe / raw bytes",
        "PASS / FAIL decided here on the PC",
        "  (judge_* rules in teensy_protocol.py)",
        ("→ TEST_SOUND, DAC_TEST, LOOPBACK…", "cmd"),
    ], style="gui")

    s.region(0.35, 4.75, 4.55, 1.68, "MainWindow  (teensy_gui.py)",
             "gui", alpha=0.3, lsize=6.4)
    s.box(0.45, 4.85, 1.38, 1.27, "Connection", [
        "Scan ports, open link",
        "PING (retried) → PONG",
        "Check protocol v13",
        ("→ GET_SETTINGS,", "cmd"),
        ("  SET_TELEMETRY", "cmd"),
    ], style="gui")
    s.box(1.93, 4.85, 1.42, 1.27, "ThrottledSender ×5", [
        "A slider's first change",
        "goes out at once, then",
        "its latest value every",
        "40 ms, so dragging a",
        "slider can't flood USB",
    ], style="gui")
    s.box(3.45, 4.85, 1.35, 1.27, "poll()  every 15 ms", [
        "QTimer drains the",
        "event queue → handle():",
        "Settings → every tab",
        "Telemetry → meters",
        "Ack → status bar",
    ], style="gui")

    s.region(0.35, 2.42, 4.55, 2.22, "teensy_protocol.py  — mirror of src/protocol.h",
             "host", alpha=0.3, lsize=6.4)
    s.box(0.45, 2.52, 2.05, 1.8, "Command path  (GUI thread)", [
        ("encode_command(Cmd, **fields)", "code"),
        "1. struct.pack('<…') the fields",
        "    in the board's byte layout",
        "2. packet = [type u8][body]",
        "3. COBS-encode, append 0x00",
        ("TeensyLink.send(): lock → write", "code"),
        "",
        ("Cmd / Evt / Status enums use", "dim"),
        ("the numbers in protocol.h", "dim"),
    ], style="host")
    s.box(2.68, 3.88, 2.12, 0.44, "queue.Queue", [
        "thread-safe hand-off: reader → GUI",
    ], style="host")
    s.box(2.68, 2.52, 2.12, 1.25, "Reader thread  (_read_loop)", [
        "serial.read(4096), 50 ms timeout",
        "split the byte stream at 0x00",
        ("cobs_decode → decode_event()", "code"),
        "→ Event(type, fields dict)",
        ("runs beside the GUI thread, so", "dim"),
        ("the window never waits on USB", "dim"),
    ], style="host", dashed=True)

    s.box(0.45, 1.78, 4.35, 0.55, "pyserial  →  Windows USB CDC-ACM driver  →  COM port", [
        "DTR is set on open: the firmware only transmits while DTR is high",
        ("One program owns the port at a time: close the GUI before testing or flashing", "dim"),
    ], style="os")
    s.box(0.45, 1.28, 2.4, 0.42, "hardware_test.py  (CLI test client)", [
        "same TeensyLink · 130 hardware checks",
    ], style="host")
    s.box(2.95, 1.28, 1.85, 0.42, "PC disk", [
        "downloaded WAVs · power CSV logs",
    ], style="store")

    # PC wiring
    s.wire([(2.64, 6.55), (2.64, 6.12)], "call", label="Qt signals", lpos=(2.64, 6.49))
    s.wire([(2.3, 4.85), (2.3, 4.32)], "cmd")
    s.wire([(1.45, 2.52), (1.45, 2.33)], "cmd")
    s.wire([(3.75, 2.33), (3.75, 2.52)], "evt")
    s.wire([(3.75, 3.77), (3.75, 3.88)], "evt")
    s.wire([(4.12, 4.32), (4.12, 4.85)], "evt")
    s.wire([(4.12, 6.12), (4.12, 6.55)], "call", label="events → tabs", lpos=(4.12, 6.49))
    s.wire([(1.15, 4.85), (1.15, 4.32)], "cmd")
    s.wire([(1.65, 1.7), (1.65, 1.78)], "call", arrow="none")

    # ---------------- USB ----------------
    s.ax.add_line(Line2D([4.8, 5.25, 5.25, 6.85], [2.05, 2.05, 9.37, 9.37], color="#BDBDBD",
                         lw=9, solid_capstyle="butt", solid_joinstyle="miter", zorder=1))
    s.wire([(4.8, 2.12), (5.19, 2.12), (5.19, 9.44), (6.85, 9.44)], "cmd")
    s.wire([(6.85, 9.3), (5.31, 9.3), (5.31, 1.98), (4.8, 1.98)], "evt")
    s.text(5.25, 5.0, "USB CABLE", size=6.2, rotation=90, ha="center", va="center",
           fontweight="bold", color="#555555", bbox=dict(fc="#BDBDBD", ec="none", pad=1))
    s.box(5.45, 3.55, 1.08, 4.9, "USB link", [
        "USB 2.0 High Speed",
        "480 Mbit/s, CDC-ACM",
        "(a virtual COM port)",
        "",
        ("Packet framing", "bold"),
        "[type u8][body …]",
        "body: packed little-",
        "endian struct",
        "COBS encoding: no",
        "0x00 inside a packet,",
        "so 0x00 marks its end",
        "",
        ("Commands", "bold"),
        "0x01–0x7F, PC → board",
        ("Events", "bold"),
        "0x80–0xFF, board → PC",
        "",
        "Each command gets an",
        "Ack(command, status)",
        "Any change: Settings",
        "event (402 bytes)",
        "Telemetry: 83 bytes",
        "every period ms",
        "",
        ("VBUS 5 V powers the", "dim"),
        ("Teensy", "dim"),
    ], style="note", bsize=5.1)

    # ---------------- Teensy ----------------
    s.region(6.65, 1.2, 7.95, 9.12,
             "TEENSY 4.1  —  i.MX RT1062 Arm Cortex-M7 @ 600 MHz with FPU  ·  firmware src/*.cpp "
             "(C++, PlatformIO, Teensy Audio Library)", "loop", alpha=0.12, label_color="#5A4500")

    s.region(6.75, 5.6, 5.85, 4.42, "MAIN CONTEXT  —  main.cpp: setup() once, then loop() forever",
             "loop", alpha=0.3, lsize=6.4, sub=[
                 "setup(): build audio graph → synth → USB Serial → MIDI → INA226 → restore the "
                 ".last preset → align audio updates to frame 17"])

    s.box(6.85, 9.05, 1.65, 0.55, "USB1 device controller", [
        "Teensy core USB Serial driver",
        "with RX / TX buffers",
    ], style="periph")
    s.box(6.85, 7.92, 1.65, 1.05, "protocol.cpp", [
        ("poll():", "code"),
        "Serial.read → collect to 0x00",
        "→ cobsDecode → onPacket()",
        ("sendBody(event, struct):", "code"),
        "cobsEncode → Serial.write",
        ("(skipped while DTR is low)", "dim"),
    ])
    s.box(6.85, 6.4, 1.65, 1.42, "handleCommand()", [
        ("main.cpp", "dim"),
        "switch on the command type",
        "check body size and ranges",
        "→ call the module (right)",
        "reply Ack(command, status)",
        "after a change: Settings",
        "  event = the full state",
        "Ping → Pong (version, SD",
        "  card, power sensor found)",
    ])
    s.box(6.85, 5.7, 1.65, 0.6, "sendTelemetry()", [
        "every period ms: V, mA, CPU,",
        "memory, meters, step, voices",
    ])

    s.box(8.65, 5.7, 1.55, 3.9, "loop()  — one pass", [
        ("1  protocol::poll(onPacket)", "code"),
        ("2  midiInputService()", "code"),
        ("3  sequencerService()", "code"),
        ("4  synthService()", "code"),
        ("5  presetsService()", "code"),
        ("6  recorderService()", "code"),
        ("7  testSoundService()", "code"),
        ("8  serviceMicMeters()", "code"),
        ("9  telemetry, if due", "code"),
        ("10 NoteLatency event", "code"),
        ("11 recorded steps →", "code"),
        ("   Settings (≤ 50 ms)", "code"),
        "",
        "Each service does a little",
        "work and returns. Nothing",
        "waits (SD writes go in small",
        "pieces), so a key is read",
        "within one short pass.",
        "",
        ("Longest pass → loopMaxUs", "dim"),
        ("(shown in the GUI)", "dim"),
    ], bsize=5.1)

    modules = [
        ("power.cpp", ["INA226 over I2C: bus volts and",
                       "shunt voltage → mA, for telemetry"]),
        ("presets.cpp", ["Named presets /presets/*.tsp; autosave",
                         ".last.tsp 2 s after a change, when quiet"]),
        ("recorder.cpp", ["Streams WAV ↔ SD in small pieces through",
                          "a 64 k-sample ring: record, play, download"]),
        ("diagnostics.cpp", ["Test sounds (tone, chord, L/R, sweep);",
                             "DAC, loopback and MIDI self-tests"]),
        ("midi_input.cpp", ["Serial1 bytes → MIDI parser, channel filter",
                            "→ notes, bend, CC1 mod, CC64 sustain"]),
        ("sequencer.cpp", ["Every key enters here: arpeggiator,",
                           "16-step sequencer, pattern recording"]),
        ("synth.cpp", ["8 voices: pick a free voice (or steal the",
                       "oldest), set oscillators, filter, envelopes"]),
    ]
    top, h, gap = 9.6, 0.5, (3.9 - 7 * 0.5) / 6
    centers = {}
    for i, (name, lines) in enumerate(modules):
        y = top - h - i * (h + gap)
        s.box(10.4, y, 2.15, h, name, lines)
        centers[name] = y + h / 2
    # call bus: loop() and handleCommand() both call into the modules
    s.ax.add_line(Line2D([10.3, 10.3], [5.68, centers["power.cpp"]], color="#6E6E6E", lw=0.9,
                         zorder=4))
    for name, cy in centers.items():
        s.wire([(10.3, cy), (10.4, cy)], "call")
        s.dot(10.3, cy)
    s.wire([(10.2, 7.65), (10.3, 7.65)], "call", arrow="none")
    s.dot(10.3, 7.65)
    s.wire([(8.5, 6.55), (8.575, 6.55), (8.575, 5.66), (10.3, 5.66), (10.3, 5.9)], "call",
           arrow="none")
    s.text(10.27, 6.9, "function calls", size=4.8, rotation=90, ha="right", va="center",
           color="#6E6E6E")
    # USB driver <-> protocol <-> dispatcher
    s.wire([(7.3, 9.05), (7.3, 8.97)], "cmd")
    s.wire([(8.05, 8.97), (8.05, 9.05)], "evt")
    s.wire([(7.3, 7.92), (7.3, 7.82)], "cmd")
    s.wire([(8.05, 7.82), (8.05, 7.92)], "evt", label=None)
    s.wire([(8.05, 6.3), (8.05, 6.4)], "evt", arrow="none")
    # note path inside the modules
    for a, b in (("midi_input.cpp", "sequencer.cpp"), ("sequencer.cpp", "synth.cpp")):
        s.wire([(12.1, centers[a] - h / 2), (12.1, centers[b] + h / 2)], "midi")

    # ---------------- audio interrupt ----------------
    s.region(6.75, 1.28, 5.85, 4.08, "AUDIO INTERRUPT  —  Teensy Audio Library", "audio",
             alpha=0.3, lsize=6.4, sub=[
                 "update() every 64 samples = 1.45 ms at 44.1 kHz.",
                 "Started by the I2S input's DMA interrupt; it must",
                 "queue its output block within 340 µs (Sheet 3).",
                 "Objects run in construction order (Sheet 2).",
                 "Pool: 120 audio blocks of 64 samples.",
             ])
    s.box(6.85, 1.95, 1.7, 2.0, "Voice 0 … 7   (×8)", [
        "FM osc → Carrier osc",
        "  × AM osc (multiply)",
        "→ Filter: ladder or SVF",
        "   moved by filter ADSR",
        "→ volume ADSR envelope",
        "",
        ("Each osc: waveform, an", "dim"),
        ("SD recording (1 s, RAM),", "dim"),
        ("or the live mic / A0", "dim"),
    ], style="audio", shadow=2)
    s.box(8.75, 1.95, 1.6, 1.5, "masterBus", [
        "Σ 8 voices in float",
        "→ volume → DC block",
        "→ bitcrusher → chorus",
        "→ delay → + reverb",
        "→ limiter (no look-",
        "  ahead) → L, R, mono",
    ], style="audio")
    s.box(10.5, 1.95, 1.05, 1.5, "outputMixer", [
        "L and R",
        "AudioMixer4:",
        "0 synth",
        "1 SD playback",
        "2 test sine",
    ], style="audio")
    s.box(11.7, 1.95, 0.82, 1.5, "i2sOutput", [
        "AudioOutput-",
        "I2S: queues",
        "the block for",
        "the DMA",
    ], style="audio")
    s.box(9.45, 4.15, 1.45, 0.88, "sdCapture", [
        ("AudioCaptureRing", "dim"),
        "mic, or the synth's",
        "mono mix (resample)",
        "→ ring → recorder.cpp",
    ], style="audio")
    s.box(11.05, 3.62, 1.47, 1.41, "Live inputs", [
        "I2S in L (mic)",
        "  → micBoost ×8",
        "ADC A0",
        "  → analogLevel ×1.38",
        "Peak / RMS meters",
        "I2S in R → loopback",
        "  queue (self-test)",
    ], style="audio")
    s.box(6.85, 1.36, 0.8, 0.5, "latencyProbe", ["runs 1st: note", "→ DAC timing"],
          style="audio", tsize=5.4, bsize=4.9)
    s.box(7.72, 1.36, 0.83, 0.5, "deadlineMon.", ["after output:", "in time?"],
          style="audio", tsize=5.4, bsize=4.9)
    s.box(8.75, 1.36, 1.6, 0.5, "masterReverb", [
        "runs after the output; its wet",
        "sound returns next update",
    ], style="audio", tsize=5.8, bsize=4.9)
    s.box(10.5, 1.36, 1.05, 0.5, "sdPlayback", ["recorder.cpp's", "ring → mixer 1"],
          style="audio", tsize=5.8, bsize=4.9)
    s.box(11.7, 1.36, 0.82, 0.5, "testSine", ["diagnostics", "→ mixer 2"], style="audio",
          tsize=5.8, bsize=4.9)

    # audio wiring
    s.wire([(8.55, 2.7), (8.75, 2.7)], "audio")
    s.wire([(10.35, 2.7), (10.5, 2.7)], "audio")
    s.wire([(11.55, 2.7), (11.7, 2.7)], "audio")
    s.wire([(9.3, 1.95), (9.3, 1.86)], "audio")
    s.wire([(9.85, 1.86), (9.85, 1.95)], "audio")
    s.wire([(11.0, 1.86), (11.0, 1.95)], "audio")
    s.wire([(11.9, 1.86), (11.9, 1.905), (11.3, 1.905), (11.3, 1.95)], "audio", lw=1.2)
    s.wire([(11.05, 3.82), (8.55, 3.82)], "audio",
           label="live input (Microphone / Analog oscillator types)", lpos=(10.55, 3.82), lsize=4.5)
    s.wire([(11.05, 4.55), (10.9, 4.55)], "audio")
    s.wire([(10.15, 3.45), (10.15, 4.15)], "audio", label="mono", lpos=(10.15, 3.62), lsize=4.5)
    # parameters: written by loop(), read by the interrupt
    s.wire([(11.1, 5.7), (11.1, 5.47), (9.18, 5.47), (9.18, 3.45)], "call", lw=1.1)
    s.wire([(9.18, 3.62), (8.55, 3.62)], "call", lw=1.1)
    s.dot(9.18, 3.62)
    s.text(11.2, 5.52, "PARAMETERS: written by loop(), read by the interrupt",
           size=4.7, va="bottom", color="#555555")

    # ---------------- chip peripherals ----------------
    s.region(12.72, 1.28, 1.78, 8.74, "CHIP PERIPHERALS", "periph", alpha=0.3, lsize=6.2,
             sub=["hardware inside the i.MX RT1062"])
    s.box(12.82, centers["power.cpp"] - 0.25, 1.58, 0.5, "LPI2C1  (Wire)", [
        "I2C master: SDA pin 18,", "SCL pin 19, 400 kHz"], style="periph")
    s.box(12.82, centers["recorder.cpp"] - 0.27, 1.58, 0.9, "uSDHC1", [
        "SD host controller,", "4-bit SDIO to the", "built-in card slot",
        ("SdFat library (FAT32 /", "dim"), ("exFAT files)", "dim")], style="periph")
    s.box(12.82, centers["midi_input.cpp"] - 0.27, 1.58, 0.62, "LPUART6  (Serial1)", [
        "RX pin 0, 31 250 baud;", "its interrupt fills a",
        "1 KB+ receive buffer"], style="periph")
    s.box(12.82, 4.15, 1.58, 0.88, "SAI1 receive", [
        "I2S in, data pin 8;", "eDMA fills a buffer.",
        ("Its DMA interrupt", "bold"), ("starts each audio update", "bold")], style="periph")
    s.box(12.82, 3.5, 1.58, 0.55, "ADC + DMA", ["pin 14 (A0), resampled", "to 44.1 kHz"],
          style="periph")
    s.box(12.82, 2.05, 1.58, 1.3, "SAI1 transmit", [
        "I2S master: BCLK pin 21,", "LRCLK pin 20, data pin 7",
        "eDMA sends a 2-half", "buffer (32 frames each",
        "= 0.73 ms); the update", "refills the half not playing"], style="periph")
    s.box(12.82, 1.38, 1.58, 0.55, "USB1  (left edge)", [
        "the USB controller is", "drawn at top left"], style="periph", tsize=5.6, bsize=4.9)

    # ---------------- external hardware ----------------
    s.region(14.68, 1.2, 2.12, 9.12, "EXTERNAL HARDWARE", "ext", alpha=0.18, lsize=6.4,
             label_color="#303030")
    s.box(14.78, centers["power.cpp"] - 0.3, 1.92, 0.6, "INA226  (I2C 0x44)", [
        "current / voltage monitor,", "0.1 Ω shunt in the DAC's 5 V"], style="ext")
    s.box(14.78, centers["recorder.cpp"] - 0.3, 1.92, 1.0, "microSD card", [
        ("/recordings/*.wav", "code"), "  16-bit mono 44.1 kHz",
        ("/presets/*.tsp", "code"), ("/presets/.last.tsp", "code"), "  (autosave)"], style="store")
    s.box(14.78, centers["midi_input.cpp"] - 0.42, 1.92, 0.82, "DIN MIDI input", [
        "MIDI keyboard → DIN-5", "→ PC817 optocoupler", "→ pin 0, 270 Ω pull-up",
        "(electrically isolated)"], style="ext")
    s.box(14.78, 4.15, 1.92, 0.88, "INMP441 microphone", [
        "I2S MEMS mic, L channel", "SD → pin 8", "SCK pin 21, WS pin 20",
        "(shared with the DAC)"], style="ext")
    s.box(14.78, 3.5, 1.92, 0.55, "Analog input  (A0)", ["±3.3 V in → divider", "→ ±1.1 V at pin 14"],
          style="ext")
    s.box(14.78, 1.9, 1.92, 1.45, "PCM5102A DAC", [
        "I2S stereo DAC,", "2.1 Vrms at full scale", "DIN ← pin 7, BCK ← 21,",
        "LCK ← 20; SCK to GND:", "its PLL runs from BCK", "XSMT high = unmuted",
        ("→ line out L / R → amp", "bold")], style="ext")

    # peripheral wiring
    s.wire([(12.55, centers["power.cpp"]), (12.82, centers["power.cpp"])], "i2c", arrow="start")
    s.wire([(14.4, centers["power.cpp"]), (14.78, centers["power.cpp"])], "i2c", arrow="both")
    for name in ("presets.cpp", "recorder.cpp"):
        s.wire([(12.55, centers[name]), (12.82, centers[name])], "file", arrow="both")
    s.wire([(14.4, centers["recorder.cpp"] + 0.2), (14.78, centers["recorder.cpp"] + 0.2)], "file",
           arrow="both")
    s.wire([(12.82, centers["midi_input.cpp"]), (12.55, centers["midi_input.cpp"])], "midi")
    s.wire([(14.78, centers["midi_input.cpp"]), (14.4, centers["midi_input.cpp"])], "midi")
    s.wire([(14.78, 4.6), (14.4, 4.6)], "audio")
    s.wire([(12.82, 4.6), (12.52, 4.6)], "audio")
    s.wire([(14.78, 3.78), (14.4, 3.78)], "audio")
    s.wire([(12.82, 3.78), (12.52, 3.78)], "audio")
    s.wire([(12.52, 2.7), (12.82, 2.7)], "audio")
    s.wire([(14.4, 2.7), (14.78, 2.7)], "audio")
    s.wire([(12.82, 4.3), (12.62, 4.3), (12.62, 5.15)], "irq", arrow="end")
    s.text(12.6, 5.22, "IRQ starts update()", size=4.6, ha="right", va="center", color="#C0392B")

    # ---------------- traces ----------------
    s.badge(14.78, centers["midi_input.cpp"] + 0.4, "1")
    s.badge(12.82, centers["midi_input.cpp"] + 0.35, "2")
    s.badge(10.4, centers["midi_input.cpp"] + 0.25, "3")
    s.badge(10.4, centers["sequencer.cpp"] + 0.25, "4")
    s.badge(10.4, centers["synth.cpp"] + 0.25, "5")
    s.badge(6.85, 3.95, "6")
    s.badge(8.75, 3.45, "7")
    s.badge(14.78, 3.35, "8")

    s.badge(0.45, 7.57 + 0.78, "A", TRACE_SLIDER)
    s.badge(1.93, 6.12, "B", TRACE_SLIDER)
    s.badge(0.45, 4.32, "C", TRACE_SLIDER)
    s.badge(5.45, 8.45, "D", TRACE_SLIDER)
    s.badge(6.85, 8.97, "E", TRACE_SLIDER)
    s.badge(6.85, 7.82, "F", TRACE_SLIDER)
    s.badge(9.95, 3.45, "G", TRACE_SLIDER)
    s.badge(3.45, 6.12, "H", TRACE_SLIDER)

    # ---------------- footer ----------------
    s.legend(0.2, 0.12, 7.75, 0.98)
    s.ax.add_patch(Rectangle((8.05, 0.12), 4.15, 0.98, fc="white", ec="#303030", lw=0.9, zorder=1))
    s.text(8.13, 1.05, "TWO PATHS TO FOLLOW ON THIS SHEET", size=6.4, fontweight="bold")
    s.badge(8.2, 0.84, "1", TRACE_KEY, r=0.07)
    s.text(8.32, 0.91, "Key press → sound: 1 key on the MIDI keyboard  2 UART gets 3 bytes\n"
           "3 loop() parses them  4 sequencer routes the note  5 synth starts a voice\n"
           "6 next audio update renders it  7 bus → mixer → I2S DMA  8 DAC: sound\n"
           "≈1.7 ms median (max 2.4) from handling the note to the DAC (Sheet 3)",
           size=5.0, linespacing=1.25)
    s.badge(8.2, 0.32, "A", TRACE_SLIDER, r=0.07)
    s.text(8.32, 0.39, "GUI slider → sound: A slider moves  B throttled to 40 ms  C packed\n"
           "+ COBS  D USB  E decoded  F handled, Ack + Settings sent back\n"
           "G bus uses the new value next update  H the GUI refreshes",
           size=5.0, linespacing=1.25)
    s.title_block(12.3, 0.12, 4.5, 0.98, 1, SHEETS, "Sheet 1 — System overview", revision_text())
    return s


def main() -> int:
    from sheet2 import sheet_audio
    from sheet3 import sheet_timing
    sheets = [sheet_overview(), sheet_audio(SHEETS, revision_text()),
              sheet_timing(SHEETS, revision_text())]
    problems = []
    for n, sheet in enumerate(sheets, 1):
        for p in sheet.check_overflow():
            problems.append(f"sheet {n}: {p}")
    for p in problems:
        print("OVERFLOW", p)
    pdf_path = HERE / "teensy_synth_lab_block_diagram.pdf"
    with PdfPages(pdf_path) as pdf:
        for n, sheet in enumerate(sheets, 1):
            pdf.savefig(sheet.fig)
            sheet.fig.savefig(HERE / f"sheet{n}.png", dpi=150)
    print("wrote", pdf_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
