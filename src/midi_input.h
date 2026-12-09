// DIN MIDI input on Serial1 (pin 0) through a PC817 optocoupler.
// Notes, pitch bend, mod wheel (CC1), sustain (CC64), and CC120/121/123
// drive the synth; every channel message is forwarded to the host as a
// MidiMessage event.
#pragma once

#include <Arduino.h>

constexpr uint32_t MIDI_BAUD = 31250;

void midiInputSetup();
void midiInputService();
// Handles one channel message, from DIN MIDI or injected by the host.
void midiInputHandle(uint8_t status, uint8_t first, uint8_t second);
