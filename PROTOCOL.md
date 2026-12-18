# Teensy Synth Lab USB protocol (version 14)

The board and the host exchange binary packets over the Teensy's USB serial
port. The baud rate is ignored. The definitions live in `src/protocol.h`
(firmware) and `host/teensy_protocol.py` (host); keep both in step and bump
`VERSION` when a packet changes.

## Framing

```
packet  = type:u8  body
frame   = COBS(packet)  0x00
```

- [COBS](https://en.wikipedia.org/wiki/Consistent_Overhead_Byte_Stuffing)
  removes every 0x00 from the packet, so 0x00 marks the end of a frame. A
  receiver that starts mid-stream resynchronizes at the next 0x00.
- Bodies are packed little-endian structs with no padding.
- Commands (host to board) use types 0x01–0x7F. Events (board to host) use
  0x80–0xFF.
- Incoming commands are limited to 64 encoded bytes.
- The board transmits only while DTR is set (pyserial sets it on open), so it
  never stalls when no host is listening.

Types: `u8/u16/u32` unsigned, `i16` signed, `f32` IEEE float.

## Commands

The board answers **every** command with an `Ack` once the command has
finished. A blocking self-test therefore sends its `TestStarted`, then its
result, then the `Ack`.

| Type | Name | Body | Effect |
| --- | --- | --- | --- |
| 0x01 | Ping | — | Sends `Pong` |
| 0x02 | GetSettings | — | Sends `Settings` |
| 0x03 | SetTelemetry | `period_ms:u16` | Stream `Telemetry` every period; 0 stops. Also resets the max CPU/memory figures |
| 0x10 | SetModulation | `section:u8` + `ModSection` | Sets one column of the modulation table (0 carrier, 1 FM, 2 AM). `BadRequest` if any value is out of range. Sends `Settings` |
| 0x11 | LoadSectionRecording | `section:u8 name:char[40]` | Loads a WAV from `/recordings` (44.1 kHz, at most 1 s; stereo is averaged) into a column for its Recording type, scaling its peak to full scale. `BadRequest` if longer or another format, `NotFound`, `NoCard`. On failure the column has no recording, and a column set to Recording falls back to Sine. Sends `Settings` |
| 0x12 | SetFilter | `Filter` (below) | Sets the per-voice filter and its envelope. `BadRequest` if any value is out of range. Sends `Settings` |
| 0x13 | SetEnvelope | `attack_ms:f32 decay_ms:f32 sustain:f32 release_ms:f32` | The volume envelope: times 0–5000 ms, sustain level 0–1. Sends `Settings` |
| 0x14 | NoteOn | `note:u8 velocity:u8` | Velocity 1–127. Played as a key: through the arpeggiator or sequencer transpose when they are on |
| 0x15 | NoteOff | `note:u8` | |
| 0x16 | AllNotesOff | — | Releases every held voice, including notes held by the sustain pedal, and stops the sequencer and arpeggiator |
| 0x17 | TestSound | `kind:u8` | 0 tone A4 (3 s), 1 C major 7 chord (3 s), 2 left-only sine (2 s), 3 right-only sine (2 s), 4 sweep 20 Hz–20 kHz (8 s). Sends `TestStarted` |
| 0x18 | SetMidiOptions | `bend_range:u8 midi_channel:u8` | Pitch bend span each way in semitones (0–24, default 2) and the DIN channel that plays the synth (0 = all, 1–16). Sends `Settings` |
| 0x19 | MidiInject | `status:u8 data1:u8 data2:u8` | Handles a channel message (status 0x80–0xEF, 7-bit data) exactly as if it came from the DIN input, including the `MidiMessage` echo. The GUI's on-screen wheels and pedal use it |
| 0x1A | SetMaster | `Master` (below) | Master volume, limiter, DC blocker, chorus, delay, and reverb. `BadRequest` if any value is out of range. Sends `Settings` |
| 0x1B | SetTempo | `Tempo` (below) | Tempo and swing for the arpeggiator and sequencer. Sends `Settings` |
| 0x1C | SetArp | `Arp` (below) | The arpeggiator. Sends `Settings` |
| 0x1D | SetSequencer | `Sequencer` (below) | The step sequencer's pattern. Sends `Settings` |
| 0x1E | SequencerRun | `run:u8` | 1 starts the sequencer at step 1 at once; 0 stops it. Telemetry's `sequencer_step` shows it |
| 0x1F | SetCrusher | `Crusher` (below) | The bitcrusher. `BadRequest` if any value is out of range. Sends `Settings` |
| 0x20 | RecordStart | `duration_ms:u32 local_time:u32 source:u8` | Records to a new WAV on the SD card. `source` 0: the microphone (`rec_…`). 1: the synth's output after the master bus, mono (`syn_…`): recording starts at its first nonzero sample, so there is no leading silence, and the microphone timeout doesn't apply. `duration_ms` 0 records until `StopAudio` (max 12 h). `local_time` (host local time, seconds since 1970) sets the board clock, which names the file. Sends `RecordingStarted`, later `RecordingDone`. `NoCard` without a card |
| 0x21 | PlayFile | `name:char[40]` | Plays a 16-bit 44.1 kHz mono or stereo WAV from `/recordings`, normalized if it has a peak chunk. Sends `PlaybackStarted`, later `PlaybackDone`. `NotFound`, or `BadRequest` for other formats |
| 0x22 | DownloadFile | `name:char[40]` | Streams a WAV (any rate, downmixed to mono): `RecordingHeader`, the `RecordingChunk`s, then `RecordingEnd`. `Busy` while recording |
| 0x23 | StopAudio | — | Stops recording (keeping the file), playback, test sounds, the sequencer and arpeggiator, and all notes |
| 0x24 | ListRecordings | — | Sends a `RecordingEntry` per `.wav` in `/recordings`, then `RecordingListEnd`. The `Ack` comes first: the board sends one entry per main-loop pass, so a long list never holds up MIDI |
| 0x25 | DeleteRecording | `name:char[40]` | Deletes a file from `/recordings`. `Busy` if it is recording, playing, or downloading |
| 0x26 | SequencerRecord | `action:u8` | Records keys into the sequencer's pattern. 0 stop, 1 start, 2 rest, 3 back. While recording, keys sound directly (not through the arpeggiator or key transpose) and are written. Sequencer stopped (step recording): each key fills the next step from step 1, and the pattern's length becomes the steps recorded; rest leaves a step silent, back takes the last one off; the 16th step ends it. Sequencer running (live recording): each key goes into the nearest step, and if that is the next step it stays quiet once (the key is already sounding); rest silences the nearest step; stopping the sequencer ends it. `StopAudio` also ends it. `BadRequest` for rest or back while not recording, or back while live. Sends `Settings`, and again (at most every 50 ms) as keys are recorded |
| 0x30 | DacTest | — | ~2.7 s. Sends `DacTestResult` |
| 0x31 | LoopbackTest | — | ~0.6 s; needs a jumper from pin 7 to pin 8 with the mic removed. Sends `LoopbackResult` |
| 0x33 | MidiProbe | — | 8 s. Sends `MidiProbeResult` |
| 0x34 | MidiRaw | — | 8 s. Sends `MidiRawData` packets, then `MidiRawEnd` |
| 0x35 | UsbThroughput | `total_bytes:u32 chunk_bytes:u16 mode:u8` | USB speed test: the board sends `total_bytes` (1 to 256 MiB) of junk as fast as USB takes it, `chunk_bytes` per write. After the Ack: `ThroughputStart`, the data, then `ThroughputEnd`. Mode 0 (raw, writes up to 16384 bytes): the data is exactly `total_bytes` bare bytes 1, 2 … 255, 1, 2 … (never 0x00), and no other event comes until `ThroughputEnd`. Mode 1 (framed, writes up to 2048 bytes): `ThroughputData` packets, each holding 1, 2 … 255, 1, 2 …; other events can come in between. The board writes in 2 ms slices, so MIDI keeps working (up to 2 ms late); audio is unaffected. `Busy` while a test runs |
| 0x40 | SavePreset | `name:char[40]` | Saves the current settings as `/presets/<name>.tsp`, replacing any preset of that name. Names: 1–31 letters, digits, spaces, `-`, `_`, `(`, `)`, not starting with a space; otherwise `BadRequest`. `NoCard` without a card |
| 0x41 | LoadPreset | `name:char[40]` | Applies a preset (see Presets below). `NotFound`; `BadRequest` if the file is damaged or from another file version; `Failed` if some values were out of range (those keep their current value). Sends `Settings` |
| 0x42 | ListPresets | — | Sends a `PresetEntry` per preset, then `PresetListEnd` |
| 0x43 | DeletePreset | `name:char[40]` | Deletes a preset. `NotFound` if there is none |

## Events

| Type | Name | Body |
| --- | --- | --- |
| 0x81 | Pong | `protocol_version:u32 uptime_ms:u32 power_sensor_found:u8 sample_rate:u32 sd_card_present:u8 voice_count:u8` |
| 0x82 | Settings | `attack_ms:f32 release_ms:f32`, 3 × `ModSection` (carrier, FM, AM), 3 × `recording_name:char[40]` (loaded per column; empty = none), 3 × `recording_samples:u32`, `bend_range:u8 midi_channel:u8 decay_ms:f32 sustain:f32`, `Filter`, `Master`, `Tempo`, `Arp`, `Sequencer`, `Crusher`: 402 bytes. Fields are only ever added at the end (see Presets) |
| 0x83 | Ack | `command:u8 status:u8`. Status: 0 ok, 1 busy, 2 (retired), 3 bad request, 4 failed, 5 unknown command, 6 no SD card, 7 file not found |
| 0x84 | Telemetry | `uptime_ms:u32 power_valid:u8 bus_volts:f32 current_ma:f32 audio_cpu:f32 audio_cpu_max:f32 audio_memory:u16 audio_memory_max:u16 audio_mode:u8 recorded_samples:u32 playback_position:u32 target_samples:u32 mic_peak:f32 mic_rms:f32 voices_sounding:u8 voices_held:u8 analog_peak:f32 pitch_bend:i16 mod_wheel:u8 sustain:u8 loop_max_us:u32 loop_avg_us:u16` (62 bytes). `audio_mode`: 0 idle, 1 recording, 2 playing, 3 test sound. `target_samples` is the recording length limit (0 = until stopped) or the playing file's length. `mic_peak` and `analog_peak` (A0 input) are the highest peaks since the previous packet; the voice fields are bitmasks (`voices_held` includes notes the sustain pedal holds). `pitch_bend` is −8192..8191, `mod_wheel` 0–127, `sustain` 1 while the pedal is down. `loop_max_us` is the longest pass of the firmware's main loop since the previous packet: how long a MIDI message can wait before it is handled; `loop_avg_us` is the average pass. Then `bus_peak:f32 output_peak:f32 limiter_db:f32 late_updates:u16 update_max_us:u16` (78 bytes in all): the synth's peak before and after the limiter (1 = full scale; `bus_peak` can exceed 1), the limiter's largest gain reduction, the audio updates that missed the DAC's deadline, and the longest time from an update's start to queuing its block (see Audio deadline below). Then `sequencer_step:u8 arp_note:u8 update_start_frame:u8 sequencer_record:u8 record_cursor:u8` (83 bytes in all): the step playing (0–15, 0xFF when stopped), the arpeggiator's sounding note (0xFF when none), the frame of the DAC's 32-frame half-buffer at which audio updates start (17; see Audio deadline), the sequencer's recording (0 off, 1 step, 2 live), and in step recording the step the next key fills (0–16) |
| 0x85 | MidiMessage | `status:u8 data1:u8 data2:u8`: every channel message from the DIN input or `MidiInject`, on any channel (`data2` is 0 for 1-byte messages) |
| 0x86 | RecordingDone | `result:u8 samples:u32 peak:u16 rms:f32 minimum:i16 maximum:i16 dropped_blocks:u32 name:char[40]`. Result: 0 length reached, 1 stopped, 2 no mic data (file deleted), 3 card error (file kept up to the error). `dropped_blocks` counts audio blocks (64 samples) lost because the card fell 1.5 s behind |
| 0x87 | PlaybackStarted | `gain:f32 samples:u32 name:char[40]` |
| 0x88 | PlaybackDone | — |
| 0x89 | RecordingHeader | `samples:u32 sample_rate:u32` |
| 0x8A | RecordingChunk | `offset:u32` followed by up to 1024 `i16` samples |
| 0x8B | RecordingEnd | — |
| 0x8C | RecordingStarted | `name:char[40] target_samples:u32` (0 = until stopped) |
| 0x8D | RecordingEntry | `name:char[40] samples:u32 sample_rate:u32 channels:u8 peak:u16 created:u32 bytes:u32`. `sample_rate` 0: not a readable 16-bit PCM WAV. `peak` 0: unknown. `created`: local time, seconds since 1970, 2 s resolution; 0 if unknown |
| 0x8E | RecordingListEnd | `count:u32 card_present:u8 total_bytes:u64 free_bytes:u64` (`free_bytes` is counted when the card is mounted and then kept up to date as files are written and deleted, to within a cluster per file) |
| 0x8F | TestStarted | `command:u8 duration_ms:u16` |
| 0x90 | DacTestResult | 3 × `{mean, minimum, maximum}:f32` in mA, for silence, sine, and silence again |
| 0x91 | LoopbackResult | `[phase][channel]{rms, hz}:f32`. Phases: silence, sine on left, sine on right. Channels: left, right |
| 0x93 | MidiProbeResult | `edges:u32 glitches:u32 low_pulse_bits:u32[10] shortest_low_us:f32 shortest_high_us:f32 low_error_us:f32 high_error_us:f32`. `low_pulse_bits[i]` counts low pulses of i+1 bits (index 9 = longer) |
| 0x94 | MidiRawData | Raw MIDI bytes (active sensing and clock removed) |
| 0x95 | MidiRawEnd | `count:u32` |
| 0x96 | ThroughputStart | `total_bytes:u32 chunk_bytes:u16 mode:u8`, echoing `UsbThroughput` |
| 0x97 | ThroughputData | Junk payload of `chunk_bytes`: 1, 2 … 255, 1, 2 … |
| 0x98 | ThroughputEnd | `bytes_sent:u32 elapsed_us:u32 write_calls:u32 max_write_us:u32 short_writes:u32`. `elapsed_us`: from the first write to the last byte handed to USB. `max_write_us`: the longest single write, i.e. how long USB made the board wait. `short_writes`: writes USB took only part of (data lost on the board) |
| 0xA0 | PresetEntry | `name:char[40]`: a preset's name, without `.tsp` |
| 0xA1 | PresetListEnd | `count:u32 card_present:u8` |
| 0xA2 | NoteLatency | `total_us:u16 wait_us:u16`, sent for each audio update that starts a note (notes struck together share one). `total_us`: from the firmware handling the note-on to the note's first sample entering the DAC. `wait_us`: the part spent waiting for that audio update; the rest is the I2S output buffer. Measured at the start of the update from the output DMA position and block queue |
| 0x9F | Log | UTF-8 text; used for the crash report of the previous run, if there was one |

The board only measures in the self-tests; the PASS/FAIL thresholds live in
`host/teensy_protocol.py` (`judge_*` functions).

## Presets

A preset file is `magic:char[4]` = `TSLP`, `version:u16` = 1,
`body_size:u16` = 402, the `Settings` event body, and `checksum:u32` (32-bit
FNV-1a of everything before it): 414 bytes. Older files have shorter bodies:
214 bytes (version 8: no decay, sustain, filter, or master), 259 (version 9:
no master), 313 (version 10: no tempo, arpeggiator, or sequencer), or 385
(version 11: no crusher). A body of 214 bytes or more loads, and the fields it lacks take
their defaults (decay 100 ms, sustain 1, filter off, master volume 100 %,
limiter on, effects and crusher off, 120 BPM, arpeggiator off, the default pattern).
Loading one sets the envelope, filter, master, crusher, MIDI options, tempo,
arpeggiator, and pattern, reloads each column's recording by name from `/recordings` (if
a different one is loaded), then sets the columns; a column of the Recording
type whose recording is gone becomes Sine. The stored `recording_samples`
are ignored.

The board also saves its current settings to `/presets/.last.tsp` 2 s after
the last change (not while recording or playing) and loads that file at
power-up. Names starting with `.` are hidden from `ListPresets` and refused
by the preset commands.

## MIDI input

The DIN input (and `MidiInject`) understands, on the channel set by
`SetMidiOptions`: Note On/Off, pitch bend, CC1 mod wheel, CC64 sustain pedal
(down at 64 and above), CC120 all sound off and CC123 all notes off (both
release every note), and CC121 reset controllers (bend centered, mod wheel 0,
pedal up). While the pedal is down, released keys keep sounding until it
comes up; a key still held when the pedal comes up keeps sounding. With the
arpeggiator on, the pedal holds the arpeggio's notes instead. CC123 and
CC120 also stop the sequencer and arpeggiator.

## Filter (37 bytes)

Each voice has its own filter between the AM stage and its volume envelope,
with its own filter envelope, shared by `SetFilter` and `Settings`.

| Field | Type | Meaning |
|---|---|---|
| type | u8 | 0 off, 1 ladder (4-pole, Moog-style), 2 low-pass 12 dB, 3 band-pass, 4 high-pass, 5 low-pass 24 dB (two state-variable stages) |
| cutoff_hz | f32 | 20–20000 Hz: the cutoff for note C4 with the filter envelope at zero |
| resonance | f32 | 0–1. State-variable types: Q 0.7–5 (low-pass 24 dB puts it on its second stage). Ladder: its resonance, self-oscillating near 1 |
| key_track | f32 | 0–1: how far the cutoff follows the played pitch (and pitch bend); 1 moves it an octave per octave |
| env_octaves | f32 | −7 to 7: how far the filter envelope moves the cutoff at its peak. Negative lowers it |
| velocity | f32 | 0–1: how much a soft note shrinks the envelope amount: it is scaled by 1 − velocity + velocity·v/127 |
| attack_ms, decay_ms | f32 | Filter envelope times, 0–5000 ms |
| sustain | f32 | 0–1: fraction of the amount held while the key is down |
| release_ms | f32 | 0–5000 ms |

Per voice, the cutoff is
`cutoff_hz · 2^(key_track · (note − 60 + bend) / 12 + env_octaves · scale · envelope)`,
clamped to 20 Hz–20 kHz (the state-variable types stop at 19.8 kHz). The
low-pass, band-pass, high-pass, and 24 dB types are a zero-delay-feedback
state-variable filter with its cutoff updated every 16 samples. Total audio
CPU measured with all 8 voices sounding a carrier with FM and AM: no filter
12.5 %; low-pass 12 dB, band-pass, or high-pass 14 %; low-pass 24 dB 14.7 %;
ladder 53 %. The ladder's audio updates miss the DAC deadline (see below),
which adds 0.7 ms of latency while it plays.

## Master (54 bytes)

Shared by `SetMaster` and `Settings`. The bus sums the 8 voices in floating
point and applies, in order: volume, DC blocker, the crusher (below), chorus,
delay, reverb, limiter. Sound from `PlayFile` and the test sounds doesn't pass
through it.

| Field | Type | Meaning |
|---|---|---|
| volume | f32 | 0–1, linear gain (the GUI's slider is squared) |
| dc_block | u8 | 1: a 5 Hz high-pass. Off by default: DC waveforms and offsets are part of the lab |
| limiter | u8 | 1 (default): no look-ahead; gain drops at once on a peak over the ceiling and recovers over 100 ms. 0: peaks over full scale clip |
| ceiling_db | f32 | −24 to 0 dBFS |
| chorus_on | u8 | Two taps swinging around 12 ms by up to 5 ms, 90° apart (left, right) |
| chorus_rate_hz, chorus_depth, chorus_mix | f32 | 0.05–5 Hz; 0–1; 0–1 (1 = equal dry and chorus) |
| delay_on | u8 | |
| delay_ms | f32 | 10–1000 (ping-pong at most 500). A change glides over about 45 ms, bending the echoes' pitch |
| delay_feedback | f32 | 0–0.95: each echo's level relative to the one before |
| delay_tone | f32 | 0–1: a low-pass in the feedback, 500 Hz to 20 kHz |
| delay_mix | f32 | 0–1: echo level (the dry sound is unchanged) |
| delay_ping_pong | u8 | Echoes alternate right, left, right… |
| reverb_on | u8 | Freeverb, stereo |
| reverb_size, reverb_damping, reverb_mix | f32 | 0–1 each |

Switching an effect on starts it from silence. `StopAudio` also cuts the
delay and reverb tails. When nothing plays and the tails have died away, the
bus stops computing.

## Crusher (17 bytes)

Shared by `SetCrusher` and `Settings`. The bitcrusher works one sample at a
time, so it adds no delay; it comes before chorus, delay, and reverb, so their
echoes repeat the crushed sound. Each sample is boosted by the drive, clipped
at full scale, held to the reduced rate, rounded to the nearest of the fewer
levels, and mixed with the clean sound.

| Field | Type | Meaning |
|---|---|---|
| on | u8 | Off by default |
| bits | f32 | 1–16 (default 8): steps of 2^−(bits−1) of full scale. Fractional values sweep smoothly. 0 is a step, so silence stays silent |
| rate_hz | f32 | 1000–44100 (default 11025): a new sample is taken at this rate and held in between; 44100 = no reduction. Fractional ratios give the occasional longer or shorter hold. A held sample can hold a note's start back by up to one hold (1 ms at 1 kHz) |
| drive | f32 | 0–1: 0 to +24 dB before crushing (default 0) |
| mix | f32 | 0–1: 0 the clean sound, 1 (default) only the crushed one |

## Tempo (8 bytes)

`bpm:f32` 30–300 (quarter notes), `swing:f32` 0–0.5: every second step
plays this share of a step late. Shared by `SetTempo` and `Settings`.

Divisions, used by `Arp` and `Sequencer`: 0 1/4, 1 1/8, 2 1/8 triplet,
3 1/16, 4 1/16 triplet, 5 1/32.

## Arp (9 bytes)

`enabled:u8 mode:u8 octaves:u8 division:u8 gate:f32 latch:u8`. Modes: 0 up,
1 down, 2 up-down, 3 random, 4 as played. Octaves 1–4; gate 0.05–1, the
share of a step each note lasts.

With the arpeggiator on, keys (DIN, `NoteOn`, `MidiInject`) don't sound
directly: the held keys play one at a time. The first key plays at once, as
fast as a key played directly; the next notes follow the tempo. While the
sequencer runs, a new arpeggio instead starts on the next step of its own
division counted from the sequencer's start, so the two stay in time. Up,
down, and up-down continue from the last note's pitch, so keys added or
released mid-arpeggio don't make it jump. With `latch`, the arpeggio keeps
playing after the keys are released, until a new chord replaces it.

## Sequencer (55 bytes)

`length:u8` 1–16, `division:u8`, `gate:f32` 0.05–1, `key_transpose:u8`,
then 16 × `on:u8 note:u8 velocity:u8` (note 0–127, velocity 1–127, also for
steps that are off).

With `key_transpose`, keys pressed while the sequencer runs transpose the
pattern from its next step (C4, note 60, plays it as written) and don't
sound; while it is stopped they play normally.

The arpeggiator and sequencer run on the board's clock, from the main loop.
Step times are computed from the step number, so they never drift; each note
starts with the next audio block (within 1.45 ms), like a key. The hardware
test measures them from recordings of the synth.

## Audio deadline

Audio updates run every 1.45 ms (64 samples), when the I2S input's DMA
wraps. At power-up the firmware moves the input DMA's place in its buffer so
that each update starts at frame 17 of the 32-frame half of the DAC's buffer
being sent (`update_start_frame` in telemetry). It must queue its block before
that half ends, 15 frames (340 µs) later. Left alone, the phase falls wherever
startup timing puts it, and one frame later leaves only 250 µs. An update that misses
leaves the output playing half a block (0.7 ms) later for as long as sound
keeps streaming; it recovers once the output goes silent. So:

- The reverb runs after the I2S output in each update; its sound reaches the
  bus one update (1.45 ms) later, an inaudible pre-delay.
- Effect buffers are cleared from the main loop, never inside an update.
- Telemetry reports `late_updates` and `update_max_us`, and the hardware
  test fails if the fullest patch (8 voices, FM, AM, 24 dB filter, every
  effect: about 260 µs) misses.

## ModSection (24 bytes)

One column of the Carrier / FM / AM table, shared by `SetModulation` and `Settings`.

| Field | Type | Meaning |
|---|---|---|
| enabled | u8 | Column on. A disabled carrier is silent; disabled FM/AM leave the carrier unmodulated |
| shape | u8 | 0 DC, 1 sine, 2 square, 3 triangle, 4 ramp up, 5 ramp down, 6 noise (sample and hold), 7 pulse, 8 trapezium, 9 sine power, 10 recording (the column's loaded recording as one period; `BadRequest` until one is loaded), 11 microphone (live, boosted 8×), 12 analog input (live, A0; ±3.3 V at its network input = full scale). Live types ignore frequency, symmetry, and phase; a live carrier is not frequency modulated |
| frequency_from_midi | u8 | 1: `frequency` is a ratio of the played note's pitch (0.0001–16), bent by the pitch wheel |
| frequency | f32 | Hz (0.01–20000), or the ratio above |
| level_source | u8 | 0: `level` as set. 1: `level` is the maximum, scaled by key velocity as 0.1 + 0.9·(v/127)². 2: `level` is the maximum, scaled by the mod wheel (CC1) as w/127 |
| level | f32 | Carrier: peak volts, 0–2.97 (DAC full scale). FM: index 0–3. AM: index 0–1 |
| offset | f32 | Carrier: volts, ±2.97. FM: −0.75 to 3. AM: −1 to 1 |
| symmetry | f32 | 0–1: duty cycle, rise fraction, or shape warp |
| phase_degrees | f32 | 0–360. FM/AM modulator phase at each note-on; ignored for the carrier |

FM is exponential: index k raises the pitch by (1 + k) at the modulator's
peak and lowers it by the same interval at its trough; offset shifts the
pitch by (1 + offset). AM multiplies the carrier by
(1 + offset + k·m) / (1 + |offset| + k), so it never exceeds the carrier's level.

## Recording files

Names are NUL-padded UTF-8, at most 39 bytes, with no folder part. Recordings
live in `/recordings` on the Teensy 4.1's built-in SD slot (FAT32 or exFAT)
and are named `rec_YYYY-MM-DD_HH-MM-SS.wav` from the host's clock.

Each is a 16-bit mono 44.1 kHz WAV with a 512-byte header: `RIFF`, `fmt `,
a `tnpk` chunk (`peak:u16 reserved:u16`, the largest |sample|, used for
playback gain), `JUNK` padding, then `data` starting at byte 512. The header's
lengths are updated every 5 s while recording, so a file survives power loss
up to the last update.

## Recording waveform type

With shape 10, the column plays its loaded recording as one period of the
wave, with linear interpolation. At a frequency of 44100 / samples Hz it
plays at its own speed and pitch; with MIDI frequency, a ratio of
(44100 / samples) / 261.63 plays it at its own pitch on C4. The carrier's
recording restarts from the beginning at each note-on; FM and AM recordings
restart at their phase. Symmetry does not apply.
