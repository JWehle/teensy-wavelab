// Microphone recorder on the Teensy 4.1's built-in SD card slot.
//
// Recordings are 16-bit mono 44.1 kHz WAV files in /recordings, named from
// the host's clock (rec_2026-12-08_14-30-05.wav). Any 44.1 kHz 16-bit mono or
// stereo WAV in that folder can be played. Recording, playback, and
// downloads all stream through loop(), so none of them blocks it for long.
#pragma once

#include <Arduino.h>

#include "protocol.h"

enum class RecorderMode : uint8_t {
  Idle = 0,
  Recording = 1,
  Playing = 2,
};

// durationMs 0 records until recorderStop(). localTime (seconds since 1970,
// host local time) sets the board's clock for file names and timestamps.
// fromSynth: records the synth's output (resampling) instead of the mic,
// starting at its first sound.
protocol::Status recorderStartRecording(uint32_t durationMs, uint32_t localTime,
                                        bool fromSynth = false);
protocol::Status recorderPlay(const char *name);
protocol::Status recorderDownload(const char *name);
protocol::Status recorderList();
// Reads a whole 44.1 kHz WAV (stereo is averaged to mono) into RAM. Fails
// with BadRequest if it holds more than `capacity` samples.
protocol::Status recorderLoadSamples(const char *name, int16_t *destination, uint32_t capacity,
                                     uint32_t &length);
protocol::Status recorderDelete(const char *name);
void recorderStop();
void recorderService();

RecorderMode recorderMode();
uint32_t recorderRecordedSamples();
uint32_t recorderPlaybackPosition();
uint32_t recorderTargetSamples();
bool recorderCardPresent();
