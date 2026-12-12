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

void AudioLatencyProbe::update() {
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

void AudioCaptureRing::start(AudioRingBuffer *ring, uint32_t limit) {
  AudioNoInterrupts();
  ring_ = ring;
  captured_ = 0;
  dropped_ = 0;
  limit_ = limit;
  active_ = true;
  AudioInterrupts();
}

void AudioCaptureRing::update() {
  audio_block_t *block = receiveReadOnly(0);
  if (block == nullptr) {
    return;
  }
  if (active_) {
    uint32_t count = AUDIO_BLOCK_SAMPLES;
    if (limit_ > 0) {
      count = min(count, limit_ - captured_);
    }
    if (ring_->space() >= count) {
      ring_->push(block->data, count);
      captured_ = captured_ + count;
    } else {
      dropped_ = dropped_ + 1;  // loop() fell more than a ring behind
    }
    if (limit_ > 0 && captured_ >= limit_) {
      active_ = false;
    }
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
AudioAnalyzePeak analogPeak;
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
AudioFilterStateVariable voiceFilters[VOICE_COUNT];
AudioFilterStateVariable voiceFilters2[VOICE_COUNT];  // second stage of the 24 dB low-pass
AudioEffectEnvelope voiceEnvelopes[VOICE_COUNT];
AudioMixer4 voiceMixerLow;   // voices 0-3
AudioMixer4 voiceMixerHigh;  // voices 4-7
AudioMixer4 voiceMixerAll;
AudioPlayRing sdPlayback;
AudioSynthWaveformSine testSine;
AudioCaptureRing sdCapture;
AudioRecordQueue microphoneRecordQueue;
AudioRecordQueue loopbackRightQueue;
AudioAnalyzePeak microphonePeak;
AudioAnalyzeRMS microphoneRms;
AudioMixer4 outputMixerLeft;
AudioMixer4 outputMixerRight;
AudioOutputI2S i2sOutput;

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
AudioConnection filterEnvelopeToFilters2[VOICE_COUNT];
AudioConnection filterStages[VOICE_COUNT];  // first stage -> second (24 dB low-pass)
AudioConnection liveCarrierInputs[VOICE_COUNT];
AudioConnection liveFmInputs[VOICE_COUNT];
AudioConnection liveAmInputs[VOICE_COUNT];
AudioConnection micToBoost(microphoneInput, 0, micBoost, 0);
AudioConnection analogToLevel(analogInput, 0, analogLevel, 0);
AudioConnection analogToPeak(analogLevel, 0, analogPeak, 0);
AudioConnection envToMix0(voiceEnvelopes[0], 0, voiceMixerLow, 0);
AudioConnection envToMix1(voiceEnvelopes[1], 0, voiceMixerLow, 1);
AudioConnection envToMix2(voiceEnvelopes[2], 0, voiceMixerLow, 2);
AudioConnection envToMix3(voiceEnvelopes[3], 0, voiceMixerLow, 3);
AudioConnection envToMix4(voiceEnvelopes[4], 0, voiceMixerHigh, 0);
AudioConnection envToMix5(voiceEnvelopes[5], 0, voiceMixerHigh, 1);
AudioConnection envToMix6(voiceEnvelopes[6], 0, voiceMixerHigh, 2);
AudioConnection envToMix7(voiceEnvelopes[7], 0, voiceMixerHigh, 3);
AudioConnection lowToAll(voiceMixerLow, 0, voiceMixerAll, 0);
AudioConnection highToAll(voiceMixerHigh, 0, voiceMixerAll, 1);

AudioConnection synthToLeft(voiceMixerAll, 0, outputMixerLeft, MIX_SYNTH);
AudioConnection synthToRight(voiceMixerAll, 0, outputMixerRight, MIX_SYNTH);
AudioConnection playbackToLeft(sdPlayback, 0, outputMixerLeft, MIX_PLAYBACK);
AudioConnection playbackToRight(sdPlayback, 0, outputMixerRight, MIX_PLAYBACK);
AudioConnection testSineToLeft(testSine, 0, outputMixerLeft, MIX_TEST_SINE);
AudioConnection testSineToRight(testSine, 0, outputMixerRight, MIX_TEST_SINE);
AudioConnection mixerToLeft(outputMixerLeft, 0, i2sOutput, 0);
AudioConnection mixerToRight(outputMixerRight, 0, i2sOutput, 1);

AudioConnection micToCapture(microphoneInput, 0, sdCapture, 0);
AudioConnection micToRecordQueue(microphoneInput, 0, microphoneRecordQueue, 0);
AudioConnection micToPeak(microphoneInput, 0, microphonePeak, 0);
AudioConnection micToRms(microphoneInput, 0, microphoneRms, 0);
AudioConnection inputRightToLoopback(microphoneInput, 1, loopbackRightQueue, 0);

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
    filterEnvelopeToFilters2[i].connect(filterEnvelopes[i], 0, voiceFilters2[i], 1);
    liveCarrierInputs[i].connect(micBoost, 0, liveCarriers[i], 0);
    liveFmInputs[i].connect(micBoost, 0, liveFms[i], 0);
    liveAmInputs[i].connect(micBoost, 0, liveAms[i], 0);
  }
  micBoost.gain(MIC_GAIN);
  analogLevel.gain(ANALOG_GAIN);
  for (int i = 0; i < 4; ++i) {
    voiceMixerLow.gain(i, 1.0f);
    voiceMixerHigh.gain(i, 1.0f);
  }
  voiceMixerAll.gain(0, 1.0f);
  voiceMixerAll.gain(1, 1.0f);
  voiceMixerAll.gain(2, 0.0f);
  voiceMixerAll.gain(3, 0.0f);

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
