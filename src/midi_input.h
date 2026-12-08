// DIN MIDI input on Serial1 (pin 0) through a PC817 optocoupler.
// Note On/Off messages drive the synth; every channel message is forwarded
// to the host as a MidiMessage event.
#pragma once

#include <Arduino.h>

constexpr uint32_t MIDI_BAUD = 31250;

void midiInputSetup();
void midiInputService();
