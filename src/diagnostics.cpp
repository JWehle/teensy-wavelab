#include "diagnostics.h"

#include <algorithm>

#include "audio_system.h"
#include "midi_input.h"
#include "power.h"
#include "recorder.h"
#include "synth.h"

namespace {

constexpr float TEST_SINE_AMPLITUDE = 0.3f;
constexpr uint8_t TEST_TONE_NOTE = 69;  // A4, 440 Hz
constexpr uint8_t TEST_CHORD_NOTES[] = {48, 60, 64, 67, 71, 72};
constexpr uint8_t TEST_NOTE_VELOCITY = 100;
constexpr uint32_t SYNTH_TEST_MS = 3000;
constexpr uint32_t CHANNEL_TEST_MS = 2000;
constexpr uint32_t SWEEP_MS = 8000;
constexpr float SWEEP_START_HZ = 20.0f;
constexpr float SWEEP_END_HZ = 20000.0f;

bool soundActive = false;
TestSoundKind soundKind = TestSoundKind::Tone;
uint32_t soundStartedAt = 0;

void setTestSine(float leftGain, float rightGain, float frequency) {
  AudioNoInterrupts();
  testSine.frequency(frequency);
  testSine.amplitude(TEST_SINE_AMPLITUDE);
  outputMixerLeft.gain(MIX_TEST_SINE, leftGain);
  outputMixerRight.gain(MIX_TEST_SINE, rightGain);
  AudioInterrupts();
}

void stopTestSine() {
  AudioNoInterrupts();
  testSine.amplitude(0.0f);
  outputMixerLeft.gain(MIX_TEST_SINE, 0.0f);
  outputMixerRight.gain(MIX_TEST_SINE, 0.0f);
  AudioInterrupts();
}

uint32_t testSoundDuration(TestSoundKind kind) {
  switch (kind) {
    case TestSoundKind::Tone:
    case TestSoundKind::Chord:
      return SYNTH_TEST_MS;
    case TestSoundKind::Sweep:
      return SWEEP_MS;
    default:
      return CHANNEL_TEST_MS;
  }
}

void announceTest(protocol::Command command, uint16_t durationMs) {
  const protocol::TestStartedBody body = {static_cast<uint8_t>(command), durationMs};
  protocol::sendBody(protocol::Event::TestStarted, body);
  Serial.send_now();
}

// ----- DAC current test -----

bool measureCurrent(protocol::CurrentStatsBody &stats) {
  constexpr int READINGS = 10;
  delay(400);  // let the DAC settle into its new state
  float mean = 0.0f;
  float minimum = 1e9f;
  float maximum = -1e9f;
  for (int i = 0; i < READINGS; ++i) {
    float busVolts = 0;
    float milliamps = 0;
    if (!powerRead(busVolts, milliamps)) {
      return false;
    }
    mean += milliamps / READINGS;
    minimum = min(minimum, milliamps);
    maximum = max(maximum, milliamps);
    delay(50);
  }
  stats = {mean, minimum, maximum};
  return true;
}

// ----- Digital loopback -----

void analyzeBlock(const int16_t *block, double &sumSquares, uint32_t &crossings,
                  int16_t &previous) {
  for (size_t i = 0; i < AUDIO_BLOCK_SAMPLES; ++i) {
    const int16_t sample = block[i];
    sumSquares += static_cast<double>(sample) * sample;
    if ((previous < 0) != (sample < 0)) {
      ++crossings;
    }
    previous = sample;
  }
}

bool captureInputLevels(protocol::ChannelLevelBody levels[2]) {
  constexpr uint32_t SKIP_BLOCKS = 8;  // let the new test signal reach the input
  constexpr uint32_t MEASURE_BLOCKS = 64;
  constexpr uint32_t TIMEOUT_MS = 1000;
  AudioRecordQueue *queues[2] = {&microphoneRecordQueue, &loopbackRightQueue};

  AudioNoInterrupts();
  for (AudioRecordQueue *queue : queues) {
    queue->clear();
    queue->begin();
  }
  AudioInterrupts();

  double sumSquares[2] = {0, 0};
  uint32_t crossings[2] = {0, 0};
  int16_t previous[2] = {0, 0};
  uint32_t blocks[2] = {0, 0};
  const uint32_t startedAt = millis();
  bool ok = true;
  while (blocks[0] < SKIP_BLOCKS + MEASURE_BLOCKS ||
         blocks[1] < SKIP_BLOCKS + MEASURE_BLOCKS) {
    if (millis() - startedAt > TIMEOUT_MS) {
      ok = false;
      break;
    }
    for (int ch = 0; ch < 2; ++ch) {
      if (queues[ch]->available() > 0) {
        const int16_t *block = queues[ch]->readBuffer();
        if (blocks[ch] >= SKIP_BLOCKS && blocks[ch] < SKIP_BLOCKS + MEASURE_BLOCKS) {
          analyzeBlock(block, sumSquares[ch], crossings[ch], previous[ch]);
        }
        queues[ch]->freeBuffer();
        ++blocks[ch];
      }
    }
  }
  for (AudioRecordQueue *queue : queues) {
    queue->end();
    queue->clear();
  }

  constexpr float SAMPLES = MEASURE_BLOCKS * AUDIO_BLOCK_SAMPLES;
  for (int ch = 0; ch < 2; ++ch) {
    levels[ch].rms = sqrtf(sumSquares[ch] / SAMPLES);
    levels[ch].frequency = crossings[ch] / 2.0f / (SAMPLES / AUDIO_SAMPLE_RATE_EXACT);
  }
  return ok;
}

// ----- Analog loopback -----
// Each DAC output reaches an ADC pin through a level shifter:
//   DAC out --10k-- ADC pin, 10k ADC pin->3.3V, 10k ADC pin->GND,
// so V_adc = (V_dac + 3.3) / 3.

constexpr uint8_t ANALOG_PINS[2] = {A0, A1};  // pin 14 = LROUT, pin 15 = ROUT
constexpr float ADC_REFERENCE_VOLTS = 3.3f;
constexpr float ADC_FULL_SCALE = 4095.0f;

void captureAnalog(uint8_t pin, protocol::AnalogLevelBody &level) {
  constexpr int SAMPLES = 4000;
  constexpr uint32_t PERIOD_US = 100;  // 10 kHz sampling, 0.4 s capture
  static uint16_t samples[SAMPLES];

  delay(200);  // let the new test signal settle
  uint32_t next = micros();
  for (int i = 0; i < SAMPLES; ++i) {
    while (static_cast<int32_t>(micros() - next) < 0) {
    }
    samples[i] = analogRead(pin);
    next += PERIOD_US;
  }

  double sum = 0;
  for (uint16_t sample : samples) {
    sum += sample;
  }
  const float mean = sum / SAMPLES;
  double sumSquares = 0;
  for (uint16_t sample : samples) {
    const float deviation = sample - mean;
    sumSquares += deviation * deviation;
  }
  const float acRmsCounts = sqrtf(sumSquares / SAMPLES);

  // Rising crossings of the mean, with hysteresis against ADC noise.
  const float hysteresis = max(8.0f, acRmsCounts * 0.3f);
  bool high = samples[0] > mean;
  uint32_t rising = 0;
  for (int i = 1; i < SAMPLES; ++i) {
    if (!high && samples[i] > mean + hysteresis) {
      high = true;
      ++rising;
    } else if (high && samples[i] < mean - hysteresis) {
      high = false;
    }
  }

  constexpr float VOLTS_PER_COUNT = ADC_REFERENCE_VOLTS / ADC_FULL_SCALE;
  level.adcVolts = mean * VOLTS_PER_COUNT;
  level.dcVolts = 3.0f * level.adcVolts - ADC_REFERENCE_VOLTS;
  level.acRmsVolts = 3.0f * acRmsCounts * VOLTS_PER_COUNT;
  level.frequency = rising / (SAMPLES * PERIOD_US * 1e-6f);
}

// ----- MIDI edge timing -----

constexpr uint8_t MIDI_RX_PIN = 0;
constexpr float MIDI_BIT_US = 32.0f;

float medianOf(float *values, int count) {
  if (count == 0) {
    return 0.0f;
  }
  std::sort(values, values + count);
  return values[count / 2];
}

}  // namespace

bool audioIsFree() {
  return recorderMode() == RecorderMode::Idle && !soundActive;
}

bool testSoundActive() {
  return soundActive;
}

protocol::Status startTestSound(uint8_t kind) {
  if (kind > static_cast<uint8_t>(TestSoundKind::Sweep)) {
    return protocol::Status::BadRequest;
  }
  if (!audioIsFree()) {
    return protocol::Status::Busy;
  }
  soundKind = static_cast<TestSoundKind>(kind);
  soundActive = true;
  soundStartedAt = millis();
  switch (soundKind) {
    case TestSoundKind::Tone:
      synthNoteOn(TEST_TONE_NOTE, TEST_NOTE_VELOCITY);
      break;
    case TestSoundKind::Chord:
      for (uint8_t note : TEST_CHORD_NOTES) {
        synthNoteOn(note, TEST_NOTE_VELOCITY);
      }
      break;
    case TestSoundKind::Left:
      setTestSine(1.0f, 0.0f, 440.0f);
      break;
    case TestSoundKind::Right:
      setTestSine(0.0f, 1.0f, 440.0f);
      break;
    case TestSoundKind::Sweep:
      setTestSine(1.0f, 1.0f, SWEEP_START_HZ);
      break;
  }
  announceTest(protocol::Command::TestSound, testSoundDuration(soundKind));
  return protocol::Status::Ok;
}

void stopTestSound() {
  if (!soundActive) {
    return;
  }
  soundActive = false;
  switch (soundKind) {
    case TestSoundKind::Tone:
      synthNoteOff(TEST_TONE_NOTE);
      break;
    case TestSoundKind::Chord:
      for (uint8_t note : TEST_CHORD_NOTES) {
        synthNoteOff(note);
      }
      break;
    default:
      stopTestSine();
      break;
  }
}

void testSoundService() {
  if (!soundActive) {
    return;
  }
  const uint32_t elapsed = millis() - soundStartedAt;
  if (elapsed >= testSoundDuration(soundKind)) {
    stopTestSound();
  } else if (soundKind == TestSoundKind::Sweep) {
    // Exponential sweep, so each octave gets equal time.
    const float position = static_cast<float>(elapsed) / SWEEP_MS;
    testSine.frequency(SWEEP_START_HZ * powf(SWEEP_END_HZ / SWEEP_START_HZ, position));
  }
}

protocol::Status runDacTest() {
  if (!audioIsFree()) {
    return protocol::Status::Busy;
  }
  if (!powerSensorFound()) {
    return protocol::Status::Failed;
  }
  announceTest(protocol::Command::DacTest, 2700);
  protocol::DacTestResultBody result = {};
  bool ok = measureCurrent(result.silenceBefore);
  setTestSine(1.0f, 1.0f, 1000.0f);
  ok = ok && measureCurrent(result.signal);
  stopTestSine();
  ok = ok && measureCurrent(result.silenceAfter);
  if (!ok) {
    return protocol::Status::Failed;
  }
  protocol::sendBody(protocol::Event::DacTestResult, result);
  return protocol::Status::Ok;
}

protocol::Status runLoopbackTest() {
  if (!audioIsFree()) {
    return protocol::Status::Busy;
  }
  announceTest(protocol::Command::LoopbackTest, 600);
  protocol::LoopbackResultBody result = {};
  bool ok = captureInputLevels(result.levels[0]);
  setTestSine(1.0f, 0.0f, 440.0f);
  ok = ok && captureInputLevels(result.levels[1]);
  setTestSine(0.0f, 1.0f, 1000.0f);
  ok = ok && captureInputLevels(result.levels[2]);
  stopTestSine();
  if (!ok) {
    return protocol::Status::Failed;  // no I2S input data at all
  }
  protocol::sendBody(protocol::Event::LoopbackResult, result);
  return protocol::Status::Ok;
}

protocol::Status runAnalogTest() {
  if (!audioIsFree()) {
    return protocol::Status::Busy;
  }
  announceTest(protocol::Command::AnalogTest, 3600);
  analogReadResolution(12);
  analogReadAveraging(4);
  protocol::AnalogTestResultBody result = {};
  const float sines[3][3] = {
      {0.0f, 0.0f, 0.0f},     // silence
      {1.0f, 0.0f, 440.0f},   // left only
      {0.0f, 1.0f, 1000.0f},  // right only
  };
  for (int phase = 0; phase < 3; ++phase) {
    if (phase == 0) {
      stopTestSine();
    } else {
      setTestSine(sines[phase][0], sines[phase][1], sines[phase][2]);
    }
    for (int ch = 0; ch < 2; ++ch) {
      captureAnalog(ANALOG_PINS[ch], result.levels[phase][ch]);
    }
  }
  stopTestSine();
  protocol::sendBody(protocol::Event::AnalogTestResult, result);
  return protocol::Status::Ok;
}

protocol::Status runMidiProbe() {
  constexpr uint32_t PROBE_MS = 8000;
  constexpr int MAX_EDGES = 6000;
  constexpr float GLITCH_US = 4.0f;
  static uint32_t edgeCycles[MAX_EDGES];
  static bool edgeLevel[MAX_EDGES];
  static float lowWidths[MAX_EDGES];
  static float highWidths[MAX_EDGES];

  announceTest(protocol::Command::MidiProbe, PROBE_MS);
  // Same pad settings the UART uses (hysteresis + 22k pull-up).
  Serial1.end();
  pinMode(MIDI_RX_PIN, INPUT);
  *portControlRegister(MIDI_RX_PIN) = IOMUXC_PAD_DSE(7) | IOMUXC_PAD_PKE |
                                      IOMUXC_PAD_PUE | IOMUXC_PAD_PUS(3) |
                                      IOMUXC_PAD_HYS;
  int edges = 0;
  bool previous = digitalReadFast(MIDI_RX_PIN);
  const uint32_t startedAt = millis();
  while (millis() - startedAt < PROBE_MS && edges < MAX_EDGES) {
    const bool level = digitalReadFast(MIDI_RX_PIN);
    if (level != previous) {
      edgeCycles[edges] = ARM_DWT_CYCCNT;
      edgeLevel[edges] = level;
      ++edges;
      previous = level;
    }
  }
  midiInputSetup();

  protocol::MidiProbeResultBody result = {};
  result.edges = edges;
  int lowCount = 0;
  int highCount = 0;
  const float cyclesPerUs = F_CPU_ACTUAL / 1e6f;
  for (int i = 0; i + 1 < edges; ++i) {
    // A pulse's level is the level the first of its two edges switched to.
    const float width = (edgeCycles[i + 1] - edgeCycles[i]) / cyclesPerUs;
    if (width < GLITCH_US) {
      ++result.glitches;
    } else if (!edgeLevel[i]) {
      lowWidths[lowCount++] = width;
      const int bits = static_cast<int>(width / MIDI_BIT_US + 0.5f);
      ++result.lowPulseBits[min(max(bits, 1), 10) - 1];
    } else if (width < 10 * MIDI_BIT_US) {  // skip idle gaps between bytes
      highWidths[highCount++] = width;
    }
  }

  static float errors[MAX_EDGES];
  for (int i = 0; i < lowCount; ++i) {
    errors[i] = lowWidths[i] - max(1.0f, roundf(lowWidths[i] / MIDI_BIT_US)) * MIDI_BIT_US;
  }
  result.lowErrorUs = medianOf(errors, lowCount);
  for (int i = 0; i < highCount; ++i) {
    errors[i] = highWidths[i] - max(1.0f, roundf(highWidths[i] / MIDI_BIT_US)) * MIDI_BIT_US;
  }
  result.highErrorUs = medianOf(errors, highCount);
  result.shortestLowUs = lowCount ? *std::min_element(lowWidths, lowWidths + lowCount) : 0;
  result.shortestHighUs = highCount ? *std::min_element(highWidths, highWidths + highCount) : 0;
  protocol::sendBody(protocol::Event::MidiProbeResult, result);
  return protocol::Status::Ok;
}

protocol::Status runMidiRaw() {
  constexpr uint32_t RAW_MS = 8000;
  constexpr uint32_t FLUSH_MS = 50;
  constexpr size_t CHUNK = 64;
  announceTest(protocol::Command::MidiRaw, RAW_MS);
  while (Serial1.available() > 0) {
    Serial1.read();
  }
  uint8_t chunk[CHUNK];
  size_t chunkLength = 0;
  uint32_t count = 0;
  const uint32_t startedAt = millis();
  uint32_t lastFlush = startedAt;
  while (millis() - startedAt < RAW_MS) {
    while (Serial1.available() > 0 && chunkLength < CHUNK) {
      const uint8_t value = Serial1.read();
      if (value != 0xFE && value != 0xF8) {  // skip active sensing / clock
        chunk[chunkLength++] = value;
        ++count;
      }
    }
    if (chunkLength == CHUNK || (chunkLength > 0 && millis() - lastFlush >= FLUSH_MS)) {
      protocol::send(protocol::Event::MidiRawData, chunk, chunkLength);
      chunkLength = 0;
      lastFlush = millis();
    }
  }
  if (chunkLength > 0) {
    protocol::send(protocol::Event::MidiRawData, chunk, chunkLength);
  }
  const protocol::MidiRawEndBody end = {count};
  protocol::sendBody(protocol::Event::MidiRawEnd, end);
  return protocol::Status::Ok;
}
