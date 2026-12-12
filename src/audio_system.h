// Every Teensy Audio Library object and connection lives in audio_system.cpp,
// so they are constructed in one well-defined order.
//
//   live inputs: mic (I2S left) -> micBoost, A0 (ADC2) -> analogLevel; either
//                can feed a voice's live carrier, FM, or AM stage
//   per voice: FM modulator -> carrier (freq input), carrierShape -> carrier
//              (shape input), carrier x AM modulator -> envelope
//   voices[0..7] -> masterBus (volume, chorus, delay, reverb, limiter) --+
//   sdPlayback (SD card) ------------------------------------------------+--> outputMixerLeft/Right -> I2S out
//   testSine (diagnostics only) -----------------------------------------+
//   I2S in (mic, left) -> sdCapture (SD card), record queue (diagnostics),
//                         peak, RMS
//   I2S in (right)     -> loopback queue (diagnostics)
#pragma once

#include <Arduino.h>
#include <Audio.h>

#include "master_bus.h"

constexpr int VOICE_COUNT = 8;
// Each voice holds up to 3 blocks during an update; 8 voices plus the mixers
// and record queues peak near 30.
constexpr int AUDIO_MEMORY_BLOCKS = 120;

// Output mixer inputs.
constexpr int MIX_SYNTH = 0;
constexpr int MIX_PLAYBACK = 1;
constexpr int MIX_TEST_SINE = 2;

// Single-producer, single-consumer sample FIFO between the audio interrupt
// and loop(). The size must be a power of two.
class AudioRingBuffer {
 public:
  AudioRingBuffer(int16_t *storage, uint32_t size) : data_(storage), mask_(size - 1) {}
  void reset() { head_ = tail_ = 0; }
  uint32_t available() const { return head_ - tail_; }
  uint32_t space() const { return mask_ + 1 - available(); }
  void push(const int16_t *samples, uint32_t count);  // caller checks space()
  void pop(int16_t *samples, uint32_t count);         // caller checks available()

 private:
  int16_t *data_;
  uint32_t mask_;
  volatile uint32_t head_ = 0;  // total samples written
  volatile uint32_t tail_ = 0;  // total samples read
};

// Copies its input into a ring buffer, from the audio interrupt, so slow SD
// card writes in loop() never hold audio blocks. Stops by itself after
// `limit` samples (0 = no limit).
//
// fromFirstSound (for resampling the synth, whose master bus sends nothing
// while silent): capture starts at the first nonzero sample, so the
// recording has no leading silence, and once started, blocks the input
// doesn't send are recorded as silence.
class AudioCaptureRing : public AudioStream {
 public:
  AudioCaptureRing() : AudioStream(1, inputQueue_) {}
  void start(AudioRingBuffer *ring, uint32_t limit, bool fromFirstSound = false);
  void stop() { active_ = false; }
  bool isActive() const { return active_; }
  uint32_t captured() const { return captured_; }
  uint32_t droppedBlocks() const { return dropped_; }
  void update() override;

 private:
  audio_block_t *inputQueue_[1];
  AudioRingBuffer *ring_ = nullptr;
  volatile bool active_ = false;
  volatile uint32_t captured_ = 0;
  volatile uint32_t limit_ = 0;
  volatile uint32_t dropped_ = 0;
  volatile bool waiting_ = false;  // fromFirstSound, before the first sound
  volatile bool fillGaps_ = false;
  void store(const int16_t *samples, uint32_t count);
};

// Plays samples that loop() streams into a ring buffer. Call finishInput()
// once the last samples are in; playback ends when the ring runs dry.
class AudioPlayRing : public AudioStream {
 public:
  AudioPlayRing() : AudioStream(0, nullptr) {}
  void start(AudioRingBuffer *ring);
  void stop() { playing_ = false; }
  void finishInput() { inputDone_ = true; }
  bool isPlaying() const { return playing_; }
  uint32_t position() const { return played_; }
  uint32_t underruns() const { return underruns_; }
  void update() override;

 private:
  AudioRingBuffer *ring_ = nullptr;
  volatile bool playing_ = false;
  volatile bool inputDone_ = false;
  volatile uint32_t played_ = 0;
  volatile uint32_t underruns_ = 0;
};

// Plays a recording from RAM as one period of a waveform, repeated at
// frequency(), with linear interpolation. Input 0 is exponential frequency
// modulation, like AudioSynthWaveformModulated. Transmits nothing at
// amplitude 0 or with no data.
class AudioSynthSample : public AudioStream {
 public:
  AudioSynthSample() : AudioStream(1, inputQueue_) {}
  void setData(const int16_t *data, uint32_t length);  // length 0 = no data
  void frequency(float hz);
  void amplitude(float level) { magnitude_ = constrain(level, -1.0f, 1.0f); }
  void offset(float level) { offset_ = constrain(level, -1.0f, 1.0f) * 32767.0f; }
  void frequencyModulation(float octaves) { octaves_ = constrain(octaves, 0.1f, 12.0f); }
  void phase(float degrees);  // jumps to this point of the recording
  void update() override;

 private:
  audio_block_t *inputQueue_[1];
  const int16_t *volatile data_ = nullptr;
  volatile uint32_t length_ = 0;
  volatile uint32_t phase_ = 0;  // 2^32 = one pass through the recording
  volatile float increment_ = 0.0f;
  volatile float magnitude_ = 0.0f;
  volatile float offset_ = 0.0f;
  volatile float octaves_ = 1.0f;
};

// Measures, for each note, the time from the firmware handling its note-on
// to the note's first sample reaching the DAC. It must be the first audio
// object constructed, so it runs at the start of every audio update: the
// update in which the note's envelope starts. At that moment it reads the I2S
// output's DMA position and block queue, which fix when that update's output
// block will play.
class AudioLatencyProbe : public AudioStream {
 public:
  struct Result {
    uint32_t waitUs;   // note-on to the start of the audio update that plays it
    uint32_t totalUs;  // note-on to its first sample entering the DAC
  };
  // Unconnected objects are skipped by the update cycle unless marked active.
  AudioLatencyProbe() : AudioStream(0, nullptr) { active = true; }
  // Call when a note-on takes effect. Notes before the next update share it.
  void markNoteOn();
  // True once per measured update, with its result.
  bool read(Result &result);
  // Late updates (the output's half-buffer changed before the update queued
  // its block: the output then plays half a block later until sound stops)
  // and the longest time from an update's start to queuing its block, since
  // the previous call.
  void takeDeadlineStats(uint16_t &late, uint16_t &maxUs);
  // The stereo frame of the DAC's half-buffer (0..31) at which the last
  // update started: the update has until frame 32 to queue its block.
  uint8_t startFrame() const { return startFrame_; }
  void update() override;

 private:
  friend class AudioDeadlineMonitor;
  uint32_t startCycles_ = 0;
  bool startHalf_ = false;  // which half of its buffer the DMA was sending
  volatile uint8_t startFrame_ = 0;
  volatile uint16_t late_ = 0;
  volatile uint32_t maxCycles_ = 0;
  volatile bool pending_ = false;
  volatile uint32_t noteCycles_ = 0;
  volatile bool ready_ = false;
  Result result_ = {};
};

// A per-voice state-variable filter in the zero-delay-feedback (TPT) form,
// for the low-pass, band-pass, high-pass, and 24 dB low-pass types. Input 0
// is audio; input 1, the filter envelope (-1..1), moves the cutoff by
// octaveControl() octaves. The cutoff is recomputed every 16 samples (0.36
// ms, finer than any envelope can move) instead of every sample as the
// library's filter does: about a third of the work, which keeps the audio
// update inside its deadline with all 8 voices filtered.
class AudioFilterVoice : public AudioStream {
 public:
  enum class Mode : uint8_t { LowPass, BandPass, HighPass, LowPass24 };
  AudioFilterVoice() : AudioStream(2, inputQueue_) {}
  void frequency(float hz) { baseHz_ = hz; }
  void octaveControl(float octaves) { octaves_ = octaves; }
  // q 0.7..5: on the second stage for LowPass24 (the first stays at 0.7).
  void setMode(Mode mode, float q);
  void update() override;

 private:
  audio_block_t *inputQueue_[2];
  volatile Mode mode_ = Mode::LowPass;
  volatile float baseHz_ = 1000.0f;
  volatile float octaves_ = 0.0f;
  volatile float k_ = 1.0f / 0.7f;  // 1/Q
  float ic1_[2] = {}, ic2_[2] = {};  // integrator states per stage
};

// Constructed right after the I2S output, so it runs as soon as the update
// has queued its block for the DAC: records whether that was in time.
class AudioDeadlineMonitor : public AudioStream {
 public:
  AudioDeadlineMonitor() : AudioStream(0, nullptr) { active = true; }
  void update() override;
};

// Passes a live input through with a gain and offset, standing in for an
// oscillator. Transmits nothing at amplitude 0.
class AudioLiveGain : public AudioStream {
 public:
  AudioLiveGain() : AudioStream(1, inputQueue_) {}
  void amplitude(float level) { magnitude_ = constrain(level, -1.0f, 1.0f); }
  void offset(float level) { offset_ = constrain(level, -1.0f, 1.0f) * 32767.0f; }
  void update() override;

 private:
  audio_block_t *inputQueue_[1];
  volatile float magnitude_ = 0.0f;
  volatile float offset_ = 0.0f;
};

// Live input levels: the mic is boosted because it records quietly; the
// analog input is scaled so +-3.3 V at the A0 network's input is full scale.
constexpr float MIC_GAIN = 8.0f;
// AudioInputAnalog gives 0.725 of full scale for +-3.3 V at the network
// input (+-1.1 V at the pin, 12-bit ADC, FIR passband gain 17.4 / 2^15).
constexpr float ANALOG_GAIN = 1.38f;

extern AudioLatencyProbe latencyProbe;
extern AudioInputAnalog analogInput;
extern AudioAmplifier micBoost;
extern AudioAmplifier analogLevel;
extern AudioAnalyzePeak analogPeak;
extern AudioSynthWaveformDc carrierShape;  // symmetry for every carrier
extern AudioSynthWaveform voiceFm[VOICE_COUNT];
extern AudioSynthWaveform voiceAm[VOICE_COUNT];
extern AudioSynthWaveformModulated voiceCarriers[VOICE_COUNT];
extern AudioEffectMultiply voiceAmMultiply[VOICE_COUNT];
// Recording oscillators that stand in for the carrier, FM, or AM oscillator
// when that column's type is Recording.
extern AudioSynthSample carrierSamples[VOICE_COUNT];
extern AudioSynthSample fmSamples[VOICE_COUNT];
extern AudioSynthSample amSamples[VOICE_COUNT];
// Rewired by the synth to pick between the oscillators above.
extern AudioConnection fmToCarrier[VOICE_COUNT];
extern AudioConnection carrierToMultiply[VOICE_COUNT];
extern AudioConnection amToMultiply[VOICE_COUNT];
// Live stages for the Microphone and Analog types, and their input wiring
// (rewired by the synth to micBoost or analogLevel).
extern AudioLiveGain liveCarriers[VOICE_COUNT];
extern AudioLiveGain liveFms[VOICE_COUNT];
extern AudioLiveGain liveAms[VOICE_COUNT];
extern AudioConnection liveCarrierInputs[VOICE_COUNT];
extern AudioConnection liveFmInputs[VOICE_COUNT];
extern AudioConnection liveAmInputs[VOICE_COUNT];
extern AudioEffectEnvelope voiceEnvelopes[VOICE_COUNT];
extern AudioSynthWaveformDc filterEnvelopeLevel;
extern AudioEffectEnvelope filterEnvelopes[VOICE_COUNT];
extern AudioFilterLadder voiceLadders[VOICE_COUNT];
extern AudioFilterVoice voiceFilters[VOICE_COUNT];
extern AudioConnection filterInputs[VOICE_COUNT];
extern AudioConnection envelopeInputs[VOICE_COUNT];
extern AudioMasterBus masterBus;
extern AudioPlayRing sdPlayback;
extern AudioCaptureRing sdCapture;
// Feeds sdCapture: the microphone, or the synth's mono output (resampling).
extern AudioConnection captureInput;
extern AudioSynthWaveformSine testSine;
extern AudioInputI2S microphoneInput;
extern AudioRecordQueue microphoneRecordQueue;
extern AudioRecordQueue loopbackRightQueue;
extern AudioAnalyzePeak microphonePeak;
extern AudioAnalyzeRMS microphoneRms;
extern AudioMixer4 outputMixerLeft;
extern AudioMixer4 outputMixerRight;

void audioSetup();

// Where in the DAC's half-buffer each audio update starts. The update runs
// when the I2S input's DMA wraps, so this is the input's phase against the
// output's, which otherwise falls wherever startup timing happens to put it
// (a code change elsewhere can move it a frame). Frame 17 leaves 15 frames
// (340 us) for the update to queue its block: about 80 us more than the
// fullest patch needs. A frame later would cut 23 us of key-to-sound delay
// but risk missing the deadline, which costs 725 us.
constexpr uint8_t UPDATE_START_FRAME = 17;
// Shifts the input's phase until updates start at UPDATE_START_FRAME, by
// moving the input DMA's place in its buffer. Takes about 20 ms; call once from setup(). Returns false if it
// didn't settle.
bool audioAlignUpdates();
