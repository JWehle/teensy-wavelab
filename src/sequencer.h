// Arpeggiator and 16-step sequencer, clocked from loop() with micros().
//
// Every note from the keyboard (DIN MIDI, or NoteOn/NoteOff from the host)
// enters through playNoteOn() and playNoteOff(). With the arpeggiator off and
// the sequencer stopped (or not taking keys), they go straight to the synth.
// The arpeggiator's first note plays the moment a key goes down; only the
// notes after it wait for the clock.
#pragma once

#include <Arduino.h>

#include "protocol.h"

enum class ArpMode : uint8_t { Up = 0, Down = 1, UpDown = 2, Random = 3, AsPlayed = 4 };
constexpr uint8_t ARP_MODE_COUNT = 5;
// 1/4, 1/8, 1/8 triplet, 1/16, 1/16 triplet, 1/32.
constexpr uint8_t DIVISION_COUNT = 6;

struct TempoSettings {
  float bpm;
  float swing;
};

struct ArpSettings {
  bool enabled;
  ArpMode mode;
  uint8_t octaves;
  uint8_t division;
  float gate;
  bool latch;
};

struct SequencerStep {
  bool on;
  uint8_t note;
  uint8_t velocity;
};

struct SequencerSettings {
  uint8_t length;
  uint8_t division;
  float gate;
  bool keyTranspose;
  SequencerStep steps[protocol::SEQUENCER_STEPS];
};

void playNoteOn(uint8_t note, uint8_t velocity);
void playNoteOff(uint8_t note);
// The sustain pedal. With the arpeggiator on it holds the arpeggio's notes.
void playSustain(bool down);
// Stops the sequencer and arpeggiator and releases every note.
void playAllNotesOff();
// Call from loop(): plays the steps that are due.
void sequencerService();

void sequencerRun(bool run);

// Recording keys into the pattern. While recording, keys play straight to the
// synth (not through the arpeggiator or key transpose) and are written:
//   - Sequencer stopped (step recording): each key fills the next step, from
//     step 1; the pattern's length is the steps recorded so far. Rest leaves
//     a step silent, Back takes the last step off. 16 steps end it.
//   - Sequencer running (live recording): each key goes into the nearest
//     step. Rest silences the nearest step. Stopping the sequencer ends it.
enum class RecordAction : uint8_t { Stop = 0, Start = 1, Rest = 2, Back = 3 };
// False if the action doesn't apply now (Rest or Back while not recording,
// Back while running).
bool sequencerRecord(RecordAction action);
// 0 off, 1 step recording, 2 live recording.
uint8_t sequencerRecordState();
// Step recording: the step the next key fills, 0..16.
uint8_t sequencerRecordCursor();
// True once after each recorded change to the pattern.
bool sequencerTakeRecorded();

// The step playing, 0..15, or 0xFF when stopped.
uint8_t sequencerStep();
// The arpeggiator's sounding note, or 0xFF.
uint8_t arpNote();

// Each returns false (and changes nothing) if a value is out of range.
bool sequencerSetTempo(const TempoSettings &tempo);
bool sequencerSetArp(const ArpSettings &arp);
bool sequencerSetPattern(const SequencerSettings &pattern);
TempoSettings tempoFromWire(const protocol::TempoWire &wire);
ArpSettings arpFromWire(const protocol::ArpWire &wire);
SequencerSettings patternFromWire(const protocol::SequencerWire &wire);
// Fills the tempo, arpeggiator and sequencer fields of a Settings body.
void sequencerToWire(protocol::SettingsBody &body, bool defaults);
// Counts every settings change, so changes can be autosaved.
uint32_t sequencerChangeCount();
