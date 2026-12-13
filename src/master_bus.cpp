#include "master_bus.h"

#include <math.h>

namespace {

constexpr float SAMPLE_RATE = AUDIO_SAMPLE_RATE_EXACT;
constexpr int BLOCK = AUDIO_BLOCK_SAMPLES;
constexpr float FROM_INT16 = 1.0f / 32768.0f;

// The reverb send and return travel as int16 blocks at a quarter of the
// bus's scale, so levels up to 4x full scale (before the limiter) fit.
constexpr float SEND_SCALE = 0.25f;

// Chorus: two taps (left, right) swinging around 12 ms, 90 degrees apart.
constexpr uint32_t CHORUS_SIZE = 2048;  // 46 ms, a power of two
constexpr uint32_t CHORUS_MASK = CHORUS_SIZE - 1;
constexpr float CHORUS_BASE_MS = 12.0f;
constexpr float CHORUS_SWING_MS = 5.0f;

// Delay: one line of int16 storing +-2 full scale. Ping-pong reads two taps
// (T and 2T) from it, so its longest time is half the line.
constexpr uint32_t DELAY_SIZE = 44100;  // 1 s
constexpr float DELAY_SCALE = 16384.0f;
constexpr float DELAY_GLIDE = 0.0005f;  // per sample: about 45 ms to follow a new time

// Reverb: Freeverb, the right channel's lines 23 samples longer, stored as
// int16 at +-4 full scale.
constexpr uint16_t COMB_LENGTHS[8] = {1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617};
constexpr uint16_t ALLPASS_LENGTHS[4] = {556, 441, 341, 225};
constexpr uint16_t STEREO_SPREAD = 23;
constexpr uint32_t REVERB_SIZE = 2 * (11024 + 1563) + 12 * STEREO_SPREAD;
constexpr float REVERB_SCALE = 8192.0f;
constexpr float REVERB_INPUT_GAIN = 0.015f;
constexpr float REVERB_WET_GAIN = 2.0f;  // at mix 1; Freeverb's default wet is half that

constexpr float DC_POLE = 0.9993f;           // about 5 Hz
constexpr float LIMITER_RELEASE = 2.27e-4f;  // per sample: 100 ms time constant
constexpr float QUIET = 1.0e-4f;             // -80 dBFS
constexpr float MAX_TAIL_SAMPLES = 60.0f * 44100.0f;

float chorusLine[CHORUS_SIZE];
int16_t delayLine[DELAY_SIZE];
DMAMEM int16_t reverbStorage[REVERB_SIZE];  // RAM2: not zeroed at power-up
int16_t *combBuffers[16];
uint16_t combLengths[16];
int16_t *allpassBuffers[8];
uint16_t allpassLengths[8];

void layOutReverb() {
  int16_t *next = reverbStorage;
  for (int channel = 0; channel < 2; ++channel) {
    for (int i = 0; i < 8; ++i) {
      const int c = channel * 8 + i;
      combLengths[c] = COMB_LENGTHS[i] + channel * STEREO_SPREAD;
      combBuffers[c] = next;
      next += combLengths[c];
    }
    for (int i = 0; i < 4; ++i) {
      const int a = channel * 4 + i;
      allpassLengths[a] = ALLPASS_LENGTHS[i] + channel * STEREO_SPREAD;
      allpassBuffers[a] = next;
      next += allpassLengths[a];
    }
  }
}

inline int16_t saturate(float value) {
  if (value > 32767.0f) return 32767;
  if (value < -32768.0f) return -32768;
  return static_cast<int16_t>(value);
}

// Line value `delay` samples (at least 1) before `write`, interpolated.
inline float readChorus(uint32_t write, float delay) {
  const uint32_t whole = static_cast<uint32_t>(delay);
  const float fraction = delay - whole;
  const float a = chorusLine[(write - whole) & CHORUS_MASK];
  const float b = chorusLine[(write - whole - 1) & CHORUS_MASK];
  return a + (b - a) * fraction;
}

inline float readDelay(uint32_t write, float delay) {
  const uint32_t whole = static_cast<uint32_t>(delay);
  const float fraction = delay - whole;
  int32_t i = static_cast<int32_t>(write) - static_cast<int32_t>(whole);
  if (i < 0) i += DELAY_SIZE;
  const int32_t j = i == 0 ? DELAY_SIZE - 1 : i - 1;
  return (delayLine[i] + (delayLine[j] - delayLine[i]) * fraction) * (1.0f / DELAY_SCALE);
}

float maxDelaySamples(bool pingPong) {
  return (pingPong ? (DELAY_SIZE - 2) / 2 : DELAY_SIZE - 2) * 1.0f;
}

// How many echoes (or loops) until a feedback of `gain` falls below -80 dB.
float repeatsToSilence(float gain) {
  return gain < 0.001f ? 1.0f : 1.0f + logf(QUIET) / logf(gain);
}

uint32_t tailFrom(float samples) {
  return static_cast<uint32_t>(min(samples, MAX_TAIL_SAMPLES));
}

}  // namespace

// ------------------------------------------------------------- reverb -----

void AudioMasterReverb::configure(const MasterSettings &s, bool first) {
  const bool starting = s.reverbOn && (first || !on_);
  if (first) {
    layOutReverb();
  }
  if (first || starting) {
    memset(reverbStorage, 0, sizeof(reverbStorage));  // idle while off: safe to clear
  }
  const float feedback = 0.7f + 0.28f * s.reverbSize;
  const float tail = (COMB_LENGTHS[7] + STEREO_SPREAD) * repeatsToSilence(feedback) + 2 * BLOCK;
  AudioNoInterrupts();
  feedback_ = feedback;
  damp_ = 0.4f * s.reverbDamping;
  wet_ = s.reverbMix * REVERB_WET_GAIN;
  tailSamples_ = tailFrom(tail);
  if (starting) {
    memset(combFilters_, 0, sizeof(combFilters_));
    idle_ = true;
  }
  on_ = s.reverbOn;
  AudioInterrupts();
}

void AudioMasterReverb::update() {
  audio_block_t *send = receiveReadOnly(0);
  if (!on_) {
    if (send) release(send);
    idle_ = true;
    return;
  }
  if (send) {
    silentSamples_ = 0;
    idle_ = false;
  } else {
    if (idle_) return;  // rung out: no CPU until the next note
    silentSamples_ += BLOCK;
  }
  float input[BLOCK];
  constexpr float inputScale = FROM_INT16 / SEND_SCALE * REVERB_INPUT_GAIN;
  for (int n = 0; n < BLOCK; ++n) {
    input[n] = send ? send->data[n] * inputScale : 0.0f;
  }
  if (send) release(send);

  const float feedback = feedback_;
  const float damp = damp_;
  const float wet = wet_ * SEND_SCALE * 32767.0f;
  for (int channel = 0; channel < 2; ++channel) {
    float out[BLOCK] = {};
    // Parallel combs, each with a low-pass in its feedback.
    for (int i = 0; i < 8; ++i) {
      const int c = channel * 8 + i;
      int16_t *buffer = combBuffers[c];
      const uint16_t length = combLengths[c];
      uint16_t index = combIndex_[c];
      float filter = combFilters_[c];
      for (int n = 0; n < BLOCK; ++n) {
        const float y = buffer[index] * (1.0f / REVERB_SCALE);
        filter = y * (1.0f - damp) + filter * damp;
        buffer[index] = saturate((input[n] + filter * feedback) * REVERB_SCALE);
        if (++index >= length) index = 0;
        out[n] += y;
      }
      combIndex_[c] = index;
      combFilters_[c] = filter;
    }
    // Series all-passes diffuse the echoes.
    for (int i = 0; i < 4; ++i) {
      const int a = channel * 4 + i;
      int16_t *buffer = allpassBuffers[a];
      const uint16_t length = allpassLengths[a];
      uint16_t index = allpassIndex_[a];
      for (int n = 0; n < BLOCK; ++n) {
        const float delayed = buffer[index] * (1.0f / REVERB_SCALE);
        buffer[index] = saturate((out[n] + delayed * 0.5f) * REVERB_SCALE);
        out[n] = delayed - out[n];
        if (++index >= length) index = 0;
      }
      allpassIndex_[a] = index;
    }
    audio_block_t *block = allocate();
    if (block) {
      for (int n = 0; n < BLOCK; ++n) {
        block->data[n] = saturate(out[n] * wet);
      }
      transmit(block, channel);
      release(block);
    }
  }
  if (!send && silentSamples_ >= tailSamples_) {
    idle_ = true;
  }
}

// ---------------------------------------------------------------- bus -----

void AudioMasterBus::clearEffects() {
  // Pause the effects, clear their buffers with audio running (the update
  // skips them meanwhile), then resume: no update is ever held up.
  AudioNoInterrupts();
  paused_ = true;
  masterReverb.on_ = false;
  AudioInterrupts();
  memset(chorusLine, 0, sizeof(chorusLine));
  memset(delayLine, 0, sizeof(delayLine));
  memset(reverbStorage, 0, sizeof(reverbStorage));
  AudioNoInterrupts();
  memset(masterReverb.combFilters_, 0, sizeof(masterReverb.combFilters_));
  masterReverb.idle_ = true;
  masterReverb.on_ = settings_.reverbOn;
  delayTone_ = 0.0f;
  silentSamples_ = tailSamples_;  // nothing left to ring out
  paused_ = false;
  AudioInterrupts();
}

void AudioMasterBus::configure(const MasterSettings &s) {
  const bool first = !configured_;
  masterReverb.configure(s, first);
  // An effect being switched on starts from silence. Its buffer is idle
  // while it's off, so it can be cleared here with audio running.
  if (s.chorusOn && (first || !settings_.chorusOn)) {
    memset(chorusLine, 0, sizeof(chorusLine));
  }
  const bool delayStarting = s.delayOn && (first || !settings_.delayOn);
  if (delayStarting) {
    memset(delayLine, 0, sizeof(delayLine));
  }
  // Everything the update reads is computed here, outside the audio interrupt.
  const float rate = 2.0f * PI * s.chorusRateHz / SAMPLE_RATE;
  const float toneHz = 500.0f * powf(2.0f, s.delayTone * 5.3f);  // 500 Hz .. 20 kHz
  const float toneCoef = 1.0f - expf(-2.0f * PI * toneHz / SAMPLE_RATE);
  float tail = 2.0f * BLOCK;
  if (s.chorusOn) {
    tail += CHORUS_SIZE;
  }
  if (s.delayOn) {
    const float delay = min(s.delayMs * SAMPLE_RATE / 1000.0f, maxDelaySamples(s.delayPingPong));
    tail += delay * repeatsToSilence(s.delayFeedback);
  }

  AudioNoInterrupts();
  settings_ = s;
  lfoStepSin_ = sinf(rate);
  lfoStepCos_ = cosf(rate);
  delayToneCoef_ = toneCoef;
  ceiling_ = powf(10.0f, s.ceilingDb / 20.0f);
  tailSamples_ = tailFrom(tail);
  if (delayStarting) {
    delaySamples_ = constrain(s.delayMs * SAMPLE_RATE / 1000.0f, 1.0f,
                              maxDelaySamples(s.delayPingPong));
    delayTone_ = 0.0f;
  }
  if (first) {
    volume_ = s.volume;
    configured_ = true;
  }
  AudioInterrupts();
}

void AudioMasterBus::configureCrusher(const CrusherSettings &c) {
  const float levels = powf(2.0f, constrain(c.bits, 1.0f, 16.0f) - 1.0f);
  const float step = constrain(c.rateHz / SAMPLE_RATE, 0.0f, 1.0f);
  const float drive = powf(10.0f, constrain(c.drive, 0.0f, 1.0f) * 24.0f / 20.0f);
  AudioNoInterrupts();
  if (c.on && !crushOn_) {
    crushPhase_ = 1.0f;  // take the very next sample: nothing is delayed
    crushHeld_ = 0.0f;
  }
  crushLevels_ = levels;
  crushStep_ = step;
  crushDrive_ = drive;
  crushMix_ = constrain(c.mix, 0.0f, 1.0f);
  crushOn_ = c.on;
  AudioInterrupts();
}

AudioMasterBus::Meter AudioMasterBus::takeMeter() {
  AudioNoInterrupts();
  const Meter meter = {busPeak_, outputPeak_, -20.0f * log10f(max(minGain_, 1.0e-6f))};
  busPeak_ = 0.0f;
  outputPeak_ = 0.0f;
  minGain_ = 1.0f;
  AudioInterrupts();
  return meter;
}

void AudioMasterBus::processChorus(float *left, float *right) {
  const float mix = settings_.chorusMix;
  const float base = CHORUS_BASE_MS * SAMPLE_RATE / 1000.0f;
  const float swing = settings_.chorusDepth * CHORUS_SWING_MS * SAMPLE_RATE / 1000.0f;
  float s = lfoSin_, c = lfoCos_;
  uint32_t write = chorusWrite_;
  for (int n = 0; n < BLOCK; ++n) {
    const float dry = left[n];  // still mono here
    chorusLine[write & CHORUS_MASK] = dry;
    const float wetLeft = readChorus(write, base + swing * s);
    const float wetRight = readChorus(write, base + swing * c);
    left[n] = dry * (1.0f - 0.5f * mix) + wetLeft * 0.5f * mix;
    right[n] = dry * (1.0f - 0.5f * mix) + wetRight * 0.5f * mix;
    const float nextS = s * lfoStepCos_ + c * lfoStepSin_;
    c = c * lfoStepCos_ - s * lfoStepSin_;
    s = nextS;
    ++write;
  }
  // Keep the phasor on the unit circle despite rounding.
  const float norm = 1.0f / sqrtf(s * s + c * c);
  lfoSin_ = s * norm;
  lfoCos_ = c * norm;
  chorusWrite_ = write;
}

// Sample-and-hold at the reduced rate, then rounding to fewer levels.
// Rounding to the nearest level (0 is one) keeps silence silent at any depth.
// Holding takes a new sample when a phase passes 1, so fractional rates
// change the sound smoothly rather than in steps of whole samples.
void AudioMasterBus::processCrusher(float *mono) {
  const float levels = crushLevels_;
  const float toLevel = 1.0f / levels;
  const float step = crushStep_;
  const float drive = crushDrive_;
  const float mix = crushMix_;
  float phase = crushPhase_;
  float held = crushHeld_;
  for (int n = 0; n < BLOCK; ++n) {
    const float dry = mono[n];
    phase += step;
    if (phase >= 1.0f) {
      phase -= 1.0f;
      const float driven = constrain(dry * drive, -1.0f, 1.0f);
      held = roundf(driven * levels) * toLevel;
    }
    mono[n] = dry + mix * (held - dry);
  }
  crushPhase_ = phase;
  crushHeld_ = held;
}

void AudioMasterBus::processDelay(float *left, float *right) {
  const bool pingPong = settings_.delayPingPong;
  const float target =
      constrain(settings_.delayMs * SAMPLE_RATE / 1000.0f, 1.0f, maxDelaySamples(pingPong));
  const float f = settings_.delayFeedback;
  // Ping-pong feeds back from the 2T tap, so per pass it needs f squared;
  // scaling the left (2T) echoes by f makes every echo f times the previous.
  const float feed = pingPong ? f * f : f;
  const float mix = settings_.delayMix;
  const float coef = delayToneCoef_;
  float delay = delaySamples_;
  float tone = delayTone_;
  uint32_t write = delayWrite_;
  for (int n = 0; n < BLOCK; ++n) {
    delay += (target - delay) * DELAY_GLIDE;
    const float input = 0.5f * (left[n] + right[n]);
    float wetLeft, wetRight, back;
    if (pingPong) {
      wetRight = readDelay(write, delay);
      back = readDelay(write, 2.0f * delay);
      wetLeft = f * back;
    } else {
      back = readDelay(write, delay);
      wetLeft = wetRight = back;
    }
    tone += coef * (back - tone);
    delayLine[write] = saturate((input + feed * tone) * DELAY_SCALE);
    if (++write >= DELAY_SIZE) write = 0;
    left[n] += mix * wetLeft;
    right[n] += mix * wetRight;
  }
  delaySamples_ = delay;
  delayTone_ = tone;
  delayWrite_ = write;
}

void AudioMasterBus::update() {
  float left[BLOCK];
  float right[BLOCK];
  bool voices = false;
  for (int i = 0; i < VOICE_INPUTS; ++i) {
    audio_block_t *block = receiveReadOnly(i);
    if (block == nullptr) {
      continue;
    }
    if (!voices) {
      memset(left, 0, sizeof(left));
      voices = true;
    }
    for (int n = 0; n < BLOCK; ++n) {
      left[n] += block->data[n];
    }
    release(block);
  }
  audio_block_t *wetLeft = receiveReadOnly(WET_LEFT);
  audio_block_t *wetRight = receiveReadOnly(WET_RIGHT);
  const float target = settings_.volume;
  if (!configured_ || (!voices && sourcesIdle_ && !wetLeft && !wetRight)) {
    // Nothing playing and every tail has died away: transmit nothing.
    if (wetLeft) release(wetLeft);
    if (wetRight) release(wetRight);
    volume_ = target;
    limiterGain_ = 1.0f;
    return;
  }

  if (voices) {
    silentSamples_ = 0;
    sourcesIdle_ = false;
  }
  if (sourcesIdle_) {
    memset(left, 0, sizeof(left));
    memset(right, 0, sizeof(right));
    volume_ = target;
  } else {
    if (!voices) {
      memset(left, 0, sizeof(left));
      silentSamples_ += BLOCK;
    }
    // Scale to full scale = 1 and apply the volume, ramped across the block.
    const float step = (target - volume_) / BLOCK;
    for (int n = 0; n < BLOCK; ++n) {
      left[n] *= (volume_ + step * (n + 1)) * FROM_INT16;
    }
    volume_ = target;

    if (settings_.dcBlock) {
      float in = dcIn_, out = dcOut_;
      for (int n = 0; n < BLOCK; ++n) {
        out = left[n] - in + DC_POLE * out;
        in = left[n];
        left[n] = out;
      }
      dcIn_ = in;
      dcOut_ = out;
    }
    if (crushOn_) {
      processCrusher(left);  // no buffer: unaffected by clearEffects()
    }
    const bool effects = !paused_;
    if (effects && settings_.chorusOn) {
      processChorus(left, right);
    } else {
      memcpy(right, left, sizeof(right));
    }
    if (effects && settings_.delayOn) {
      processDelay(left, right);
    }
    float peak = 0.0f;
    audio_block_t *send = effects && settings_.reverbOn ? allocate() : nullptr;
    for (int n = 0; n < BLOCK; ++n) {
      const float mono = 0.5f * (left[n] + right[n]);
      peak = max(peak, max(fabsf(left[n]), fabsf(right[n])));
      if (send) send->data[n] = saturate(mono * SEND_SCALE * 32767.0f);
    }
    if (send) {
      transmit(send, OUT_REVERB_SEND);
      release(send);
    }
    if (!voices && silentSamples_ >= tailSamples_ && peak < QUIET) {
      sourcesIdle_ = true;  // the reverb, if on, rings out by itself
      dcIn_ = dcOut_ = 0.0f;
    }
  }

  // The reverb's sound, computed after the previous update's output was queued.
  constexpr float wetScale = FROM_INT16 / SEND_SCALE;
  if (wetLeft) {
    for (int n = 0; n < BLOCK; ++n) left[n] += wetLeft->data[n] * wetScale;
    release(wetLeft);
  }
  if (wetRight) {
    for (int n = 0; n < BLOCK; ++n) right[n] += wetRight->data[n] * wetScale;
    release(wetRight);
  }

  audio_block_t *outLeft = allocate();
  audio_block_t *outRight = allocate();
  audio_block_t *outMono = allocate();
  float busPeak = 0.0f, outputPeak = 0.0f, minGain = 1.0f;
  const bool limit = settings_.limiter;
  const float ceiling = ceiling_;
  float gain = limiterGain_;
  for (int n = 0; n < BLOCK; ++n) {
    float l = left[n], r = right[n];
    const float peak = max(fabsf(l), fabsf(r));
    busPeak = max(busPeak, peak);
    if (limit) {
      gain += (1.0f - gain) * LIMITER_RELEASE;
      if (peak * gain > ceiling) {
        gain = ceiling / peak;  // no look-ahead: reduce at once
      }
      minGain = min(minGain, gain);
      l *= gain;
      r *= gain;
    }
    l = constrain(l, -1.0f, 1.0f);
    r = constrain(r, -1.0f, 1.0f);
    outputPeak = max(outputPeak, max(fabsf(l), fabsf(r)));
    if (outLeft) outLeft->data[n] = saturate(l * 32767.0f);
    if (outRight) outRight->data[n] = saturate(r * 32767.0f);
    if (outMono) outMono->data[n] = saturate(0.5f * (l + r) * 32767.0f);
  }
  limiterGain_ = limit ? gain : 1.0f;
  if (busPeak > busPeak_) busPeak_ = busPeak;
  if (outputPeak > outputPeak_) outputPeak_ = outputPeak;
  if (minGain < minGain_) minGain_ = minGain;

  audio_block_t *outputs[3] = {outLeft, outRight, outMono};
  for (int i = 0; i < 3; ++i) {
    if (outputs[i]) {
      transmit(outputs[i], i);
      release(outputs[i]);
    }
  }
}
