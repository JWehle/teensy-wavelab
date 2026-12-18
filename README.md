# Teensy Synth Lab

An 8-voice synthesizer and sampler on a Teensy 4.1, played from a DIN MIDI
keyboard. Each voice has a Carrier / FM / AM modulation table modeled on the
Digilent WaveForms generator, with 13 waveform types: the classic shapes,
recordings from the SD card, and the live microphone or analog input. Pitch
bend, the mod wheel, and the sustain pedal work as on any synth. Settings
save to the SD card as named presets, and come back by themselves after a
reset. An
INMP441 microphone records to the SD card, a PCM5102A I2S DAC plays the
output, and an INA226 monitors the DAC's supply current. The Teensy Synth Lab
control panel (`host/teensy_gui.py`) talks to the board over a binary USB
protocol.

## Project layout

| Path | Contents |
| --- | --- |
| `src/main.cpp` | Setup, main loop, and command dispatch |
| `src/protocol.*` | Binary USB protocol: COBS framing and packet structs |
| `src/audio_system.*` | Every Teensy Audio Library object and connection |
| `src/synth.*` | 8-voice synth: voice allocation, carrier/FM/AM modulation, velocity, pitch bend, mod wheel, sustain, filter, envelopes |
| `src/master_bus.*` | Master bus: float mix of the voices, volume, DC blocker, bitcrusher, chorus, delay, reverb, limiter |
| `src/recorder.*` | Microphone recording to the SD card, playback, listing, download |
| `src/sequencer.*` | Arpeggiator and 16-step sequencer; every keyboard note passes through it |
| `src/midi_input.*` | DIN MIDI parser on Serial1: notes, pitch bend, controllers, channel filter |
| `src/power.*` | INA226 driver |
| `src/presets.*` | Named presets and the automatic settings save on the SD card |
| `src/diagnostics.*` | Test sounds and hardware self-tests |
| `src/usb_throughput.*` | USB speed test: streams junk to the PC as fast as USB takes it |
| `host/teensy_protocol.py` | Python side of the protocol and the self-test PASS/FAIL rules |
| `host/teensy_gui.py` | PyQt5 control panel |
| `host/modulation.py` | The GUI's Carrier/FM/AM table and output preview |
| `host/envelope_filter.py` | The GUI's envelope and filter controls and their preview curves |
| `host/effects.py` | The GUI's Effects tab |
| `host/sequencer_panel.py` | The GUI's Sequencer tab |
| `host/hardware_test.py` | Hardware regression test: run it after any change |
| `upload_retry.py` | PlatformIO hook that retries a failed first upload |
| `PROTOCOL.md` | Packet reference |

## Requirements

- A Teensy 4.1 board and a USB data cable
- [PlatformIO Core](https://platformio.org/install/cli) or the PlatformIO IDE
  extension for VS Code

## Build and upload

From this folder, build with:

```sh
pio run
```

Connect the Teensy by USB, then upload with:

```sh
pio run -t upload
```

This project uses PlatformIO's Teensy command-line uploader. The first write
after the board reboots into its bootloader sometimes fails with `error
writing to Teensy`; `upload_retry.py` retries it automatically, so that
message followed by `SUCCESS` is normal. If the upload waits for the board,
close the control panel (it holds the USB port) or press the button on the
Teensy.

The audio library runs with 64-sample blocks (`-DAUDIO_BLOCK_SAMPLES=64` in
`platformio.ini`), half the default, so sound leaves the DAC about 1.5 ms
sooner after a key press.

## Latency

Low key-to-sound delay is the point of this project. The firmware measures
its own part on every note: from handling the note-on to the note's first
sample entering the DAC, typically 1.7 ms and at most 2.4 ms (waiting up to
one 1.45 ms audio block, plus a 0.97 ms output buffer). The Latency tab adds
the rest for a live key-to-ears estimate:

| Stage | Delay |
| --- | --- |
| MIDI cable: a Note On is 3 bytes at 31,250 baud | 0.96 ms |
| Firmware picks up the message (main loop averages about 1 µs a pass) | ~0 ms |
| Waiting for the next audio block | 0–1.45 ms (measured) |
| I2S output buffer | 0.97 ms (measured) |
| PCM5102A digital filter (normal-latency setting) | ~0.5 ms |
| Sound travelling from the speaker | 2.9 ms per metre |

Not counted: the keyboard's own key scanning (often 1–3 ms) and the attack
time. `host/hardware_test.py` fails if the firmware part ever exceeds 3 ms,
so a new feature can't quietly add delay.

Each audio update has 0.34 ms to hand its block to the DAC. The update
runs when the microphone input's DMA wraps, and where that falls against the
DAC's buffer used to depend on startup timing: an unrelated code change once
moved it by one sample frame and cut the time to 0.25 ms. At power-up the
firmware now moves the input DMA so that updates always start 17 frames into
the DAC's 32-frame half-buffer. Updates that start later would save a few
tens of microseconds, but they would risk missing the deadline. One
that runs late makes the output play 0.7 ms later until the sound stops, so
the Latency tab shows the longest recent update time and counts late ones.
Everything except the ladder filter fits, even all 8 voices with FM, AM, the
24 dB filter, and every effect. The firmware also keeps its main loop
short: the recording list is sent one file per pass, and the autosave (a
6 ms card write) waits until nothing has been played for 2 s.

## Testing

With the board connected and the control panel closed, run:

```sh
python host/hardware_test.py
```

It checks the protocol, input validation, voice allocation, pitch bend, mod
wheel, sustain, and channel filter (by injecting MIDI), audio CPU and main
loop timing, the arpeggiator and sequencer (order, latch, pedal hold, first-note
latency, and step timing measured from recordings of the synth), the live inputs, SD recording, playback, listing, download, and
deletion, the Recording type, presets, and the DAC. It records a few short
clips and deletes them afterwards, and saves your synth settings first and
restores them at the end. Use `--skip-sd` to leave the card alone. Don't play
the MIDI keyboard while it runs.

## Wiring

Run every ground wire **directly to a Teensy `G` pin** (there are three), or
to a breadboard rail that you have checked with a meter for continuity to
Teensy GND. A floating "ground" made the microphone switch channels at 60 Hz
and left the DAC's configuration pins undefined.

### PCM5102A DAC (purple GY-PCM5102 board)

This board's configuration solder jumpers (H1L to H4L on the back, and the
`SCK` jumper on the front) are **not bridged**, so every configuration pin
must be wired. A floating configuration pin mutes or corrupts the output.

| DAC pin | Connect to | Why |
| --- | --- | --- |
| VIN | INA226 `IN-` (powered from Teensy `5V`) | Gives the onboard 3.3 V regulators headroom |
| GND | Teensy `G` | |
| SCK | Teensy `G` | No master clock; the DAC's PLL runs from BCK |
| BCK | Teensy pin 21 | I2S bit clock |
| DIN | Teensy pin 7 | I2S data out |
| LCK | Teensy pin 20 | I2S word clock |
| FLT | Teensy `G` | Normal-latency filter |
| DEMP | Teensy `G` | De-emphasis off |
| XSMT | Teensy `3V` | **Unmute**; if this pin is low or floating, the output stays at 0 V |
| FMT | Teensy `G` | I2S format; if high or floating, the output flips to the rail at zero crossings |
| A3V3 | Nothing | Regulator output, not an input |
| Outputs | 3.5 mm jack, or `LROUT`/`ROUT` + `AGND` | Line level only; connect an amplifier, not a bare speaker |

### INMP441 microphone

| Mic pin | Connect to |
| --- | --- |
| VDD | Teensy `3V` (never 5 V) |
| GND | Teensy `G` |
| SCK | Teensy pin 21 (shared with DAC BCK) |
| WS | Teensy pin 20 (shared with DAC LCK) |
| SD | Teensy pin 8 (optional 100 kΩ resistor from SD to GND) |
| L/R | Teensy `G`, with its own wire; this selects the left channel |

### INA226 current sensor (blue board, 0.1 Ω "R100" shunt, address 0x44)

| INA226 pin | Connect to |
| --- | --- |
| VCC | Teensy `3V` |
| GND | Teensy `G` |
| SDA | Teensy pin 18 |
| SCL | Teensy pin 19 |
| IN+ | Teensy `5V` (the supply being measured) |
| IN- | DAC `VIN` (the load) |
| VBS | INA226 `IN-` (bus voltage measured at the load) |
| ALE | Nothing |

### MIDI input

PC817 optocoupler, tested working:

| Connection | Part |
| --- | --- |
| DIN pin 4 to PC817 pin 1 (anode) | 220 Ω |
| DIN pin 5 to PC817 pin 2 (cathode) | wire |
| Across PC817 pins 1 and 2 | 1N4148, cathode toward pin 1 |
| PC817 pin 4 (collector) to Teensy pin 0 | wire |
| Teensy pin 0 to Teensy `3V` | 270 Ω pull-up |
| PC817 pin 3 (emitter) to Teensy `G` | wire |

Leave DIN pin 2 (shield) unconnected. Pull up to 3.3 V, never 5 V. A weak
pull-up (1 kΩ or more) makes the PC817's output too slow for 31,250 baud; use
the MIDI timing probe (Diagnostics tab) to check.

## Synth behavior

- MIDI arrives on **pin 0 (Serial1 RX)** at 31,250 baud, on all channels or
  the one chosen on the Synth tab.
- **Pitch bend** bends every note by up to ±2 semitones (set 0–24 on the
  Synth tab). It applies to every column whose frequency follows the MIDI
  note.
- **Mod wheel** (CC1): set any Amplitude/Index to *Mod wheel · … max* and the
  wheel scales it from nothing up to that value. *Mod wheel · 3 % max* on a
  6 Hz sine FM is classic wheel vibrato; on AM it is tremolo.
- **Sustain pedal** (CC64): released keys keep sounding while the pedal is
  down. CC123 (all notes off), CC120 (all sound off), and CC121 (reset
  controllers) work too.
- 8-voice polyphony: chords play every held note. With more than 8 notes, the
  oldest released (fading) note is reused first, then the oldest held note.
- Each voice is a carrier oscillator with optional frequency modulation (FM)
  and amplitude modulation (AM), set from a table modeled on the Digilent
  WaveForms generator. Each column (Carrier, FM, AM) has a type (DC, sine,
  square, triangle, ramp up, ramp down, noise, pulse, trapezium, sine power),
  frequency, amplitude or index, offset, symmetry, and phase.
- **Recording** is also a type: any recording of 1 s or less on the SD card
  can be the carrier, FM, or AM waveform. The whole recording is one period,
  scaled so its peak matches Amplitude. Choose the frequency preset
  *Recording speed* to hear it as recorded, or *MIDI × … (recording speed at
  C4)* to play it like a sampler, at its own pitch on C4 and transposed on
  other keys. It loops while the key is held.
- **Microphone** and **Analog in (A0)** are live types: the column passes
  that input straight through instead of an oscillator. As the carrier, each
  key you hold plays the live signal at its velocity (frequency doesn't
  apply, and a live carrier can't be frequency modulated). As FM, the live
  signal bends the carrier's pitch; as AM, it shapes the carrier's loudness.
  Amplitude/Index is the output at the input's full scale: ±3.3 V on A0, or
  1/8 of the mic's maximum (the mic is boosted 8×). With the microphone as
  the carrier, keep the speaker quiet or use headphones: every held key adds
  another copy of the mic signal, which feeds back easily.
- Any frequency can follow the MIDI note (times a ratio, such as ×2 for an
  octave up), and any amplitude or index can follow key velocity (squared
  curve, so soft playing stays audible) or the mod wheel.
- Square, pulse, and ramps are bandlimited on the carrier, so high notes don't
  alias.
- By default the carrier is a velocity-sensitive square at the MIDI pitch,
  peaking at 0.75 V per voice, so four full-velocity notes reach the DAC's
  2.97 V full scale. The same mix goes to both DAC channels.
- See PROTOCOL.md for exactly how the FM and AM index values are applied.
- **Volume envelope**: full ADSR (attack, decay, sustain level, release; times
  up to 5 s). The default (5 ms attack, 100 ms decay, sustain 100 %, 30 ms
  release) sounds like an organ; a short decay with a low sustain plucks.
  Attack never delays the note: the sound starts at once and grows.
- **Filter**: each voice has its own filter after the AM stage, with its own
  ADSR envelope. Types: low-pass 24 dB (the classic synth sound), low-pass
  12 dB, band-pass, high-pass, and a Moog-style ladder. Cutoff is set for C4;
  *key track* moves it with the played note, *env amount* sweeps it by up to
  ±7 octaves at the filter envelope's peak, and *velocity* lets harder notes
  open it further. The ladder sounds the richest but takes about 40 % of the
  audio CPU at full polyphony and makes its audio updates miss their
  deadline, adding 0.7 ms of key-to-sound delay; the other types cost about
  2 %. *Off* (the default) bypasses the filter entirely.
- **Effects tab**: synth volume; a limiter (on by default, ceiling 0 dBFS)
  that keeps chords from clipping without look-ahead, so it adds no delay; a
  DC blocker; a bitcrusher; chorus, delay (up to 1 s, or 500 ms ping-pong),
  and a stereo reverb; meters before and after the limiter. None of the
  effects delays the note itself: delay and reverb only add sound after it.
  *Stop all sound* also cuts their tails.
- **Bitcrusher** (Effects tab): digital distortion and an 8-bit sound.
  *Bits* (16 down to 1) rounds each sample to fewer levels: around 8 is
  gritty, 4 and below harsh and buzzy. *Rate* (44.1 kHz down to 1 kHz) holds
  each sample longer, for the metallic overtones of old consoles and
  samplers. *Drive* boosts the sound into hard clipping first; *Mix* blends
  in the clean sound. It comes before chorus, delay, and reverb, so their
  echoes are crushed too, and it costs about 3 µs of each audio update.
- **Arpeggiator** (Sequencer tab): held keys play one at a time, up, down,
  up-down, random, or in the order played, over 1–4 octaves, at a note
  length from 1/4 to 1/32 (with triplets). The first note sounds the moment
  you press a key, as fast as without the arpeggiator; only the following
  notes wait for the tempo. *Latch* keeps it going after you let go, until
  the next chord; the sustain pedal holds it too.
- **Step sequencer** (Sequencer tab): up to 16 steps, each on or off with
  its own note and velocity, at a tempo of 30–300 BPM with swing. *Keys
  transpose* lets the keyboard shift the running pattern (C4 = as written).
  Both run on the board's clock, so USB and the PC add no jitter: measured
  steps land within one audio block (1.45 ms) of the beat, with no drift.
  *Stop all sound* and All notes off also stop them.
- **Recording a pattern** (Sequencer tab, *Record*): with the sequencer
  stopped, each key you press fills the next step, from step 1, and the
  pattern becomes the steps you record; *Rest* leaves a step silent and
  *Back* takes the last one off. Press *Play* while recording, or start
  recording while it plays, to record live: keys go into the nearest step as
  the pattern loops, and a key played just before a step isn't played twice.
  Keys sound as usual while you record, with no added delay, and work from
  the DIN keyboard as well as the GUI.
- **Resampling**: on the Recorder tab, choose *Synth output* and record what
  you play, after the effects and limiter. Recording starts at the first
  sound, with no silence before it, so a 1 s recording of one note loads
  straight into a column as a Recording waveform: a sampler made from your
  own patch. Files are named `syn_…`.
- **Presets**: type a name in the Synth tab's Preset box and press Save; pick
  one from the list to load it. They are files in `/presets` on the SD card
  (`.tsp`), and include the modulation table, envelope, filter, effects and crusher, bend range,
  MIDI channel, tempo, arpeggiator, sequencer pattern, and the names of the recordings the columns use. Loading a
  preset reloads those recordings; if one has been deleted, its column plays a
  sine instead. Older presets still load; settings they predate (decay and
  sustain, the filter, the effects, the crusher) take their defaults.
- The current settings save themselves to the card (`/presets/.last.tsp`) 2 s
  after you stop changing them, and load again at power-up, so a reset or
  unplugging doesn't lose your sound. The save holds up MIDI handling for
  about 6 ms, once; no MIDI bytes are lost.
- The onboard LED is lit while any key (or the sustain pedal) holds a note.
- Voices that have finished their release stop computing, so an idle synth
  uses under 3% of the audio CPU and eight voices with FM and AM about 10%.
- Recordings go to the SD card in the Teensy 4.1's built-in slot, as 16-bit
  mono 44.1 kHz WAV files in `/recordings`, named by date and time
  (`rec_2026-12-08_14-30-05.wav`). Type a length in seconds, or leave it empty
  to record until Stop. A 1.5 s buffer between the audio interrupt and the card
  absorbs slow card writes, so nothing is lost.
- Any 16-bit 44.1 kHz mono or stereo WAV copied into `/recordings` can be
  played too. The board's own recordings play normalized so the peak reaches
  about 70% of full scale (at most 32x gain), because the INMP441 records
  quietly; other files play at their own level.

## Control panel (Python GUI)

Requires Python 3 with PyQt5, matplotlib, numpy, and pyserial (all included
in Anaconda):

```sh
pip install -r host/requirements.txt   # only if any are missing
python host/teensy_gui.py
```

Close any serial monitor first; only one program can hold the port. The panel
connects automatically when it finds one Teensy.

| Tab | What it does |
| --- | --- |
| Synth | Presets (save, load, delete on the SD card); Carrier/FM/AM modulation table with a live output preview; volume envelope, filter, and filter envelope controls with a plot of both envelopes and the filter's response for the last key played; test sounds (tone, chord, left, right, sweep); voice activity lights; an on-screen piano (click, drag, or type `A W S E D F T G Y H U J K O L P ;`) that also highlights keys played on the MIDI keyboard; on-screen pitch bend and mod wheels and a sustain pedal button (or hold the space bar), which also follow the MIDI keyboard's; bend range and MIDI channel; a live MIDI monitor |
| Effects | Synth volume, limiter and ceiling, DC blocker, bitcrusher, chorus, delay, and reverb, with meters before and after the limiter and a *Stop all sound* button |
| Sequencer | Tempo (with tap tempo) and swing; the arpeggiator; the 16-step sequencer with play/stop, record (with rest and back), length, rate, gate, and key transpose, and a grid of steps (on/off, note, velocity) that lights the step playing |
| Recorder | Record the microphone or the synth's own output (resampling) to the SD card for a set length or until Stop; list of recordings on the card (play on the board, download and plot, save WAV to the PC, delete); mic peak/RMS meters; waveform and spectrum plots |
| Latency | Live key-to-ears delay estimate, plus the audio update deadline (worst recent update time, late updates), with a stage-by-stage breakdown (the firmware part measured on every note), a per-note history plot, and a speaker-distance setting; the total also shows in the status bar on every tab |
| Power | Live INA226 bus voltage, current, and power; 30 s history plots; CSV export |
| Diagnostics | DAC current test, digital loopback, MIDI timing probe, MIDI raw bytes, each with a PASS/FAIL verdict |
| USB speed | Measures how fast the board can push data to the PC: raw byte streams and the app's own packets, at several write sizes, with every byte checked. Shows MB/s, Mbit/s, and the share of USB 2.0's 480 Mbit/s |

The serial monitor no longer shows readable text: the board speaks only the
binary protocol in [PROTOCOL.md](PROTOCOL.md). Scripts can use
`host/teensy_protocol.py` directly:

```python
from teensy_protocol import TeensyLink, Cmd, Evt, TestSound
link = TeensyLink.open()
link.send(Cmd.TEST_SOUND, kind=TestSound.CHORD)
link.close()
```

If the GUI uploader reports `Teensy Loader could not find the file firmware`,
set `upload_protocol = teensy-cli` in the `[env:teensy41]` section of
`platformio.ini`. This avoids the GUI uploader's firmware-file lookup issue.

## Analog input (A0)

The **Analog in (A0)** waveform type plays whatever signal arrives at A0
(pin 14), sampled continuously at 44.1 kHz (4× oversampled, filtered, DC
removed). Teensy analog pins accept only 0 to 3.3 V, so the signal goes
through this network of three 10 kΩ resistors (the old left-channel loopback
network, with its input moved off the DAC):

```
signal in ──10k──┬── Teensy A0 (pin 14)
                 ├──10k── Teensy 3V
                 └──10k── Teensy G
signal ground ────────── Teensy G
```

The pin sees `(V_in + 3.3) / 3`, so inputs from −3.3 V to +3.3 V fit; that
range is full scale in the synth. The input impedance is about 15 kΩ: fine
for a function generator, line output, or another synth. Remove the A1
network: nothing uses it any more. Never connect a signal straight to an
analog pin. The Recorder tab's **A0 peak** meter shows the input level.
