// Synth settings on the SD card.
//
// Named presets live in /presets as <name>.tsp. The current settings are also
// saved automatically to /presets/.last.tsp a moment after every change, and
// loaded back at power-up, so a reset doesn't lose the sound. A preset stores
// the modulation table, envelope, MIDI options, and the names of the
// recordings its columns use; loading it reloads those recordings from
// /recordings (a column whose recording is gone falls back to Sine).
#pragma once

#include <Arduino.h>

#include "protocol.h"

// Loads the autosaved settings, if the card has them. Call after synthSetup().
void presetsSetup();
// Call from loop(): autosaves once the settings have been still for a moment.
void presetsService();

protocol::Status presetSave(const char *name);
protocol::Status presetLoad(const char *name);
protocol::Status presetDelete(const char *name);
// Sends a PresetEntry per preset, then PresetListEnd.
protocol::Status presetList();
