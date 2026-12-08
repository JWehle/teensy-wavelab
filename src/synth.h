// 8-voice polyphonic synth. Each voice is a carrier oscillator with optional
// frequency modulation (FM) and amplitude modulation (AM), modeled on the
// Digilent WaveForms generator's Carrier / FM / AM table.
#pragma once

#include <Arduino.h>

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
constexpr uint8_t SECTION_COUNT = 3;

// One column of the modulation table.
struct ModSection {
  bool enabled;
  Shape shape;
  bool frequencyFromMidi;   // true: frequency is a ratio of the MIDI note's pitch
  float frequency;          // Hz, or the ratio when frequencyFromMidi
  bool levelFromVelocity;   // true: level is the maximum, scaled by key velocity
  float level;              // carrier: peak volts; FM/AM: index (1.0 = 100 %)
  float offset;             // carrier: volts; FM/AM: fraction (1.0 = 100 %)
  float symmetry;           // 0..1
  float phaseDegrees;       // FM/AM: modulator phase at note start
};

struct SynthSettings {
  ModSection sections[SECTION_COUNT];
  float attackMs;
  float releaseMs;
  char recordingNames[SECTION_COUNT][protocol::NAME_LENGTH];  // "" = none loaded
  uint32_t recordingSamples[SECTION_COUNT];
};

void synthSetup();
void synthNoteOn(uint8_t note, uint8_t velocity);
void synthNoteOff(uint8_t note);
void synthAllNotesOff();
// Returns false (and changes nothing) if a value is out of range.
bool synthSetSection(Section section, const ModSection &value);
// Loads a recording (at most 1 s) from the SD card for a column's Recording
// type. On failure the column has no recording, and a column set to
// Recording falls back to Sine.
protocol::Status synthLoadRecording(Section section, const char *name);
bool synthSetEnvelope(float attackMs, float releaseMs);
const SynthSettings &synthSettings();
void synthVoiceMasks(uint8_t &sounding, uint8_t &held);
