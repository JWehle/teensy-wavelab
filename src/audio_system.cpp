#include "audio_system.h"

void AudioRingBuffer::push(const int16_t *samples, uint32_t count) {
  uint32_t head = head_;
  for (uint32_t i = 0; i < count; ++i) {
    data_[(head + i) & mask_] = samples[i];
  }
  asm volatile("" ::: "memory");  // samples land before the index moves
  head_ = head + count;
}

void AudioRingBuffer::pop(int16_t *samples, uint32_t count) {
  uint32_t tail = tail_;
  for (uint32_t i = 0; i < count; ++i) {
    samples[i] = data_[(tail + i) & mask_];
  }
  asm volatile("" ::: "memory");
  tail_ = tail + count;
}

void AudioSynthSample::setData(const int16_t *data, uint32_t length) {
  AudioNoInterrupts();
  data_ = data;
  length_ = data ? length : 0;
  AudioInterrupts();
}

void AudioSynthSample::frequency(float hz) {
  // Keep below half the sample rate's worth of phase per sample.
  const float increment = hz / AUDIO_SAMPLE_RATE_EXACT * 4294967296.0f;
  increment_ = constrain(increment, 0.0f, 2147483647.0f);
}

void AudioSynthSample::phase(float degrees) {
  phase_ = static_cast<uint32_t>(fmodf(degrees, 360.0f) / 360.0f * 4294967295.0f);
}

void AudioSynthSample::update() {
  audio_block_t *modulation = receiveReadOnly(0);
  const int16_t *data = data_;
  const uint32_t length = length_;
  if (magnitude_ == 0.0f || data == nullptr || length < 2) {
    if (modulation) {
      release(modulation);
    }
    return;
  }
  audio_block_t *block = allocate();
  if (block == nullptr) {
    if (modulation) {
      release(modulation);
    }
    return;
  }
  const float base = increment_;
  const float octavesPerUnit = octaves_ / 32768.0f;
  const float magnitude = magnitude_;
  const float offset = offset_;
  uint32_t phase = phase_;
  for (int i = 0; i < AUDIO_BLOCK_SAMPLES; ++i) {
    // Position in the recording: integer index plus a 0..1 fraction.
    const uint64_t position = static_cast<uint64_t>(phase) * length;
    const uint32_t index = static_cast<uint32_t>(position >> 32);
    const float fraction = static_cast<uint32_t>(position) * (1.0f / 4294967296.0f);
    const float a = data[index];
    const float b = data[index + 1 < length ? index + 1 : 0];
    const float value = (a + (b - a) * fraction) * magnitude + offset;
    block->data[i] = static_cast<int16_t>(constrain(value, -32767.0f, 32767.0f));

    float increment = base;
    if (modulation) {
      increment = min(base * exp2f(modulation->data[i] * octavesPerUnit), 2147483647.0f);
    }
    phase += static_cast<uint32_t>(increment);
  }
  phase_ = phase;
  transmit(block);
  release(block);
  if (modulation) {
    release(modulation);
  }
}

namespace {

// The I2S output's queue state is private; explicit template instantiation
// may name private members, which lets the probe read them without changing
// the library.
template <typename Tag, typename Tag::type Member>
struct PrivateAccess {
  friend typename Tag::type get(Tag) { return Member; }
};
struct SecondBlockTag {
  using type = audio_block_t **;
  friend type get(SecondBlockTag);
};
struct OffsetTag {
  using type = uint16_t *;
  friend type get(OffsetTag);
};
template struct PrivateAccess<SecondBlockTag, &AudioOutputI2S::block_left_2nd>;
template struct PrivateAccess<OffsetTag, &AudioOutputI2S::block_left_offset>;

// The protected parts, through a derived class.
struct OutputI2SAccess : AudioOutputI2S {
  // 16-bit samples left in the DMA's pass over its buffer of
  // AUDIO_BLOCK_SAMPLES stereo frames.
  static uint32_t samplesLeft() { return dma.TCD->CITER_ELINKNO; }
  static bool haveFirstBlock() { return block_left_1st != nullptr; }
};

struct InputI2SAccess : AudioInputI2S {
  static DMAChannel &channel() { return dma; }
};

}  // namespace

void AudioLatencyProbe::markNoteOn() {
  if (!pending_) {
    noteCycles_ = ARM_DWT_CYCCNT;  // the earliest note waiting for this update
    pending_ = true;
  }
}

bool AudioLatencyProbe::read(Result &result) {
  if (!ready_) {
    return false;
  }
  AudioNoInterrupts();
  result = result_;
  ready_ = false;
  AudioInterrupts();
  return true;
}

void AudioLatencyProbe::takeDeadlineStats(uint16_t &late, uint16_t &maxUs) {
  AudioNoInterrupts();
  late = late_;
  maxUs = static_cast<uint16_t>(min(maxCycles_ / (F_CPU_ACTUAL / 1000000), 65535UL));
  late_ = 0;
  maxCycles_ = 0;
  AudioInterrupts();
}

void AudioDeadlineMonitor::update() {
  AudioLatencyProbe &probe = latencyProbe;
  const uint32_t cycles = ARM_DWT_CYCCNT - probe.startCycles_;
  if (cycles > probe.maxCycles_) {
    probe.maxCycles_ = cycles;
  }
  // The half-buffer the DMA sends ended before the block was queued: the
  // output played silence there and is now half a block behind.
  const bool half = OutputI2SAccess::samplesLeft() <= AUDIO_BLOCK_SAMPLES;
  if (half != probe.startHalf_ && probe.late_ < 65535) {
    probe.late_ = probe.late_ + 1;
  }
}

void AudioLatencyProbe::update() {
  startCycles_ = ARM_DWT_CYCCNT;
  const uint32_t left = OutputI2SAccess::samplesLeft();
  startHalf_ = left <= AUDIO_BLOCK_SAMPLES;
  startFrame_ = (AUDIO_BLOCK_SAMPLES - min(left / 2, static_cast<uint32_t>(AUDIO_BLOCK_SAMPLES))) %
                (AUDIO_BLOCK_SAMPLES / 2);
  if (!pending_) {
    return;
  }
  constexpr uint32_t HALF = AUDIO_BLOCK_SAMPLES / 2;
  __disable_irq();  // read the DMA and the queue at one instant
  const uint32_t now = ARM_DWT_CYCCNT;
  const uint32_t samplesLeft = OutputI2SAccess::samplesLeft();
  const bool first = OutputI2SAccess::haveFirstBlock();
  const bool second = *get(SecondBlockTag()) != nullptr;
  const uint32_t offset = *get(OffsetTag());
  __enable_irq();

  // Frames until this update's block starts playing: the rest of the half
  // the DMA is sending, the other half (already filled), then the blocks
  // queued ahead of it. With two queued, the output drops the oldest.
  const uint32_t position = AUDIO_BLOCK_SAMPLES - min(samplesLeft / 2, static_cast<uint32_t>(AUDIO_BLOCK_SAMPLES));
  uint32_t frames = HALF - position % HALF + HALF;
  if (first && second) {
    frames += AUDIO_BLOCK_SAMPLES;
  } else if (first) {
    frames += AUDIO_BLOCK_SAMPLES - offset;
  }
  const float cyclesPerUs = F_CPU_ACTUAL / 1e6f;
  const uint32_t waitUs = static_cast<uint32_t>((now - noteCycles_) / cyclesPerUs);
  result_ = {waitUs, waitUs + static_cast<uint32_t>(frames * 1e6f / AUDIO_SAMPLE_RATE_EXACT)};
  ready_ = true;
  pending_ = false;
}

namespace {

// 2^x for |x| < 100, within 0.002 %: newlib's exp2f is several times slower.
inline float fastExp2(float x) {
  const float whole = floorf(x);
  const float f = x - whole;
  const float p =
      1.0f + f * (0.693147f + f * (0.240227f + f * (0.0555041f + f * (0.00961813f +
                                                                     f * 0.00133336f))));
  union {
    float value;
    int32_t bits;
  } scale = {};
  scale.bits = (static_cast<int32_t>(whole) + 127) << 23;
  return p * scale.value;
}

// tan(x) for 0 <= x <= 1.42 (a cutoff up to 0.45 of the sample rate), within
// 0.01 % (Pade approximant): newlib's tanf is several times slower.
inline float fastTan(float x) {
  const float x2 = x * x;
  return x * (945.0f - 105.0f * x2 + x2 * x2) / (945.0f - 420.0f * x2 + 15.0f * x2 * x2);
}

}  // namespace

void AudioFilterVoice::setMode(Mode mode, float q) {
  AudioNoInterrupts();
  if (mode != mode_) {
    memset(ic1_, 0, sizeof(ic1_));
    memset(ic2_, 0, sizeof(ic2_));
  }
  mode_ = mode;
  k_ = 1.0f / q;
  AudioInterrupts();
}

void AudioFilterVoice::update() {
  audio_block_t *input = receiveReadOnly(0);
  audio_block_t *control = receiveReadOnly(1);
  audio_block_t *output = input ? allocate() : nullptr;
  if (output == nullptr) {
    if (input) release(input);
    if (control) release(control);
    return;
  }
  constexpr int STEP = 16;
  constexpr float FROM_INT16 = 1.0f / 32768.0f;
  constexpr float MAX_HZ = 0.45f * AUDIO_SAMPLE_RATE_EXACT;
  const Mode mode = mode_;
  const float lastK = k_;
  const float firstK = 1.0f / 0.7f;
  const float base = baseHz_;
  const float octaves = octaves_;
  // Integrator states in registers; one tight loop per mode.
  float s1a = ic1_[0], s2a = ic2_[0], s1b = ic1_[1], s2b = ic2_[1];
  const int16_t *in = input->data;
  int16_t *out = output->data;
  for (int start = 0; start < AUDIO_BLOCK_SAMPLES; start += STEP) {
    const float level = control ? control->data[start + STEP / 2] * FROM_INT16 : 0.0f;
    const float hz = constrain(base * fastExp2(level * octaves), 20.0f, MAX_HZ);
    const float g = fastTan(PI * hz / AUDIO_SAMPLE_RATE_EXACT);
    const float a1 = 1.0f / (1.0f + g * (g + lastK));
    const float a2 = g * a1;
    const float a3 = g * a2;
    const int end = start + STEP;
// One state-variable stage on x: band v1, low v2 (Zavalishin's TPT form).
#define SVF_STAGE(x, s1, s2, A1, A2, A3)            \
  const float v3##s1 = (x) - s2;                     \
  const float v1##s1 = A1 * s1 + A2 * v3##s1;        \
  const float v2##s1 = s2 + A2 * s1 + A3 * v3##s1;   \
  s1 = 2.0f * v1##s1 - s1;                           \
  s2 = 2.0f * v2##s1 - s2;
#define SVF_OUT(n, y) out[n] = __SSAT(static_cast<int32_t>((y) * 32768.0f), 16)
    switch (mode) {
      case Mode::LowPass:
        for (int n = start; n < end; ++n) {
          SVF_STAGE(in[n] * FROM_INT16, s1a, s2a, a1, a2, a3)
          SVF_OUT(n, v2s1a);
        }
        break;
      case Mode::BandPass:
        for (int n = start; n < end; ++n) {
          SVF_STAGE(in[n] * FROM_INT16, s1a, s2a, a1, a2, a3)
          SVF_OUT(n, v1s1a);
        }
        break;
      case Mode::HighPass:
        for (int n = start; n < end; ++n) {
          const float x = in[n] * FROM_INT16;
          SVF_STAGE(x, s1a, s2a, a1, a2, a3)
          SVF_OUT(n, x - lastK * v1s1a - v2s1a);
        }
        break;
      case Mode::LowPass24: {
        // First stage near flat (Q 0.7); the resonance is on the second.
        const float b1 = 1.0f / (1.0f + g * (g + firstK));
        const float b2 = g * b1;
        const float b3 = g * b2;
        for (int n = start; n < end; ++n) {
          SVF_STAGE(in[n] * FROM_INT16, s1a, s2a, b1, b2, b3)
          SVF_STAGE(v2s1a, s1b, s2b, a1, a2, a3)
          SVF_OUT(n, v2s1b);
        }
        break;
      }
    }
#undef SVF_STAGE
#undef SVF_OUT
  }
  // No denormals as the states decay.
  ic1_[0] = fabsf(s1a) < 1e-20f ? 0.0f : s1a;
  ic2_[0] = fabsf(s2a) < 1e-20f ? 0.0f : s2a;
  ic1_[1] = fabsf(s1b) < 1e-20f ? 0.0f : s1b;
  ic2_[1] = fabsf(s2b) < 1e-20f ? 0.0f : s2b;
  transmit(output);
  release(output);
  release(input);
  if (control) release(control);
}

void AudioLiveGain::update() {
  audio_block_t *input = receiveReadOnly(0);
  const float magnitude = magnitude_;
  if (magnitude == 0.0f) {
    if (input) {
      release(input);
    }
    return;
  }
  audio_block_t *block = allocate();
  if (block == nullptr) {
    if (input) {
      release(input);
    }
    return;
  }
  const float offset = offset_;
  for (int i = 0; i < AUDIO_BLOCK_SAMPLES; ++i) {
    const float value = (input ? input->data[i] * magnitude : 0.0f) + offset;
    block->data[i] = static_cast<int16_t>(constrain(value, -32767.0f, 32767.0f));
  }
  transmit(block);
  release(block);
  if (input) {
    release(input);
  }
}

void AudioCaptureRing::start(AudioRingBuffer *ring, uint32_t limit, bool fromFirstSound) {
  AudioNoInterrupts();
  ring_ = ring;
  captured_ = 0;
  dropped_ = 0;
  limit_ = limit;
  waiting_ = fromFirstSound;
  fillGaps_ = fromFirstSound;
  active_ = true;
  AudioInterrupts();
}

void AudioCaptureRing::store(const int16_t *samples, uint32_t count) {
  if (limit_ > 0) {
    count = min(count, limit_ - captured_);
  }
  if (ring_->space() >= count) {
    ring_->push(samples, count);
    captured_ = captured_ + count;
  } else {
    dropped_ = dropped_ + 1;  // loop() fell more than a ring behind
  }
  if (limit_ > 0 && captured_ >= limit_) {
    active_ = false;
  }
}

void AudioCaptureRing::update() {
  static const int16_t silence[AUDIO_BLOCK_SAMPLES] = {};
  audio_block_t *block = receiveReadOnly(0);
  if (!active_) {
    if (block) {
      release(block);
    }
    return;
  }
  if (block == nullptr) {
    if (fillGaps_ && !waiting_) {
      store(silence, AUDIO_BLOCK_SAMPLES);
    }
    return;
  }
  uint32_t start = 0;
  if (waiting_) {
    while (start < AUDIO_BLOCK_SAMPLES && block->data[start] == 0) {
      ++start;
    }
    waiting_ = start == AUDIO_BLOCK_SAMPLES;
  }
  if (start < AUDIO_BLOCK_SAMPLES) {
    store(block->data + start, AUDIO_BLOCK_SAMPLES - start);
  }
  release(block);
}

void AudioPlayRing::start(AudioRingBuffer *ring) {
  AudioNoInterrupts();
  ring_ = ring;
  played_ = 0;
  underruns_ = 0;
  inputDone_ = false;
  playing_ = true;
  AudioInterrupts();
}

void AudioPlayRing::update() {
  if (!playing_) {
    return;
  }
  audio_block_t *block = allocate();
  if (block == nullptr) {
    return;
  }
  const uint32_t count = min(ring_->available(), static_cast<uint32_t>(AUDIO_BLOCK_SAMPLES));
  ring_->pop(block->data, count);
  for (uint32_t i = count; i < AUDIO_BLOCK_SAMPLES; ++i) {
    block->data[i] = 0;
  }
  played_ = played_ + count;
  if (count < AUDIO_BLOCK_SAMPLES) {
    if (inputDone_) {
      playing_ = false;
    } else {
      underruns_ = underruns_ + 1;  // the SD card fell behind
    }
  }
  transmit(block);
  release(block);
}

// The latency probe must run first in every update (see AudioLatencyProbe).
AudioLatencyProbe latencyProbe;
// Sources first, so each update cycle processes them before the mixers.
AudioInputI2S microphoneInput;
AudioInputAnalog analogInput(A0);  // pin 14
AudioAmplifier micBoost;
AudioAmplifier analogLevel;
AudioSynthWaveformDc carrierShape;
AudioSynthWaveform voiceFm[VOICE_COUNT];
AudioSynthSample fmSamples[VOICE_COUNT];
AudioSynthWaveform voiceAm[VOICE_COUNT];
AudioSynthSample amSamples[VOICE_COUNT];
AudioSynthWaveformModulated voiceCarriers[VOICE_COUNT];
AudioSynthSample carrierSamples[VOICE_COUNT];
AudioLiveGain liveCarriers[VOICE_COUNT];
AudioLiveGain liveFms[VOICE_COUNT];
AudioLiveGain liveAms[VOICE_COUNT];
AudioEffectMultiply voiceAmMultiply[VOICE_COUNT];
// Filter envelopes: a DC level (+1 or -1, the envelope amount's sign) shaped
// per voice, driving the filters' frequency-control inputs.
AudioSynthWaveformDc filterEnvelopeLevel;
AudioEffectEnvelope filterEnvelopes[VOICE_COUNT];
AudioFilterLadder voiceLadders[VOICE_COUNT];
AudioFilterVoice voiceFilters[VOICE_COUNT];
AudioEffectEnvelope voiceEnvelopes[VOICE_COUNT];
AudioMasterBus masterBus;  // after the voices: same update, no added latency
AudioPlayRing sdPlayback;
AudioSynthWaveformSine testSine;
AudioMixer4 outputMixerLeft;
AudioMixer4 outputMixerRight;
AudioOutputI2S i2sOutput;
// After the output: they don't hold up the block the output just queued.
AudioDeadlineMonitor deadlineMonitor;
AudioMasterReverb masterReverb;  // its sound reaches the bus one update later
// Nothing here feeds the output: recording and level meters.
AudioCaptureRing sdCapture;
AudioRecordQueue microphoneRecordQueue;
AudioRecordQueue loopbackRightQueue;
AudioAnalyzePeak microphonePeak;
AudioAnalyzeRMS microphoneRms;
AudioAnalyzePeak analogPeak;

// Per-voice wiring is made in audioSetup().
AudioConnection fmToCarrier[VOICE_COUNT];
AudioConnection shapeToCarrier[VOICE_COUNT];
AudioConnection carrierToMultiply[VOICE_COUNT];
AudioConnection amToMultiply[VOICE_COUNT];
AudioConnection filterInputs[VOICE_COUNT];   // AM stage -> the filter in use
AudioConnection envelopeInputs[VOICE_COUNT];  // AM stage or filter -> envelope
AudioConnection levelToFilterEnvelopes[VOICE_COUNT];
AudioConnection filterEnvelopeToLadders[VOICE_COUNT];
AudioConnection filterEnvelopeToFilters[VOICE_COUNT];
AudioConnection liveCarrierInputs[VOICE_COUNT];
AudioConnection liveFmInputs[VOICE_COUNT];
AudioConnection liveAmInputs[VOICE_COUNT];
AudioConnection micToBoost(microphoneInput, 0, micBoost, 0);
AudioConnection analogToLevel(analogInput, 0, analogLevel, 0);
AudioConnection analogToPeak(analogLevel, 0, analogPeak, 0);
AudioConnection voiceToBus[VOICE_COUNT];

AudioConnection busToReverb(masterBus, AudioMasterBus::OUT_REVERB_SEND, masterReverb, 0);
AudioConnection reverbToBusLeft(masterReverb, 0, masterBus, AudioMasterBus::WET_LEFT);
AudioConnection reverbToBusRight(masterReverb, 1, masterBus, AudioMasterBus::WET_RIGHT);
AudioConnection synthToLeft(masterBus, 0, outputMixerLeft, MIX_SYNTH);
AudioConnection synthToRight(masterBus, 1, outputMixerRight, MIX_SYNTH);
AudioConnection playbackToLeft(sdPlayback, 0, outputMixerLeft, MIX_PLAYBACK);
AudioConnection playbackToRight(sdPlayback, 0, outputMixerRight, MIX_PLAYBACK);
AudioConnection testSineToLeft(testSine, 0, outputMixerLeft, MIX_TEST_SINE);
AudioConnection testSineToRight(testSine, 0, outputMixerRight, MIX_TEST_SINE);
AudioConnection mixerToLeft(outputMixerLeft, 0, i2sOutput, 0);
AudioConnection mixerToRight(outputMixerRight, 0, i2sOutput, 1);

AudioConnection captureInput(microphoneInput, 0, sdCapture, 0);
AudioConnection micToRecordQueue(microphoneInput, 0, microphoneRecordQueue, 0);
AudioConnection micToPeak(microphoneInput, 0, microphonePeak, 0);
AudioConnection micToRms(microphoneInput, 0, microphoneRms, 0);
AudioConnection inputRightToLoopback(microphoneInput, 1, loopbackRightQueue, 0);

bool audioAlignUpdates() {
  constexpr uint32_t HALF = AUDIO_BLOCK_SAMPLES / 2;
  for (int attempt = 0; attempt < 6; ++attempt) {
    delay(5);  // a few updates at the current phase
    const uint32_t shift = (UPDATE_START_FRAME + HALF - latencyProbe.startFrame()) % HALF;
    if (shift == 0) {
      return true;
    }
    // Move the input DMA's place in its buffer forward by `shift` frames (two
    // 16-bit transfers each, so left and right stay paired): it wraps, and
    // the update runs, that much sooner from then on. The receiver (which
    // runs while the transmitter does) and the output carry on untouched;
    // the input FIFO holds the few words that arrive meanwhile. The skipped
    // part of the buffer is heard once, as stale microphone samples. Done
    // within one half of the buffer, so no half-buffer interrupt is missed.
    DMAChannel &dma = InputI2SAccess::channel();
    const uint32_t skip = 2 * shift;  // transfers
    constexpr uint32_t TRANSFERS = 2 * AUDIO_BLOCK_SAMPLES;
    constexpr uint32_t HALF_TRANSFERS = TRANSFERS / 2;
    auto fits = [&](uint32_t left) {
      return left > skip + 1 && (left > HALF_TRANSFERS) == (left - skip > HALF_TRANSFERS);
    };
    __disable_irq();
    const uint32_t started = ARM_DWT_CYCCNT;
    while (ARM_DWT_CYCCNT - started < 2 * (F_CPU_ACTUAL / 1000)) {  // at most 2 ms
      if (!fits(dma.TCD->CITER_ELINKNO)) {
        continue;
      }
      dma.disable();
      while (dma.TCD->CSR & DMA_TCD_CSR_ACTIVE) {
      }
      const uint32_t left = dma.TCD->CITER_ELINKNO;
      if (fits(left)) {
        dma.TCD->CITER_ELINKNO = left - skip;
        dma.TCD->DADDR = reinterpret_cast<void *>(reinterpret_cast<uint32_t>(dma.TCD->DADDR) +
                                                  skip * sizeof(int16_t));
      }
      dma.enable();
      break;
    }
    __enable_irq();
  }
  return false;
}

void audioSetup() {
  AudioMemory(AUDIO_MEMORY_BLOCKS);
  for (int i = 0; i < VOICE_COUNT; ++i) {
    fmToCarrier[i].connect(voiceFm[i], 0, voiceCarriers[i], 0);
    shapeToCarrier[i].connect(carrierShape, 0, voiceCarriers[i], 1);
    carrierToMultiply[i].connect(voiceCarriers[i], 0, voiceAmMultiply[i], 0);
    amToMultiply[i].connect(voiceAm[i], 0, voiceAmMultiply[i], 1);
    envelopeInputs[i].connect(voiceAmMultiply[i], 0, voiceEnvelopes[i], 0);  // filter off
    levelToFilterEnvelopes[i].connect(filterEnvelopeLevel, 0, filterEnvelopes[i], 0);
    filterEnvelopeToLadders[i].connect(filterEnvelopes[i], 0, voiceLadders[i], 1);
    filterEnvelopeToFilters[i].connect(filterEnvelopes[i], 0, voiceFilters[i], 1);
    liveCarrierInputs[i].connect(micBoost, 0, liveCarriers[i], 0);
    liveFmInputs[i].connect(micBoost, 0, liveFms[i], 0);
    liveAmInputs[i].connect(micBoost, 0, liveAms[i], 0);
    voiceToBus[i].connect(voiceEnvelopes[i], 0, masterBus, i);
  }
  micBoost.gain(MIC_GAIN);
  analogLevel.gain(ANALOG_GAIN);

  // Mixer inputs default to gain 1.0: set every one explicitly.
  AudioMixer4 *outputs[] = {&outputMixerLeft, &outputMixerRight};
  for (AudioMixer4 *mixer : outputs) {
    mixer->gain(MIX_SYNTH, 1.0f);
    mixer->gain(MIX_PLAYBACK, 1.0f);
    mixer->gain(MIX_TEST_SINE, 0.0f);
    mixer->gain(3, 0.0f);
  }
  testSine.amplitude(0.0f);
}
