// Binary USB protocol shared with host/teensy_protocol.py. See PROTOCOL.md.
//
// Every packet is [type:u8][body...], COBS-encoded and terminated by 0x00.
// Bodies are packed little-endian structs. Commands (host -> board) are
// 0x01-0x7F; events (board -> host) are 0x80-0xFF.
#pragma once

#include <Arduino.h>

namespace protocol {

constexpr uint32_t VERSION = 14;

// Recording file names (no folder), NUL-padded.
constexpr size_t NAME_LENGTH = 40;

enum class Command : uint8_t {
  Ping = 0x01,
  GetSettings = 0x02,
  SetTelemetry = 0x03,
  SetModulation = 0x10,
  LoadSectionRecording = 0x11,
  SetFilter = 0x12,
  SetEnvelope = 0x13,
  NoteOn = 0x14,
  NoteOff = 0x15,
  AllNotesOff = 0x16,
  TestSound = 0x17,
  SetMidiOptions = 0x18,
  MidiInject = 0x19,
  SetMaster = 0x1A,
  SetTempo = 0x1B,
  SetArp = 0x1C,
  SetSequencer = 0x1D,
  SequencerRun = 0x1E,
  SetCrusher = 0x1F,
  RecordStart = 0x20,
  PlayFile = 0x21,
  DownloadFile = 0x22,
  StopAudio = 0x23,
  ListRecordings = 0x24,
  DeleteRecording = 0x25,
  SequencerRecord = 0x26,
  DacTest = 0x30,
  LoopbackTest = 0x31,
  // 0x32 was AnalogTest (removed in version 5)
  MidiProbe = 0x33,
  MidiRaw = 0x34,
  UsbThroughput = 0x35,
  SavePreset = 0x40,
  LoadPreset = 0x41,
  ListPresets = 0x42,
  DeletePreset = 0x43,
};

enum class Event : uint8_t {
  Pong = 0x81,
  Settings = 0x82,
  Ack = 0x83,
  Telemetry = 0x84,
  MidiMessage = 0x85,
  RecordingDone = 0x86,
  PlaybackStarted = 0x87,
  PlaybackDone = 0x88,
  RecordingHeader = 0x89,
  RecordingChunk = 0x8A,
  RecordingEnd = 0x8B,
  RecordingStarted = 0x8C,
  RecordingEntry = 0x8D,
  RecordingListEnd = 0x8E,
  TestStarted = 0x8F,
  DacTestResult = 0x90,
  LoopbackResult = 0x91,
  // 0x92 was AnalogTestResult (removed in version 5)
  MidiProbeResult = 0x93,
  MidiRawData = 0x94,
  MidiRawEnd = 0x95,
  ThroughputStart = 0x96,
  ThroughputData = 0x97,
  ThroughputEnd = 0x98,
  PresetEntry = 0xA0,
  PresetListEnd = 0xA1,
  NoteLatency = 0xA2,
  Log = 0x9F,
};

enum class Status : uint8_t {
  Ok = 0,
  Busy = 1,
  // 2 was NoRecording (unused since version 3)
  BadRequest = 3,
  Failed = 4,
  UnknownCommand = 5,
  NoCard = 6,
  NotFound = 7,
};

// ----- Command bodies -----

struct __attribute__((packed)) SetTelemetryBody {
  uint16_t periodMs;  // 0 = off
};
// One column of the modulation table (Carrier, FM or AM). 24 bytes.
struct __attribute__((packed)) ModSectionWire {
  uint8_t enabled;
  uint8_t shape;            // 0 DC, 1 sine, 2 square, 3 triangle, 4 ramp up,
                            // 5 ramp down, 6 noise, 7 pulse, 8 trapezium,
                            // 9 sine power, 10 recording (load one first),
                            // 11 microphone, 12 analog input (A0)
  uint8_t frequencyFromMidi;
  float frequency;          // Hz, or ratio of the MIDI note pitch
  uint8_t levelSource;      // 0 fixed, 1 key velocity, 2 mod wheel (level = maximum)
  float level;              // carrier: peak volts; FM/AM: index (1.0 = 100 %)
  float offset;             // carrier: volts; FM/AM: fraction
  float symmetry;           // 0..1
  float phaseDegrees;       // 0..360
};
struct __attribute__((packed)) SetModulationBody {
  uint8_t section;  // 0 carrier, 1 FM, 2 AM
  ModSectionWire value;
};
struct __attribute__((packed)) LoadSectionRecordingBody {
  uint8_t section;
  char name[NAME_LENGTH];  // a WAV in /recordings, 44.1 kHz, at most 1 s
};
// The volume envelope.
struct __attribute__((packed)) SetEnvelopeBody {
  float attackMs;
  float decayMs;
  float sustain;  // 0..1, the level held while the key is down
  float releaseMs;
};
// The per-voice filter and its envelope. 37 bytes.
struct __attribute__((packed)) FilterWire {
  uint8_t type;        // 0 off, 1 low-pass 24 dB ladder, 2 low-pass 12 dB,
                       // 3 band-pass, 4 high-pass, 5 low-pass 24 dB (two
                       // state-variable stages)
  float cutoffHz;      // 20..20000, at C4 before the envelope
  float resonance;     // 0..1
  float keyTrack;      // 0..1: the cutoff follows the played pitch by this fraction
  float envOctaves;    // -7..7: how far the envelope moves the cutoff at its peak
  float velocity;      // 0..1: how much key velocity scales the envelope amount
  float attackMs;
  float decayMs;
  float sustain;       // 0..1
  float releaseMs;
};
// Master volume, output safety, and effects. 54 bytes.
struct __attribute__((packed)) MasterWire {
  float volume;         // 0..1
  uint8_t dcBlock;
  uint8_t limiter;
  float ceilingDb;      // -24..0
  uint8_t chorusOn;
  float chorusRateHz;   // 0.05..5
  float chorusDepth;    // 0..1
  float chorusMix;      // 0..1
  uint8_t delayOn;
  float delayMs;        // 10..1000 (ping-pong: at most 500)
  float delayFeedback;  // 0..0.95
  float delayTone;      // 0..1
  float delayMix;       // 0..1
  uint8_t delayPingPong;
  uint8_t reverbOn;
  float reverbSize;     // 0..1
  float reverbDamping;  // 0..1
  float reverbMix;      // 0..1
};
// The bitcrusher, the master bus's first effect. 17 bytes.
struct __attribute__((packed)) CrusherWire {
  uint8_t on;
  float bits;    // 1..16
  float rateHz;  // 1000..44100 (44100 = no reduction)
  float drive;   // 0..1: 0..+24 dB
  float mix;     // 0..1
};
// The clock shared by the arpeggiator and the step sequencer. 8 bytes.
struct __attribute__((packed)) TempoWire {
  float bpm;    // 30..300
  float swing;  // 0..0.5: every second step is late by this fraction of a step
};
// 9 bytes.
struct __attribute__((packed)) ArpWire {
  uint8_t enabled;
  uint8_t mode;      // 0 up, 1 down, 2 up-down, 3 random, 4 as played
  uint8_t octaves;   // 1..4
  uint8_t division;  // 0 1/4, 1 1/8, 2 1/8 triplet, 3 1/16, 4 1/16 triplet, 5 1/32
  float gate;        // 0.05..1: note length as a fraction of a step
  uint8_t latch;     // keep playing after the keys are released
};
struct __attribute__((packed)) StepWire {
  uint8_t on;
  uint8_t note;      // 0..127
  uint8_t velocity;  // 1..127
};
constexpr size_t SEQUENCER_STEPS = 16;
// 55 bytes.
struct __attribute__((packed)) SequencerWire {
  uint8_t length;    // 1..16 steps
  uint8_t division;  // as ArpWire
  float gate;        // 0.05..1
  uint8_t keyTranspose;  // while running, keys transpose the pattern (C4 = as written)
  StepWire steps[SEQUENCER_STEPS];
};
struct __attribute__((packed)) SequencerRunBody {
  uint8_t run;
};
struct __attribute__((packed)) SequencerRecordBody {
  uint8_t action;  // 0 stop, 1 start, 2 rest, 3 back
};
struct __attribute__((packed)) NoteOnBody {
  uint8_t note;
  uint8_t velocity;
};
struct __attribute__((packed)) NoteOffBody {
  uint8_t note;
};
struct __attribute__((packed)) RecordStartBody {
  uint32_t durationMs;  // 0 = record until StopAudio
  uint32_t localTime;   // host clock, seconds since 1970 in local time; names the file
  uint8_t source;       // 0 microphone, 1 synth output (from its first sound)
};
struct __attribute__((packed)) FileNameBody {
  char name[NAME_LENGTH];
};
struct __attribute__((packed)) SetMidiOptionsBody {
  uint8_t bendRangeSemitones;  // 0..24
  uint8_t midiChannel;         // 0 = all (omni), 1..16
};
// A channel message handled exactly as if it came from the DIN input.
struct __attribute__((packed)) MidiInjectBody {
  uint8_t status;
  uint8_t data1;
  uint8_t data2;
};
struct __attribute__((packed)) TestSoundBody {
  uint8_t kind;  // 0 tone, 1 chord, 2 left, 3 right, 4 sweep
};

// ----- Event bodies -----

struct __attribute__((packed)) PongBody {
  uint32_t protocolVersion;
  uint32_t uptimeMs;
  uint8_t powerSensorFound;
  uint32_t sampleRate;
  uint8_t sdCardPresent;
  uint8_t voiceCount;
};

struct __attribute__((packed)) SettingsBody {
  float attackMs;
  float releaseMs;
  ModSectionWire sections[3];  // carrier, FM, AM
  char recordingNames[3][NAME_LENGTH];  // loaded for the Recording type; "" = none
  uint32_t recordingSamples[3];
  uint8_t bendRangeSemitones;
  uint8_t midiChannel;  // 0 = omni
  float decayMs;        // volume envelope, with attackMs and releaseMs above
  float sustain;
  FilterWire filter;
  MasterWire master;
  TempoWire tempo;
  ArpWire arp;
  SequencerWire sequencer;
  CrusherWire crusher;
};

struct __attribute__((packed)) AckBody {
  uint8_t command;
  uint8_t status;
};

struct __attribute__((packed)) TelemetryBody {
  uint32_t uptimeMs;
  uint8_t powerValid;
  float busVolts;
  float currentMilliamps;
  float audioCpu;
  float audioCpuMax;
  uint16_t audioMemory;
  uint16_t audioMemoryMax;
  uint8_t audioMode;  // 0 idle, 1 recording, 2 playing, 3 test sound
  uint32_t recordedSamples;
  uint32_t playbackPosition;
  uint32_t targetSamples;  // recording limit or playback length; 0 = none
  float micPeak;  // 0..1 since the last telemetry packet
  float micRms;
  uint8_t voicesSounding;  // bitmask
  uint8_t voicesHeld;      // bitmask
  float analogPeak;        // A0 input, 0..1 since the last telemetry packet
  int16_t pitchBend;       // -8192..8191
  uint8_t modWheel;        // 0..127
  uint8_t sustain;         // 1 = pedal down
  uint32_t loopMaxUs;      // longest loop() pass since the last telemetry packet
  uint16_t loopAvgUs;      // average loop() pass since the last telemetry packet
  float busPeak;           // synth before the limiter, 1 = full scale (can exceed 1)
  float outputPeak;        // synth after the limiter
  float limiterDb;         // the limiter's largest gain reduction, dB
  uint16_t lateUpdates;    // audio updates that missed the DAC's deadline
  uint16_t updateMaxUs;    // longest time from an update's start to queuing its block
  uint8_t sequencerStep;   // the step playing, 0..15; 0xFF when stopped
  uint8_t arpNote;         // the arpeggiator's note; 0xFF when it isn't playing
  uint8_t updateStartFrame;  // frame of the DAC's half-buffer where audio updates start
  uint8_t sequencerRecord;   // 0 off, 1 step recording, 2 live recording
  uint8_t recordCursor;      // step recording: the step the next key fills, 0..16
};

// Sent for each audio update that starts a note (notes struck together share
// one): from the firmware handling the note-on to its first sample entering
// the DAC.
struct __attribute__((packed)) NoteLatencyBody {
  uint16_t totalUs;
  uint16_t waitUs;  // of which waiting for the next audio update
};

struct __attribute__((packed)) MidiMessageBody {
  uint8_t status;
  uint8_t data1;
  uint8_t data2;
};

enum class RecordingResult : uint8_t {
  LengthReached = 0,
  Stopped = 1,
  NoMicData = 2,   // no I2S data: the file is deleted
  CardError = 3,   // write failed, card full, or card removed
};

struct __attribute__((packed)) RecordingStartedBody {
  char name[NAME_LENGTH];
  uint32_t targetSamples;  // 0 = until stopped
};

struct __attribute__((packed)) RecordingDoneBody {
  uint8_t result;  // RecordingResult
  uint32_t samples;
  uint16_t peak;
  float rms;
  int16_t minimum;
  int16_t maximum;
  uint32_t droppedBlocks;  // audio blocks (AUDIO_BLOCK_SAMPLES each) lost: the card was too slow
  char name[NAME_LENGTH];
};

struct __attribute__((packed)) PlaybackStartedBody {
  float gain;
  uint32_t samples;
  char name[NAME_LENGTH];
};

struct __attribute__((packed)) RecordingEntryBody {
  char name[NAME_LENGTH];
  uint32_t samples;     // per channel
  uint32_t sampleRate;  // 0 if the file is not a readable 16-bit PCM WAV
  uint8_t channels;
  uint16_t peak;        // 0 if unknown (files not recorded by the board)
  uint32_t created;     // local time, seconds since 1970; 0 if unknown
  uint32_t bytes;
};

struct __attribute__((packed)) RecordingListEndBody {
  uint32_t count;
  uint8_t cardPresent;
  uint64_t totalBytes;
  uint64_t freeBytes;
};

struct __attribute__((packed)) RecordingHeaderBody {
  uint32_t samples;
  uint32_t sampleRate;
};

constexpr size_t RECORDING_CHUNK_SAMPLES = 1024;
struct __attribute__((packed)) RecordingChunkHeader {
  uint32_t offset;  // followed by up to RECORDING_CHUNK_SAMPLES int16 samples
};

struct __attribute__((packed)) TestStartedBody {
  uint8_t command;
  uint16_t durationMs;
};

struct __attribute__((packed)) CurrentStatsBody {
  float mean;
  float minimum;
  float maximum;
};
struct __attribute__((packed)) DacTestResultBody {
  CurrentStatsBody silenceBefore;
  CurrentStatsBody signal;
  CurrentStatsBody silenceAfter;
};

struct __attribute__((packed)) ChannelLevelBody {
  float rms;
  float frequency;
};
// phases: 0 silence, 1 sine on left, 2 sine on right; channels: 0 left, 1 right
struct __attribute__((packed)) LoopbackResultBody {
  ChannelLevelBody levels[3][2];
};

struct __attribute__((packed)) MidiProbeResultBody {
  uint32_t edges;
  uint32_t glitches;
  uint32_t lowPulseBits[10];  // index 0..8 = 1..9 bits, 9 = longer
  float shortestLowUs;
  float shortestHighUs;
  float lowErrorUs;   // median deviation from a whole number of bits
  float highErrorUs;
};

// PresetEntry is a FileNameBody: the preset's name, without ".tsp".
struct __attribute__((packed)) PresetListEndBody {
  uint32_t count;
  uint8_t cardPresent;
};

struct __attribute__((packed)) MidiRawEndBody {
  uint32_t count;
};

// USB throughput test: the board sends totalBytes of junk as fast as it can.
// Mode 0 (raw): after ThroughputStart come exactly totalBytes bare bytes
// 1, 2 .. 255, 1, 2 .. (never 0, so they can't end a packet), written
// chunkBytes at a time, and no other event until ThroughputEnd.
// Mode 1 (framed): ThroughputData packets of chunkBytes each, every one
// holding 1, 2 .. 255, 1, 2 ..; other events may come in between.
constexpr uint16_t THROUGHPUT_MAX_RAW_CHUNK = 16384;
constexpr uint16_t THROUGHPUT_MAX_FRAMED_CHUNK = 2048;
constexpr uint32_t THROUGHPUT_MAX_TOTAL = 256UL * 1024 * 1024;
struct __attribute__((packed)) UsbThroughputBody {
  uint32_t totalBytes;
  uint16_t chunkBytes;
  uint8_t mode;  // 0 raw, 1 framed
};
// ThroughputStart echoes the UsbThroughputBody.
struct __attribute__((packed)) ThroughputEndBody {
  uint32_t bytesSent;   // payload bytes; less than asked if the host went away
  uint32_t elapsedUs;   // first write to the last byte handed to the USB stack
  uint32_t writeCalls;
  uint32_t maxWriteUs;  // longest single write: how long USB made the board wait
  uint32_t shortWrites; // writes USB accepted only part of (data lost on the board)
};

// ----- Sending -----

// Returns the bytes USB accepted: the encoded length + 1, or less if dropped.
size_t send(Event type, const void *body = nullptr, size_t length = 0);

template <typename T>
void sendBody(Event type, const T &body) {
  send(type, &body, sizeof(T));
}

void sendAck(Command command, Status status);
void sendLog(const char *text);

// While held, events are dropped (the raw throughput test owns the stream).
void holdEvents(bool hold);

// ----- Receiving -----

using Handler = void (*)(uint8_t type, const uint8_t *body, size_t length);

// Reads available USB bytes and calls handler once per complete packet.
void poll(Handler handler);

}  // namespace protocol
