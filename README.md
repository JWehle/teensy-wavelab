# Teensy 4.1 MIDI synth, PCM5102A, INMP441, and INA226 test

An 8-voice MIDI synthesizer on a Teensy 4.1: a DIN MIDI keyboard plays
through a PCM5102A I2S DAC, an INMP441 I2S microphone records five-second
clips, and an INA226 monitors the DAC's supply current. A Python control panel
(`host/teensy_gui.py`) talks to the board over a binary USB protocol.

## Project layout

| Path | Contents |
| --- | --- |
| `src/main.cpp` | Setup, main loop, and command dispatch |
| `src/protocol.*` | Binary USB protocol: COBS framing and packet structs |
| `src/audio_system.*` | Every Teensy Audio Library object and connection |
| `src/synth.*` | 8-voice synth: voice allocation, carrier/FM/AM modulation, velocity, envelope |
| `src/recorder.*` | Microphone recording to the SD card, playback, listing, download |
| `src/midi_input.*` | DIN MIDI parser on Serial1 |
| `src/power.*` | INA226 driver |
| `src/diagnostics.*` | Test sounds and hardware self-tests |
| `host/teensy_protocol.py` | Python side of the protocol and the self-test PASS/FAIL rules |
| `host/teensy_gui.py` | PyQt5 control panel |
| `host/modulation.py` | The GUI's Carrier/FM/AM table and output preview |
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

This project uses PlatformIO's Teensy command-line uploader. If it waits for
the board, press the button on the Teensy to enter programming mode.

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

- MIDI arrives on **pin 0 (Serial1 RX)** at 31,250 baud.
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
  curve, so soft playing stays audible).
- Square, pulse, and ramps are bandlimited on the carrier, so high notes don't
  alias.
- By default the carrier is a velocity-sensitive square at the MIDI pitch,
  peaking at 0.75 V per voice, so four full-velocity notes reach the DAC's
  2.97 V full scale. The same mix goes to both DAC channels.
- See PROTOCOL.md for exactly how the FM and AM index values are applied.
- The onboard LED is lit while any key is held.
- Recordings go to the SD card in the Teensy 4.1's built-in slot, as 16-bit
  mono 44.1 kHz WAV files in `/recordings`, named by date and time
  (`rec_2026-12-08_14-30-05.wav`). Type a length in seconds, or leave it empty
  to record until Stop. A 3 s buffer between the audio interrupt and the card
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
| Synth | Carrier/FM/AM modulation table with a live output preview, attack and release; test sounds (tone, chord, left, right, sweep); voice activity lights; an on-screen piano (click, drag, or type `A W S E D F T G Y H U J K O L P ;`) that also highlights keys played on the MIDI keyboard; a live MIDI monitor |
| Recorder | Record to the SD card for a set length or until Stop; list of recordings on the card (play on the board, download and plot, save WAV to the PC, delete); mic peak/RMS meters; waveform and spectrum plots |
| Power | Live INA226 bus voltage, current, and power; 30 s history plots; CSV export |
| Diagnostics | DAC current test, digital loopback, MIDI timing probe, MIDI raw bytes, each with a PASS/FAIL verdict |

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
