// Every Teensy Audio Library object and connection lives in audio_system.cpp,
// so they are constructed in one well-defined order.
//
//   live inputs: mic (I2S left) -> micBoost, A0 (ADC2) -> analogLevel; either
//                can feed a voice's live carrier, FM, or AM stage
//   per voice: FM modulator -> carrier (freq input), carrierShape -> carrier
//              (shape input), carrier x AM modulator -> envelope
//   voices[0..7] -> voice mixers ----+
//   sdPlayback (SD card) ------------+--> outputMixerLeft/Right -> I2S out
//   testSine (diagnostics only) -----+
//   I2S in (mic, left) -> sdCapture (SD card), record queue (diagnostics),
//                         peak, RMS
//   I2S in (right)     -> loopback queue (diagnostics)
#pragma once

#include <Arduino.h>
#include <Audio.h>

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
class AudioCaptureRing : public AudioStream {
 public:
  AudioCaptureRing() : AudioStream(1, inputQueue_) {}
  void start(AudioRingBuffer *ring, uint32_t limit);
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
  void update() override;

 private:
  volatile bool pending_ = false;
  volatile uint32_t noteCycles_ = 0;
  volatile bool ready_ = false;
  Result result_ = {};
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
extern AudioFilterStateVariable voiceFilters[VOICE_COUNT];
extern AudioFilterStateVariable voiceFilters2[VOICE_COUNT];
extern AudioConnection filterStages[VOICE_COUNT];
extern AudioConnection filterInputs[VOICE_COUNT];
extern AudioConnection envelopeInputs[VOICE_COUNT];
extern AudioMixer4 voiceMixerAll;
extern AudioPlayRing sdPlayback;
extern AudioCaptureRing sdCapture;
extern AudioSynthWaveformSine testSine;
extern AudioInputI2S microphoneInput;
extern AudioRecordQueue microphoneRecordQueue;
extern AudioRecordQueue loopbackRightQueue;
extern AudioAnalyzePeak microphonePeak;
extern AudioAnalyzeRMS microphoneRms;
extern AudioMixer4 outputMixerLeft;
extern AudioMixer4 outputMixerRight;

void audioSetup();
