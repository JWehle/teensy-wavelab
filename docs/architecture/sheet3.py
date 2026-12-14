"""Sheet 3: timing, the audio deadline, the USB packet format, and a round trip."""
from __future__ import annotations

import re
from pathlib import Path

from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle

from diagram_kit import MONO, STYLES, WIRES, Sheet

PROTOCOL_H = Path(__file__).resolve().parents[2] / "src" / "protocol.h"


def protocol_enum(name: str):
    """(value, name) pairs of an enum in src/protocol.h, so the tables stay current."""
    text = PROTOCOL_H.read_text(encoding="utf-8")
    body = re.search(r"enum class " + name + r"\s*:\s*uint8_t\s*\{(.*?)\};", text, re.S).group(1)
    return [(int(v, 0), n) for n, v in re.findall(r"^\s*(\w+)\s*=\s*(0x[0-9A-Fa-f]+|\d+)", body, re.M)]


def bar(s, x0, x1, y, h, fc, ec, text=None, size=4.9, color="#111111", hatch=None):
    s.ax.add_patch(Rectangle((x0, y - h / 2), x1 - x0, h, fc=fc, ec=ec, lw=0.8, hatch=hatch, zorder=3))
    if text:
        s.ax.text((x0 + x1) / 2, y, text, fontsize=size, ha="center", va="center", color=color,
                  family="DejaVu Sans", zorder=5)


def byte_row(s, x, y, cells, w=0.36, h=0.26):
    for i, (value, label, fill) in enumerate(cells):
        cx = x + i * w
        s.ax.add_patch(Rectangle((cx, y), w, h, fc=fill, ec="#404040", lw=0.8, zorder=3))
        s.ax.text(cx + w / 2, y + h / 2, value, fontsize=6.0, family=MONO, fontweight="bold",
                  ha="center", va="center", zorder=5)
        if label:
            s.ax.text(cx + w / 2, y - 0.04, label, fontsize=4.3, ha="center", va="top",
                      color="#444444", family="DejaVu Sans", zorder=5, linespacing=1.1)
    return x + len(cells) * w


def sheet_timing(sheets: int, revision: str) -> Sheet:
    s = Sheet("TEENSY SYNTH LAB — TIMING & PROTOCOL",
              "Sheet 3: how long a note takes, the deadline inside every audio update, the bytes on "
              "the USB cable, and one slider move from start to finish")

    # ================= A: key press to sound =================
    s.region(0.2, 5.95, 8.2, 4.35, "A ·  KEY PRESS → SOUND, DRAWN TO SCALE  (DIN MIDI keyboard)",
             "loop", alpha=0.25, lsize=6.6)
    t0, k = 1.85, 1.5   # x of 0 ms, inches per ms
    X = lambda ms: t0 + ms * k
    lanes = [("MIDI cable, 31 250 baud", 9.62), ("UART interrupt + loop()", 9.27),
             ("synthNoteOn()", 8.92), ("wait for next update", 8.57), ("audio update renders", 8.22),
             ("block queued → DAC", 7.87)]
    for name, y in lanes:
        s.text(0.32, y, name, size=5.2, va="center", fontweight="bold")
        s.ax.add_line(Line2D([X(0), X(4.0)], [y, y], color="#DDDDDD", lw=0.6, zorder=1))
    fill, edge = STYLES["periph"]
    for i, label in enumerate(["0x90  note-on", "note number", "velocity"]):
        bar(s, X(0.32 * i), X(0.32 * (i + 1)), 9.62, 0.22, "#E8DAEF", "#8E44AD", label, size=4.6)
    s.text(X(0.98), 9.62, "3 bytes × 10 bits × 32 µs = 0.96 ms (0.64 ms with running status)",
           size=4.6, va="center", color="#8E44AD")
    bar(s, X(0.96), X(1.0), 9.27, 0.22, "#8E44AD", "#8E44AD")
    s.text(X(1.06), 9.27, "UART stores the byte; the next loop() pass parses it (microseconds)",
           size=4.6, va="center")
    s.ax.plot([X(1.0)], [8.92], marker="v", color="#C0392B", ms=6, zorder=5)
    s.text(X(1.06), 8.92, "voice starts, envelopes noteOn(), latency probe marked  ← t = 0 for the "
           "measurement", size=4.6, va="center")
    bar(s, X(1.0), X(2.45), 8.57, 0.22, "#FBE3D6", "#C55A11", hatch="////")
    s.text(X(2.5), 8.57, "0 – 1.45 ms: depends where in the update cycle the note lands", size=4.6,
           va="center")
    bar(s, X(1.75), X(1.75 + 0.263), 8.22, 0.22, "#C55A11", "#C55A11")
    s.text(X(2.07), 8.22, "≤ 340 µs (fullest patch 263 µs)", size=4.6, va="center")
    bar(s, X(2.013), X(2.69), 7.87, 0.22, "#DCE6F2", "#1F4E79", "waits its half-buffer, plays",
        size=4.4)
    s.ax.plot([X(2.69)], [7.87], marker="*", color="#1F4E79", ms=7, zorder=6)
    s.text(X(2.75), 7.87, "first sample into the DAC", size=4.6, va="center")
    # axis
    s.ax.add_line(Line2D([X(0), X(4.0)], [7.55, 7.55], color="#303030", lw=0.9))
    for i in range(9):
        ms = i * 0.5
        s.ax.add_line(Line2D([X(ms), X(ms)], [7.55, 7.6], color="#303030", lw=0.8))
        s.text(X(ms), 7.5, f"{ms:g} ms", size=4.6, ha="center")
    # measured
    for ms, label, yy in ((2.69, "median: 1.69 ms after the note is handled", 7.22),
                          (3.44, "worst: 2.44 ms", 7.05)):
        s.ax.add_line(Line2D([X(ms), X(ms)], [yy, 7.87], color="#1F4E79", lw=0.8, ls=(0, (2, 1.5)),
                             zorder=2))
        s.wire([(X(1.0), yy), (X(ms), yy)], "audio", lw=0.9, arrow="both")
        s.text(X(ms) + 0.05, yy, label, size=4.6, va="center", color="#1F4E79")
    s.text(0.32, 7.13, "MEASURED on this board\n(hardware_test.py,\nbitcrusher on)", size=4.7,
           va="center", fontweight="bold", color="#1F4E79")
    s.box(0.32, 6.03, 7.98, 0.88, "What keeps it short  (each one was a design choice in the firmware)", [
        "• 64-sample audio blocks (1.45 ms) instead of the library's 128 halve the wait for an update   "
        "• updates aligned to frame 17 of the DAC's half-buffer",
        "• the master bus runs in the same update as the voices   • the reverb runs after the block is "
        "queued   • the limiter has no look-ahead",
        "• loop() never blocks: SD work goes in small pieces   • the arpeggiator's first note plays at "
        "once   • recording a key never delays it",
        "Key down → first sample at the DAC: about 2.7 ms typical, at most about 3.4 ms, plus the "
        "PCM5102A's own interpolation filter delay (well under 1 ms).",
    ], style="note", tsize=5.8, bsize=4.8)

    # ================= B: one audio update =================
    s.region(8.55, 5.95, 8.25, 4.35, "B ·  ONE AUDIO UPDATE AND ITS DEADLINE  (1 frame = 22.7 µs)",
             "audio", alpha=0.25, lsize=6.6)
    f0, fk = 10.55, 0.094   # x of frame 0, inches per frame
    F = lambda fr: f0 + fr * fk
    rows = [("DAC plays", 9.62), ("input DMA interrupt", 9.27), ("audio update", 8.92),
            ("after the block", 8.57), ("loop()", 8.22)]
    for name, y in rows:
        s.text(8.68, y, name, size=5.2, va="center", fontweight="bold")
    bar(s, F(0), F(32), 9.62, 0.22, "#E6E0EE", "#6A4C93", "half-buffer A: 32 frames = 0.73 ms", size=4.6)
    bar(s, F(32), F(64), 9.62, 0.22, "#E6E0EE", "#6A4C93", "half-buffer B", size=4.6)
    s.ax.plot([F(17)], [9.27], marker="v", color="#C0392B", ms=6, zorder=5)
    s.text(F(17.6), 9.27, "frame 17: update starts", size=4.6, va="center")
    s.text(F(33), 9.27, "(audioAlignUpdates sets this at power-up)", size=4.6, va="center")
    bar(s, F(17), F(28.6), 8.92, 0.22, "#C55A11", "#C55A11", "263 µs", size=4.6, color="white")
    bar(s, F(28.6), F(32), 8.92, 0.22, "#FFFFFF", "#C55A11", "", size=4.4)
    s.text(F(30.3), 8.73, "77 µs spare", size=4.3, ha="center", va="center", color="#C55A11")
    s.ax.add_line(Line2D([F(32), F(32)], [8.05, 9.78], color="#C0392B", lw=1.3, ls=(0, (3, 1.5)),
                         zorder=6))
    s.text(F(32.4), 8.92, "DEADLINE: block queued before frame 32\n(340 µs after the start)", size=4.6,
           va="center", color="#C0392B", fontweight="bold")
    bar(s, F(28.6), F(34.5), 8.57, 0.22, "#FBE3D6", "#C55A11", "reverb, capture", size=4.2)
    s.text(F(35), 8.57, "deadline monitor, reverb, recording, meters", size=4.6, va="center")
    bar(s, F(0), F(17), 8.22, 0.22, "#FFF2CC", "#B07D00", "loop() runs", size=4.6)
    bar(s, F(34.5), F(64), 8.22, 0.22, "#FFF2CC", "#B07D00",
        "loop() runs whenever the interrupt is idle", size=4.6)
    s.ax.add_line(Line2D([F(0), F(64)], [7.92, 7.92], color="#303030", lw=0.9))
    for fr in range(0, 65, 8):
        s.ax.add_line(Line2D([F(fr), F(fr)], [7.92, 7.97], color="#303030", lw=0.8))
        s.text(F(fr), 7.87, f"{fr}\n{fr * 22.68:.0f} µs", size=4.4, ha="center", linespacing=1.1)
    s.text(F(64) + 0.05, 7.92, "frames", size=4.4, va="center")
    s.text(8.68, 7.35, "One update every 64 frames (1.45 ms). If an update misses the deadline even "
           "once, the output falls half a block\n(0.73 ms) behind for as long as sound keeps playing. "
           "That is why the heavy reverb runs after the block is queued and\nwhy the Latency tab "
           "counts late updates (it has been 0 on every test of the fullest patch).",
           size=4.9, va="top", linespacing=1.3)
    # RAM2 map
    s.text(8.68, 6.62, "RAM2 (512 KB\nDMAMEM) use", size=5.0, va="center", fontweight="bold")
    r0, rk = 10.0, 6.6 / 512
    segs = [(258, "SD recordings for the 3 columns\n3 × 1 s × 44.1 k × 16 bit = 258 KB", "#DDF2EE",
             "#138D75"),
            (128, "SD audio ring\n64 k samples = 128 KB", "#DDF2EE", "#138D75"),
            (50, "reverb\n50 KB", "#FBE3D6", "#C55A11"),
            (76, "other / free", "#FFFFFF", "#909090")]
    x = r0
    for kb, label, fc, ec in segs:
        bar(s, x, x + kb * rk, 6.62, 0.42, fc, ec, label, size=4.4)
        x += kb * rk

    # ================= C: packets =================
    s.region(0.2, 1.2, 8.2, 4.6, "C ·  USB PACKETS  (PROTOCOL.md has every body layout)", "host",
             alpha=0.25, lsize=6.6)
    raw_c, cobs_c, end_c = "#FDEBD0", "#FFF8E1", "#F5B7B1"
    s.text(0.32, 5.45, "NoteOn, PC → board", size=5.4, fontweight="bold")
    xe = byte_row(s, 0.32, 5.03, [("14", "type\nNoteOn", raw_c), ("3C", "note\n60 = C4", raw_c),
                                  ("64", "velocity\n100", raw_c)])
    s.wire([(xe + 0.08, 5.16), (xe + 0.6, 5.16)], "cmd", label="COBS", lpos=(xe + 0.34, 5.3), lsize=4.6)
    byte_row(s, xe + 0.68, 5.03, [("04", "code", cobs_c), ("14", "", cobs_c), ("3C", "", cobs_c),
                                  ("64", "", cobs_c), ("00", "end", end_c)])
    s.text(4.85, 5.45, "Ack, board → PC  (reply to that NoteOn)", size=5.4, fontweight="bold")
    xe = byte_row(s, 4.85, 5.03, [("83", "type\nAck", raw_c), ("14", "command\nNoteOn", raw_c),
                                  ("00", "status\nOk", raw_c)], w=0.32)
    s.wire([(xe + 0.06, 5.16), (xe + 0.4, 5.16)], "evt", label="COBS", lpos=(xe + 0.23, 5.3), lsize=4.6)
    byte_row(s, xe + 0.46, 5.03, [("03", "", cobs_c), ("83", "", cobs_c), ("14", "", cobs_c),
                                  ("01", "", cobs_c), ("00", "end", end_c)], w=0.28)
    s.text(0.32, 4.56, "COBS (Consistent Overhead Byte Stuffing) removes every 0x00 from the packet: "
           "each code byte says how far ahead the next zero was.\nThat frees 0x00 to mark the end of a "
           "packet, so a receiver that starts mid-stream resyncs at the next 0x00. Cost: 1 byte per "
           "packet.", size=4.9, linespacing=1.3)
    cmds, evts, stats = protocol_enum("Command"), protocol_enum("Event"), protocol_enum("Status")
    s.text(0.32, 4.1, f"COMMANDS  PC → board  ({len(cmds)})", size=5.4, fontweight="bold",
           color="#B35900")
    half = (len(cmds) + 1) // 2
    for i, (v, n) in enumerate(cmds):
        s.text(0.32 + (i // half) * 2.05, 3.93 - (i % half) * 0.148, f"0x{v:02X}  {n}", size=4.9,
               family=MONO)
    s.text(4.5, 4.1, f"EVENTS  board → PC  ({len(evts)})", size=5.4, fontweight="bold", color="#B35900")
    half_e = (len(evts) + 1) // 2
    for i, (v, n) in enumerate(evts):
        s.text(4.5 + (i // half_e) * 1.95, 3.93 - (i % half_e) * 0.148, f"0x{v:02X}  {n}", size=4.9,
               family=MONO)
    s.text(4.5, 2.05, "ACK STATUS CODES", size=5.4, fontweight="bold", color="#B35900")
    for i, (v, n) in enumerate(stats):
        s.text(4.5 + (i // 4) * 1.95, 1.88 - (i % 4) * 0.148, f"{v}  {n}", size=4.9, family=MONO)

    # ================= D: round trip =================
    s.region(8.55, 1.2, 8.25, 4.6, "D ·  ONE SLIDER MOVE, START TO FINISH  (Effects tab → sound → GUI)",
             "gui", alpha=0.25, lsize=6.6)
    heads = [("Effects tab", "gui"), ("MainWindow", "gui"), ("TeensyLink", "host"), ("USB", "os"),
             ("protocol +\nhandleCommand", "loop"), ("synth.cpp", "loop"), ("audio\ninterrupt", "audio")]
    xs = [9.4 + i * 1.11 for i in range(len(heads))]
    for (name, style), x in zip(heads, xs):
        fill, edge = STYLES[style]
        s.ax.add_patch(Rectangle((x - 0.49, 5.0), 0.98, 0.36, fc=fill, ec=edge, lw=1.0, zorder=3))
        s.ax.text(x, 5.18, name, fontsize=5.2, ha="center", va="center", fontweight="bold",
                  family="DejaVu Sans", zorder=5, linespacing=1.0)
        s.ax.add_line(Line2D([x, x], [2.05, 5.0], color="#9A9A9A", lw=0.8, ls=(0, (3, 2)), zorder=1))
    msgs = [
        (0, 1, "changed (Qt signal)", "call"),
        (1, 1, "ThrottledSender: now, then ≤ every 40 ms", "call"),
        (1, 2, "send(SET_MASTER, …)", "cmd"),
        (2, 3, "pack + COBS + 0x00", "cmd"),
        (3, 4, "bytes into USB Serial", "cmd"),
        (4, 4, "next loop() pass: poll() decodes", "call"),
        (4, 5, "synthSetMaster(): check, store", "call"),
        (5, 6, "configure(): new parameters", "call"),
        (6, 6, "next update (≤ 1.45 ms) sounds new", "audio"),
        (4, 3, "Settings event (402 bytes)", "evt"),
        (4, 3, "Ack(SET_MASTER, Ok)", "evt"),
        (3, 2, "reader thread: decode → queue", "evt"),
        (2, 1, "poll() every 15 ms", "evt"),
        (1, 0, "refresh controls (not while still sending)", "call"),
    ]
    y = 4.82
    for i, (a, b, label, kind) in enumerate(msgs):
        if a == b:
            x = xs[a]
            s.wire([(x, y + 0.04), (x + 0.22, y + 0.04), (x + 0.22, y - 0.06), (x, y - 0.06)], kind,
                   lw=1.0)
            tx, ha = (x - 0.05, "right") if a >= 5 else (x + 0.27, "left")
            s.text(tx, y - 0.01, label, size=4.6, va="center", ha=ha, color=WIRES[kind][0],
                   bbox=dict(fc="white", ec="none", pad=0.3, alpha=0.9))
        else:
            s.wire([(xs[a], y), (xs[b], y)], kind, lw=1.0)
            s.text((xs[a] + xs[b]) / 2, y + 0.075, label, size=4.6, va="center", ha="center",
                   color=WIRES[kind][0], bbox=dict(fc="white", ec="none", pad=0.2, alpha=0.9))
        s.badge(8.78, y, str(i + 1), "#7F7F7F", r=0.06)
        y -= 0.2
    s.box(8.68, 1.3, 7.98, 0.68, "Where things run", [
        "PC — Qt GUI thread: every widget, timer and send · reader thread: receives USB bytes so the "
        "window never waits.",
        "Teensy — loop(): everything that isn't sound (commands, MIDI parsing, sequencer, SD) · audio "
        "interrupt every 1.45 ms: all sound.",
        "Driver interrupts (USB, UART, I2S and ADC DMA) only move bytes into buffers and return.",
    ], style="note", tsize=5.8, bsize=4.8)

    s.legend(0.2, 0.12, 7.75, 0.98, wire_kinds=["audio", "call", "cmd", "evt", "midi", "irq"],
             block_styles=["gui", "host", "os", "loop", "audio", "periph"])
    s.ax.add_patch(Rectangle((8.05, 0.12), 4.15, 0.98, fc="white", ec="#303030", lw=0.9, zorder=1))
    s.text(8.13, 1.05, "WHERE THE NUMBERS COME FROM", size=6.4, fontweight="bold")
    s.text(8.13, 0.88, "Latency, update time and late-update counts were measured on\n"
           "this board by host/hardware_test.py (the firmware times each note\n"
           "with AudioLatencyProbe). Byte rates and sizes are from the MIDI\n"
           "spec and src/protocol.h; RAM sizes from the source.",
           size=5.0, linespacing=1.3)
    s.title_block(12.3, 0.12, 4.5, 0.98, 3, sheets, "Sheet 3 — Timing & protocol", revision)
    return s
