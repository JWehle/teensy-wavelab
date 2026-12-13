// 8-voice polyphonic synth. Each voice is a carrier oscillator with optional
// frequency modulation (FM) and amplitude modulation (AM), modeled on the
// Digilent WaveForms generator's Carrier / FM / AM table.
#pragma once

#include <Arduino.h>

#include "master_bus.h"
#include "protocol.h"

// Peak output of the PCM5102A at digital full scale: 2.1 Vrms * sqrt(2).
constexpr float DAC_PEAK_VOLTS = 2.97f;

enum class Shape : uint8_t {
  Dc = 0,
  Sine = 1,
  Square = 2,
  Triangle = 3,
  RampUp = 4,
  RampDown = 5,
  Noise = 6,
  Pulse = 7,
  Trapezium = 8,
  SinePower = 9,
  Recording = 10,   // a recording from the SD card, as one period
  Microphone = 11,  // the live microphone signal
  AnalogIn = 12,    // the live signal on A0
};
constexpr uint8_t SHAPE_COUNT = 13;

enum class Section : uint8_t { Carrier = 0, Fm = 1, Am = 2 };

// What scales a column's Amplitude/Index.
enum class LevelSource : uint8_t {
  Fixed = 0,     // the value as set
  Velocity = 1,  // the value is the maximum, scaled by key velocity
  ModWheel = 2,  // the value is the maximum, scaled by the mod wheel (CC1)
};
constexpr uint8_t LEVEL_SOURCE_COUNT = 3;
constexpr uint8_t SECTION_COUNT = 3;

// One column of the modulation table.
struct ModSection {
  bool enabled;
  Shape shape;
  bool frequencyFromMidi;   // true: frequency is a ratio of the MIDI note's pitch
  float frequency;          // Hz, or the ratio when frequencyFromMidi
  LevelSource levelSource;
  float level;              // carrier: peak volts; FM/AM: index (1.0 = 100 %)
  float offset;             // carrier: volts; FM/AM: fraction (1.0 = 100 %)
  float symmetry;           // 0..1
  float phaseDegrees;       // FM/AM: modulator phase at note start
};

enum class FilterType : uint8_t {
  Off = 0,
  Ladder = 1,     // 24 dB/octave low-pass, Moog-style ladder: about 6 % CPU per voice
  LowPass = 2,    // 12 dB/octave state-variable filter
  BandPass = 3,
  HighPass = 4,
  LowPass24 = 5,  // 24 dB/octave: two state-variable stages, a tenth of the ladder's CPU
};
constexpr uint8_t FILTER_TYPE_COUNT = 6;

// The per-voice filter and its own ADSR envelope.
struct FilterSettings {
  FilterType type;
  float cutoffHz;     // at C4, before the envelope
  float resonance;    // 0..1 (the ladder self-oscillates near 1)
  float keyTrack;     // 0..1: the cutoff follows the played pitch by this fraction
  float envOctaves;   // -7..7: cutoff shift at the envelope's peak
  float velocity;     // 0..1: how much velocity scales the envelope amount
  float attackMs, decayMs, sustain, releaseMs;
};

struct SynthSettings {
  ModSection sections[SECTION_COUNT];
  float attackMs;  // volume envelope
  float decayMs;
  float sustain;   // 0..1
  float releaseMs;
  char recordingNames[SECTION_COUNT][protocol::NAME_LENGTH];  // "" = none loaded
  uint32_t recordingSamples[SECTION_COUNT];
  uint8_t bendRangeSemitones;  // pitch bend wheel span each way, 0..24
  uint8_t midiChannel;         // 0 = all channels (omni), 1..16
  FilterSettings filter;
  MasterSettings master;  // volume, output safety, effects
  CrusherSettings crusher;
};

// Live MIDI controller state.
struct MidiControls {
  int16_t pitchBend;  // -8192..8191
  uint8_t modWheel;   // 0..127
  bool sustain;       // pedal down (CC64 >= 64)
};

void synthSetup();
// Call from loop(): stops the oscillators of voices that have gone silent.
void synthService();
void synthNoteOn(uint8_t note, uint8_t velocity);
void synthNoteOff(uint8_t note);
// Releases every note, including notes held by the sustain pedal.
void synthAllNotesOff();
void synthPitchBend(int16_t value);  // -8192..8191
void synthModWheel(uint8_t value);   // 0..127
void synthSustain(bool down);
// Centers pitch bend, zeroes the mod wheel, and lifts the sustain pedal.
void synthResetControllers();
const MidiControls &synthMidiControls();
bool synthSetMidiOptions(uint8_t bendRangeSemitones, uint8_t midiChannel);
// Returns false (and changes nothing) if a value is out of range.
bool synthSetSection(Section section, const ModSection &value);
// Loads a recording (at most 1 s) from the SD card for a column's Recording
// type. On failure the column has no recording, and a column set to
// Recording falls back to Sine.
protocol::Status synthLoadRecording(Section section, const char *name);
bool synthSetEnvelope(float attackMs, float decayMs, float sustain, float releaseMs);
bool synthSetFilter(const FilterSettings &filter);
bool synthSetMaster(const MasterSettings &master);
bool synthSetCrusher(const CrusherSettings &crusher);
const SynthSettings &synthSettings();
// The settings as sent in a Settings event (and stored in preset files).
void synthSettingsToWire(protocol::SettingsBody &body);
// The power-up defaults, for fields an older preset file lacks.
void synthDefaultsToWire(protocol::SettingsBody &body);
FilterSettings synthFilterFromWire(const protocol::FilterWire &wire);
MasterSettings synthMasterFromWire(const protocol::MasterWire &wire);
CrusherSettings synthCrusherFromWire(const protocol::CrusherWire &wire);

ModSection synthSectionFromWire(const protocol::ModSectionWire &wire);
// Counts every settings change, so changes can be noticed and autosaved.
uint32_t synthChangeCount();
void synthVoiceMasks(uint8_t &sounding, uint8_t &held);
// millis() at the last note-on.
uint32_t synthLastNoteAt();
