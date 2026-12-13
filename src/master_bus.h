// The synth's master bus: sums the 8 voices in floating point, then applies
// volume, an optional DC blocker, a bitcrusher, chorus, delay, reverb, and a
// limiter.
//
// Latency: each audio update must queue its block for the DAC within about
// 0.27 ms of starting (see AudioLatencyProbe), or the output falls half a
// block behind for as long as sound keeps playing. So:
//   - The bus runs in the same update as the voices: the dry note isn't delayed.
//   - The reverb, the heaviest effect, is a separate object constructed after
//     the I2S output: it computes once this update's block is already queued,
//     and its sound reaches the bus in the next update, 1.45 ms later (a
//     pre-delay far below what anyone can hear in a reverb).
//   - The limiter has no look-ahead (look-ahead would delay every note): its
//     gain drops at once on a peak that would exceed the ceiling and
//     recovers over 100 ms. Summing in float means chords never clip before it.
//   - Buffers are cleared from loop(), never inside an update.
#pragma once

#include <Arduino.h>
#include <Audio.h>

struct MasterSettings {
  float volume;     // 0..1, linear gain on the synth
  bool dcBlock;     // removes DC and anything below about 5 Hz
  bool limiter;     // off: peaks over full scale clip
  float ceilingDb;  // -24..0 dBFS: the limiter's maximum output
  bool chorusOn;
  float chorusRateHz;  // 0.05..5
  float chorusDepth;   // 0..1
  float chorusMix;     // 0..1 (1 = equal dry and chorus)
  bool delayOn;
  float delayMs;        // 10..1000; ping-pong at most 500
  float delayFeedback;  // 0..0.95: level of each echo relative to the one before
  float delayTone;      // 0..1: darker to brighter echoes
  float delayMix;       // 0..1: echo level
  bool delayPingPong;   // echoes alternate right and left
  bool reverbOn;
  float reverbSize;     // 0..1
  float reverbDamping;  // 0..1: how fast high frequencies die away
  float reverbMix;      // 0..1: reverb level
};

// The bitcrusher, the bus's first effect (before chorus, delay, and reverb,
// so their echoes are crushed too). It works one sample at a time: no delay.
struct CrusherSettings {
  bool on;
  float bits;    // 1..16: the sample's resolution; fractional values sweep smoothly
  float rateHz;  // 1000..44100: samples are held to this rate; 44100 = no reduction
  float drive;   // 0..1: 0..+24 dB before crushing; the crushed sound clips at full scale
  float mix;     // 0..1: 0 dry, 1 fully crushed
};

// Freeverb (8 parallel combs and 4 series all-passes per channel). Input 0:
// the bus's reverb send. Outputs 0 and 1: the wet left and right, wired back
// to the bus. Configured by the bus.
class AudioMasterReverb : public AudioStream {
 public:
  AudioMasterReverb() : AudioStream(1, inputQueue_) {}
  void update() override;

 private:
  friend class AudioMasterBus;
  void configure(const MasterSettings &settings, bool first);  // from loop()
  audio_block_t *inputQueue_[1];
  volatile bool on_ = false;
  bool idle_ = true;
  uint32_t silentSamples_ = 0;
  volatile uint32_t tailSamples_ = 0;
  float feedback_ = 0.84f, damp_ = 0.2f, wet_ = 0.5f;
  float combFilters_[16] = {};
  uint16_t combIndex_[16] = {};
  uint16_t allpassIndex_[8] = {};
};

class AudioMasterBus : public AudioStream {
 public:
  static constexpr int VOICE_INPUTS = 8;
  static constexpr int WET_LEFT = 8, WET_RIGHT = 9;  // from the reverb
  // Outputs: 0 left, 1 right, 2 mono (the average of both, for resampling),
  // 3 the reverb send.
  static constexpr int OUT_MONO = 2, OUT_REVERB_SEND = 3;
  AudioMasterBus() : AudioStream(10, inputQueue_) {}

  // Call from loop(), never from audio code: switching an effect on clears
  // its buffer here, while the audio update isn't using it.
  void configure(const MasterSettings &settings);
  void configureCrusher(const CrusherSettings &settings);
  // Silences chorus, delay, and reverb tails at once. Call from loop().
  void clearEffects();

  struct Meter {
    float busPeak;     // before the limiter, 1 = full scale (can exceed 1)
    float outputPeak;  // after it
    float reductionDb; // the limiter's largest gain reduction
  };
  // The maxima since the previous call.
  Meter takeMeter();

  void update() override;

 private:
  void processChorus(float *left, float *right);
  void processDelay(float *left, float *right);
  void processCrusher(float *mono);

  // Bitcrusher, computed by configureCrusher().
  volatile bool crushOn_ = false;
  float crushLevels_ = 32768.0f;  // quantizing steps per unit of full scale
  float crushStep_ = 1.0f;        // the hold's phase advance per sample, 0..1
  float crushDrive_ = 1.0f;
  float crushMix_ = 1.0f;
  float crushPhase_ = 1.0f;       // a new sample is taken when it reaches 1
  float crushHeld_ = 0.0f;

  audio_block_t *inputQueue_[10];
  MasterSettings settings_ = {};
  volatile bool configured_ = false;
  volatile bool paused_ = false;  // effects skipped while clearEffects() clears them
  bool sourcesIdle_ = true;       // no voices and no chorus/delay tail
  uint32_t silentSamples_ = 0;
  volatile uint32_t tailSamples_ = 0;

  float volume_ = 1.0f;  // ramped across each block so changes don't click
  float dcIn_ = 0.0f, dcOut_ = 0.0f;
  // Chorus LFO (a rotating phasor: cheaper than sinf per sample).
  float lfoSin_ = 0.0f, lfoCos_ = 1.0f, lfoStepSin_ = 0.0f, lfoStepCos_ = 1.0f;
  uint32_t chorusWrite_ = 0;
  uint32_t delayWrite_ = 0;
  float delaySamples_ = 0.0f;  // glides toward the target, so time changes don't click
  float delayTone_ = 0.0f;     // one-pole low-pass state in the feedback path
  float delayToneCoef_ = 1.0f;
  float limiterGain_ = 1.0f;
  float ceiling_ = 1.0f;
  volatile float busPeak_ = 0.0f, outputPeak_ = 0.0f, minGain_ = 1.0f;
};

extern AudioMasterReverb masterReverb;
