// Test sounds and hardware self-tests. The tests only measure; the host
// decides PASS/FAIL (see host/teensy_protocol.py).
#pragma once

#include <Arduino.h>

#include "protocol.h"

enum class TestSoundKind : uint8_t {
  Tone = 0,   // A4 through the synth, 3 s
  Chord = 1,  // 6-note C major 7 through the synth, 3 s
  Left = 2,   // 440 Hz sine on the left channel only, 2 s
  Right = 3,  // 440 Hz sine on the right channel only, 2 s
  Sweep = 4,  // 20 Hz to 20 kHz sine sweep, 8 s
};

bool audioIsFree();
bool testSoundActive();
protocol::Status startTestSound(uint8_t kind);
void stopTestSound();
void testSoundService();

// Blocking self-tests. Each sends TestStarted, then its result event.
protocol::Status runDacTest();       // DAC current: silence vs. signal
protocol::Status runLoopbackTest();  // needs jumper pin 7 -> pin 8, no mic
protocol::Status runAnalogTest();    // needs the A0/A1 level-shift network
protocol::Status runMidiProbe();     // times MIDI edges on pin 0
protocol::Status runMidiRaw();       // streams raw MIDI bytes for 8 s
