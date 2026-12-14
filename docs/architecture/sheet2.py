"""Sheet 2: the audio engine (everything that runs inside the audio interrupt)."""
from __future__ import annotations

from matplotlib.lines import Line2D

from diagram_kit import Sheet


def sheet_audio(sheets: int, revision: str) -> Sheet:
    s = Sheet("TEENSY SYNTH LAB — AUDIO ENGINE",
              "Sheet 2: inside the audio interrupt — Teensy Audio Library objects (audio_system.cpp, "
              "master_bus.cpp) and how they are wired")

    # ================= left: live inputs and meters =================
    s.region(0.2, 3.3, 2.95, 7.0, "LIVE INPUTS & METERS", "audio", alpha=0.25, lsize=6.6)
    s.box(0.3, 9.3, 1.3, 0.55, "SAI1 receive", ["I2S data in, pin 8", "(INMP441 mic)"], style="periph")
    s.box(1.75, 9.3, 1.3, 0.55, "ADC + DMA", ["pin 14 (A0)", "±3.3 V network"], style="periph")
    s.box(0.3, 8.2, 1.3, 0.85, "microphoneInput", [("AudioInputI2S", "dim"), "out 0 = L: mic",
                                                    "out 1 = R: loopback", "  jumper (self-test)"],
          style="audio", tsize=5.9)
    s.box(1.75, 8.2, 1.3, 0.85, "analogInput", [("AudioInputAnalog", "dim"), "pin 14 sampled,",
                                                "filtered to 44.1 kHz"], style="audio", tsize=5.9)
    s.box(0.3, 7.3, 1.3, 0.62, "micBoost", [("AudioAmplifier", "dim"), "×8: the mic is quiet"],
          style="audio", tsize=5.9)
    s.box(1.75, 7.3, 1.3, 0.62, "analogLevel", [("AudioAmplifier", "dim"), "×1.38: ±3.3 V = full"],
          style="audio", tsize=5.9)
    s.wire([(0.95, 9.3), (0.95, 9.05)], "audio")
    s.wire([(2.4, 9.3), (2.4, 9.05)], "audio")
    s.wire([(0.95, 8.2), (0.95, 7.92)], "audio")
    s.wire([(2.4, 8.2), (2.4, 7.92)], "audio")
    s.wire([(1.3, 7.3), (1.3, 7.05)], "audio", arrow="none")
    s.flag(1.3, 7.0, "MIC ×8", point="right")
    s.wire([(2.75, 7.3), (2.75, 7.05)], "audio", arrow="none")
    s.flag(2.6, 7.0, "A0", point="right")
    s.text(0.3, 6.88, "→ live inputs of the voices", size=4.6, color="#1F4E79")

    meters = [("microphonePeak", 6.05, ["AudioAnalyzePeak", "mic level meter"]),
              ("microphoneRms", 5.3, ["AudioAnalyzeRMS", "mic loudness meter"]),
              ("microphoneRecordQueue", 4.55, ["AudioRecordQueue", "raw mic for self-tests"])]
    for name, y, lines in meters:
        s.box(0.38, y, 1.22, 0.62, name, [(lines[0], "dim"), lines[1]], style="audio", tsize=5.2,
              bsize=4.9)
        s.wire([(0.27, y + 0.31), (0.38, y + 0.31)], "audio", lw=1.1)
    s.ax.add_line(Line2D([0.3, 0.27, 0.27], [8.6, 8.6, 4.05], color="#1F4E79", lw=1.3))
    s.wire([(0.27, 4.05), (0.42, 4.05)], "audio", arrow="none", lw=1.3)
    s.flag(0.42, 4.05, "MIC RAW", point="right")
    s.text(1.38, 4.05, "→ capture", size=4.6, va="center", color="#1F4E79")
    s.box(1.75, 6.05, 1.3, 0.62, "analogPeak", [("AudioAnalyzePeak", "dim"), "A0 level meter"],
          style="audio", tsize=5.2, bsize=4.9)
    s.wire([(2.4, 7.3), (2.4, 6.67)], "audio")
    s.box(1.75, 4.55, 1.3, 0.62, "loopbackRightQueue", [("AudioRecordQueue", "dim"),
                                                        "loopback self-test"],
          style="audio", tsize=5.2, bsize=4.9)
    s.wire([(1.6, 8.35), (1.67, 8.35), (1.67, 4.86), (1.75, 4.86)], "audio", lw=1.1)
    s.box(0.3, 3.4, 2.75, 0.52, "Who reads these", [
        "loop() reads the meters (serviceMicMeters) for telemetry;",
        "the self-tests read the queues (diagnostics.cpp)"], style="note", tsize=5.6, bsize=4.9)

    # ================= centre: one voice =================
    s.region(3.3, 3.3, 8.3, 7.0, "ONE VOICE  —  voice i of 8 (all identical; synth.cpp drives them)",
             "audio", alpha=0.25, lsize=6.6, sub=[
                 "Trapezoids are AudioConnections that synth.cpp disconnects and reconnects when a "
                 "column's type or the filter type changes: only one input is live at a time."])
    s.box(3.4, 9.42, 1.6, 0.42, "carrierShape", [("AudioSynthWaveformDc: symmetry", "dim")],
          style="audio", tsize=5.6, bsize=4.7)
    col_fm = [("voiceFm[i]", ["AudioSynthWaveform", "sine, square, triangle, ramps,", "noise, pulse …"]),
              ("fmSamples[i]", ["AudioSynthSample", "an SD recording played as", "one period (RAM2)"]),
              ("liveFms[i]", ["AudioLiveGain", "in ← MIC ×8 or A0", "gain + offset"])]
    col_car = [("voiceCarriers[i]", ["AudioSynthWaveformModulated", "in 0: FM (exponential)",
                                     "in 1: shape ← carrierShape", "freq from the MIDI note"]),
               ("carrierSamples[i]", ["AudioSynthSample", "in 0: FM", "plays the recording"]),
               ("liveCarriers[i]", ["AudioLiveGain", "in ← MIC ×8 or A0", "(a live carrier)"])]
    col_am = [("voiceAm[i]", ["AudioSynthWaveform", "AM modulator", "(offset 1 + index · wave)"]),
              ("amSamples[i]", ["AudioSynthSample", "recording as the", "AM wave"]),
              ("liveAms[i]", ["AudioLiveGain", "in ← MIC ×8 or A0", "(live AM)"])]
    fm_y = [(8.62, 0.7), (7.87, 0.68), (7.12, 0.68)]
    car_y = [(8.55, 0.98), (7.87, 0.62), (7.12, 0.68)]
    am_y = [(5.95, 0.68), (5.2, 0.68), (4.45, 0.68)]
    for (name, lines), (y, h) in zip(col_fm, fm_y):
        s.box(3.4, y, 1.6, h, name, [(lines[0], "dim")] + lines[1:], style="audio", tsize=5.9,
              bsize=4.8, mono_title=True)
    for (name, lines), (y, h) in zip(col_car, car_y):
        s.box(5.55, y, 1.6, h, name, [(lines[0], "dim")] + lines[1:], style="audio", tsize=5.9,
              bsize=4.8, mono_title=True)
    for (name, lines), (y, h) in zip(col_am, am_y):
        s.box(3.4, y, 1.6, h, name, [(lines[0], "dim")] + lines[1:], style="audio", tsize=5.9,
              bsize=4.8, mono_title=True)
    s.mux(5.1, 7.22, 0.25, 2.0, "fmToCarrier")
    for y, h in fm_y:
        s.wire([(5.0, y + h / 2), (5.1, y + h / 2)], "audio", lw=1.0)
    s.ax.add_line(Line2D([5.35, 5.45, 5.45], [8.22, 8.22, 9.0], color="#1F4E79", lw=1.0, ls="--"))
    s.wire([(5.45, 9.0), (5.55, 9.0)], "audio", lw=1.0)
    s.wire([(5.45, 8.22), (5.55, 8.22)], "audio", lw=1.0)
    s.wire([(5.0, 9.5), (5.22, 9.5), (5.22, 9.45), (5.55, 9.45)], "audio", lw=1.0)
    s.mux(7.28, 7.22, 0.25, 2.2, "carrierToMultiply")
    for y, h in car_y:
        s.wire([(7.15, y + h / 2), (7.28, y + h / 2)], "audio", lw=1.0)
    s.mux(5.1, 4.55, 0.25, 1.98, "amToMultiply")
    for y, h in am_y:
        s.wire([(5.0, y + h / 2), (5.1, y + h / 2)], "audio", lw=1.0)

    s.box(5.6, 4.95, 1.05, 0.95, "AM multiply", [("voiceAmMultiply[i]", "code"),
                                               ("AudioEffectMultiply", "dim"), "out = in 0 × in 1"],
          style="audio", tsize=5.9, bsize=4.4)
    s.wire([(7.53, 8.32), (7.72, 8.32), (7.72, 6.98), (6.12, 6.98), (6.12, 5.9)], "audio",
           label="carrier → in 0", lpos=(6.9, 6.98), lsize=4.6)
    s.wire([(5.35, 5.54), (5.6, 5.54)], "audio", label="in 1", lpos=(5.47, 5.68), lsize=4.4)
    s.mux(6.85, 4.55, 0.25, 1.8, "filterInputs")
    s.wire([(6.65, 5.45), (6.85, 5.45)], "audio")
    s.box(7.3, 5.5, 1.7, 0.85, "voiceLadders[i]", [("AudioFilterLadder", "dim"),
                                                   "24 dB/oct Moog-style low-pass",
                                                   "≈6 % CPU per voice",
                                                   "in 1 ← FILTER ENV"], style="audio", tsize=5.9,
          bsize=4.8, mono_title=True)
    s.box(7.3, 4.55, 1.7, 0.85, "voiceFilters[i]", [("AudioFilterVoice (SVF, TPT form)", "dim"),
                                                    "LP · BP · HP · LP24, cutoff",
                                                    "recomputed every 16 samples",
                                                    "in 1 ← FILTER ENV"], style="audio", tsize=5.9,
          bsize=4.8, mono_title=True)
    s.ax.add_line(Line2D([7.1, 7.2, 7.2], [5.92, 5.92, 4.98], color="#1F4E79", lw=1.0, ls="--"))
    s.wire([(7.2, 5.92), (7.3, 5.92)], "audio", lw=1.0)
    s.wire([(7.2, 4.98), (7.3, 4.98)], "audio", lw=1.0)
    s.mux(9.22, 4.15, 0.25, 2.25, "envelopeInputs")
    s.wire([(9.0, 5.92), (9.22, 5.92)], "audio", lw=1.0)
    s.wire([(9.0, 4.98), (9.22, 4.98)], "audio", lw=1.0)
    s.wire([(6.12, 4.95), (6.12, 4.32), (9.22, 4.32)], "audio", lw=1.0,
           label="filter Off: the multiply output goes straight on", lpos=(7.65, 4.32), lsize=4.5)
    s.box(9.67, 4.6, 1.8, 1.15, "voiceEnvelopes[i]", [("AudioEffectEnvelope", "dim"),
                                                      "volume ADSR: attack, decay,",
                                                      "sustain, release", "note-on → attack",
                                                      "note-off → release"],
          style="audio", tsize=5.9, bsize=4.8, mono_title=True)
    s.wire([(9.47, 5.27), (9.67, 5.27)], "audio")
    s.wire([(11.47, 5.18), (11.68, 5.18), (11.68, 9.52), (12.0, 9.52)], "audio",
           label="voice i → bus in i", lpos=(11.68, 7.3), lrot=90, lsize=4.6)

    s.box(7.95, 9.22, 1.65, 0.55, "filterEnvelopeLevel", [("AudioSynthWaveformDc", "dim"),
                                                         "+1 or −1: the amount's sign"],
          style="audio", tsize=5.5, bsize=4.7, mono_title=True)
    s.box(7.95, 8.25, 1.65, 0.8, "filterEnvelopes[i]", [("AudioEffectEnvelope", "dim"),
                                                        "filter ADSR, scaled by", "velocity → moves the",
                                                        "cutoff ± octaves"],
          style="audio", tsize=5.5, bsize=4.7, mono_title=True)
    s.wire([(8.77, 9.22), (8.77, 9.05)], "audio")
    s.wire([(8.77, 8.25), (8.77, 8.0)], "audio", arrow="none")
    s.flag(8.2, 7.88, "FILTER ENV", point="right")
    s.text(8.0, 7.68, "→ in 1 of the ladder and SVF", size=4.5, color="#1F4E79")

    s.box(9.8, 7.1, 1.7, 2.72, "Note-on  (synth.cpp)", [
        ("runs in loop(), not here:", "em"),
        "1 pick a voice: a silent one,",
        "  else the oldest released,",
        "  else the oldest held",
        "2 set each oscillator's freq:",
        "  MIDI note × ratio, or Hz,",
        "  bent by the pitch wheel",
        "3 levels from velocity or",
        "  the mod wheel",
        "4 reset FM / AM phase",
        "5 noteOn() both envelopes",
        "6 mark the latency probe",
        "",
        ("The next update (≤ 1.45 ms)", "bold"),
        ("renders the new note.", "bold"),
    ], style="loop", tsize=5.9, bsize=4.8)

    s.box(3.4, 3.4, 2.55, 0.85, "Why unused oscillators are free", [
        "A column set to Sine has its sample and live",
        "stages at amplitude 0: they transmit no block,",
        "so they take almost no CPU. A disabled FM / AM",
        "column is disconnected the same way.",
    ], style="note", tsize=5.6, bsize=4.6)
    s.box(6.3, 3.4, 5.17, 0.62, "Budget", [
        "All 8 voices and the bus share one update. The fullest patch measured 263 µs, inside",
        "the 340 µs each update has to queue its block (Sheet 3). The SVF filter costs about a",
        "tenth of the ladder, which keeps 8 filtered voices inside that budget.",
    ], style="note", tsize=5.6, bsize=4.6)

    # ================= right: master bus =================
    s.region(11.75, 3.3, 5.05, 7.0, "MASTER BUS  —  masterBus (AudioMasterBus, master_bus.cpp)",
             "audio", alpha=0.25, lsize=6.6, sub=[
                 "runs right after the voices in the same update, so it adds no delay"])
    x, w = 12.0, 2.55
    stages = [
        (9.3, 0.42, "Σ  inputs 0–7", ["the 8 voices added in float: chords can't clip here"]),
        (8.76, 0.42, "Volume", ["ramped across the block, so changes don't click"]),
        (8.22, 0.42, "DC blocker  (optional)", ["one-pole high-pass, ≈5 Hz"]),
        (7.08, 1.02, "Bitcrusher  (optional)", [
            "drive: × 10^(drive·24/20), clip to ±1",
            "sample-and-hold at Rate Hz (phase counter)",
            "quantize: round(x · L) / L,  L = 2^(bits−1)",
            "mix: dry + mix · (crushed − dry)",
            ("silence stays exactly 0", "dim")]),
        (6.42, 0.54, "Chorus  (optional)", ["mono → stereo: LFO-swept short delays",
                                            "off: right = left"]),
        (5.8, 0.5, "Delay  (optional)", ["echoes: time, feedback, tone, mix;",
                                         "ping-pong alternates right and left"]),
        (5.3, 0.38, "Reverb send", ["(L + R) / 2 → out 3"]),
        (4.8, 0.38, "+ reverb return", ["wet L / R on inputs 8, 9"]),
        (4.0, 0.68, "Limiter  (optional)", ["no look-ahead (it would delay every note):",
                                            "gain drops at once on a peak over the",
                                            "ceiling, recovers over 100 ms"]),
        (3.42, 0.46, "Clamp ±1 → 16-bit", ["out 0 = L, out 1 = R, out 2 = mono"]),
    ]
    prev = None
    for y, h, title, lines in stages:
        s.box(x, y, w, h, title, lines, style="audio", tsize=5.9, bsize=4.8)
        if prev is not None:
            s.wire([(x + 0.6, prev), (x + 0.6, y + h)], "audio", lw=1.3)
        prev = y
    s.text(x + 0.66, 6.38, "L + R", size=4.4, va="center", color="#1F4E79")
    s.text(x + 0.66, 7.04, "mono", size=4.4, va="center", color="#1F4E79")
    s.box(14.75, 4.75, 1.95, 1.0, "masterReverb", [
        ("AudioMasterReverb", "dim"),
        "built after i2sOutput, so it runs",
        "after this update's block is queued;",
        "its wet sound joins the next update",
        "(+1.45 ms: an inaudible pre-delay)",
        "buffer: 51 KB in RAM2",
    ], style="audio", tsize=5.9, bsize=4.7)
    s.wire([(14.55, 5.49), (14.75, 5.49)], "audio")
    s.wire([(14.75, 4.99), (14.55, 4.99)], "audio")
    s.box(14.75, 7.6, 1.95, 2.15, "Notes", [
        "Effects run on float samples",
        "and only clamp at the end.",
        "",
        "When nothing has sounded for",
        "a while and the tails are done,",
        "the bus sends no blocks at all",
        "(saves CPU while idle).",
        "",
        "Meters for telemetry: bus peak,",
        "output peak, limiter reduction.",
        "",
        "Delay / reverb buffers are",
        "cleared from loop(), never in",
        "an update (too slow).",
    ], style="note", tsize=5.9, bsize=4.7)
    s.wire([(14.55, 3.6), (14.75, 3.6)], "audio", arrow="none")
    s.flag(14.75, 3.6, "BUS MONO", point="right")
    s.text(15.75, 3.6, "→ capture", size=4.6, va="center", color="#1F4E79")

    # ================= bottom: output, playback, capture =================
    s.region(0.2, 1.15, 16.6, 2.08, "OUTPUT, SD PLAYBACK, SD CAPTURE, TIMING", "audio", alpha=0.25,
             lsize=6.2)
    by, bh = 1.75, 1.18
    s.box(0.3, by, 1.35, bh, "latencyProbe", [("AudioLatencyProbe", "dim"), "built first, so it",
                                              "runs first: on a note-", "on it reads the output",
                                              "DMA position → the", "NoteLatency event"],
          style="audio", tsize=5.7, bsize=4.7)
    s.box(1.75, by, 1.35, bh, "deadlineMonitor", [("AudioDeadlineMonitor", "dim"),
                                                  "built right after", "i2sOutput: counts",
                                                  "updates that queued", "their block late"],
          style="audio", tsize=5.7, bsize=4.7)
    s.mux(4.0, 1.9, 0.25, 0.95, "captureInput")
    s.flag(3.97, 2.62, "MIC RAW", point="left")
    s.flag(3.97, 2.12, "BUS MONO", point="left")
    s.box(4.42, by, 1.3, bh, "sdCapture", [("AudioCaptureRing", "dim"), "copies each block", "into the ring;",
                                           "resample mode starts", "at the first sound"],
          style="audio", tsize=5.9, bsize=4.7)
    s.wire([(4.25, 2.37), (4.42, 2.37)], "audio")
    s.box(5.95, by, 1.45, bh, "AudioRingBuffer", ["64 k samples, 128 KB", "in RAM2", "one writer, one reader:",
                                                  "interrupt ↔ loop()", "need no locks"],
          style="store", tsize=5.9, bsize=4.7)
    s.wire([(5.72, 2.6), (5.95, 2.6)], "audio")
    s.box(7.65, 2.45, 1.95, 0.6, "recorder.cpp  (loop)", ["ring ↔ WAV file on the SD card,",
                                                          "a few KB per loop() pass"],
          style="loop", tsize=5.9, bsize=4.7)
    s.wire([(7.4, 2.75), (7.65, 2.75)], "file", arrow="both")
    s.wire([(7.4, 2.05), (9.78, 2.05), (9.78, 2.72), (9.9, 2.72)], "audio",
           label="playback", lpos=(8.6, 2.05), lsize=4.6)
    s.box(9.9, 2.45, 1.7, 0.55, "sdPlayback", [("AudioPlayRing: ring → mixer 1", "dim")],
          style="audio", tsize=5.9, bsize=4.7)
    s.box(9.9, 1.75, 1.7, 0.55, "testSine", [("AudioSynthWaveformSine → mixer 2", "dim")],
          style="audio", tsize=5.9, bsize=4.7)
    s.box(12.0, 2.5, 1.3, 0.6, "outputMixerLeft", [("AudioMixer4", "dim"), "0 bus · 1 SD · 2 sine"],
          style="audio", tsize=5.5, bsize=4.6)
    s.box(12.0, 1.75, 1.3, 0.6, "outputMixerRight", [("AudioMixer4", "dim"), "0 bus · 1 SD · 2 sine"],
          style="audio", tsize=5.5, bsize=4.6)
    s.wire([(12.3, 3.42), (12.3, 3.1)], "audio", label="L", lpos=(12.2, 3.3), lsize=4.6)
    s.wire([(13.45, 3.42), (13.45, 2.2), (13.3, 2.2)], "audio", label="R", lpos=(13.55, 3.3),
           lsize=4.6)
    s.wire([(11.6, 2.72), (11.72, 2.72), (12.0, 2.72)], "audio", lw=1.1)
    s.wire([(11.72, 2.72), (11.72, 2.22), (12.0, 2.22)], "audio", lw=1.1)
    s.dot(11.72, 2.72, "audio")
    s.wire([(11.6, 1.95), (11.82, 1.95), (12.0, 1.95)], "audio", lw=1.1)
    s.wire([(11.82, 1.95), (11.82, 2.6), (12.0, 2.6)], "audio", lw=1.1)
    s.dot(11.82, 1.95, "audio")
    s.box(13.65, by, 1.0, bh, "i2sOutput", [("AudioOutputI2S", "dim"), "in 0 L, in 1 R:",
                                            "queues the block", "for the DMA"],
          style="audio", tsize=5.9, bsize=4.7)
    s.wire([(13.3, 2.8), (13.65, 2.8)], "audio")
    s.wire([(13.3, 2.05), (13.65, 2.05)], "audio")
    s.box(14.85, by, 0.9, bh, "SAI1 transmit", ["eDMA plays a", "2-half buffer,", "32 frames each"],
          style="periph", tsize=5.5, bsize=4.7)
    s.wire([(14.65, 2.35), (14.85, 2.35)], "audio")
    s.box(15.9, by, 0.8, bh, "PCM5102A", ["DAC → line", "out L / R"], style="ext", tsize=5.5, bsize=4.7)
    s.wire([(15.75, 2.35), (15.9, 2.35)], "audio")

    # update order strip
    order = ["latencyProbe", "mic + A0 inputs", "micBoost, analogLevel", "carrierShape",
             "FM / AM oscillators", "carriers", "live stages", "AM multiply", "filter envelopes",
             "ladders, SVFs", "volume envelopes", "masterBus", "sdPlayback, testSine", "mixers",
             "i2sOutput", "deadlineMonitor", "masterReverb", "capture, queues, meters"]
    s.text(0.3, 1.47, "UPDATE ORDER", size=5.4, fontweight="bold", va="center")
    s.text(0.3, 1.33, "(= construction order)", size=4.5, va="center", color="#555555")
    cx = 1.6
    for i, name in enumerate(order):
        w = len(name) * 4.9 * 0.56 / 72 + 0.12
        s.ax.text(cx + w / 2, 1.4, name, fontsize=4.9, ha="center", va="center", family="DejaVu Sans",
                  bbox=dict(boxstyle="round,pad=0.25", fc="#FBE3D6", ec="#C55A11", lw=0.6), zorder=6)
        cx += w + 0.04
        if name == "i2sOutput":
            s.ax.add_line(Line2D([cx + 0.04, cx + 0.04], [1.22, 1.6], color="#C0392B", lw=1.4,
                                 ls=(0, (2, 1))))
            s.text(cx + 0.04, 1.66, "block queued: deadline", size=4.4, ha="center", va="bottom",
                   color="#C0392B")
            cx += 0.12
        elif i < len(order) - 1:
            s.text(cx + 0.03, 1.4, "›", size=6, ha="center", va="center", color="#C55A11")
            cx += 0.08

    s.legend(0.2, 0.12, 7.75, 0.98, wire_kinds=["audio", "call", "file", "irq"],
             block_styles=["audio", "loop", "periph", "ext", "store", "note"])
    s.ax.add_patch(__import__("matplotlib.patches", fromlist=["Rectangle"]).Rectangle(
        (8.05, 0.12), 4.15, 0.98, fc="white", ec="#303030", lw=0.9, zorder=1))
    s.text(8.13, 1.05, "READING THIS SHEET", size=6.4, fontweight="bold")
    s.text(8.13, 0.88, "Audio flows in blocks of 64 samples. Each update every object\n"
           "takes its input blocks, computes, and transmits output blocks.\n"
           "A pentagon flag is a net label: the same name elsewhere is the\n"
           "same signal. [i] means the object exists once per voice (×8).",
           size=5.0, linespacing=1.3)
    s.title_block(12.3, 0.12, 4.5, 0.98, 2, sheets, "Sheet 2 — Audio engine", revision)
    return s
