#include "synth.h"

#include "audio_system.h"
#include "recorder.h"
#include "sequencer.h"

namespace {

constexpr float MIN_VELOCITY_GAIN = 0.1f;  // softest key is still audible
constexpr float MAX_ENVELOPE_MS = 5000.0f;  // each ADSR time
constexpr float MIN_CUTOFF_HZ = 20.0f;
constexpr float MAX_CUTOFF_HZ = 20000.0f;
constexpr float MAX_FILTER_ENV_OCTAVES = 7.0f;  // the filters' control range
constexpr float C4_NOTE = 60.0f;                // key tracking pivots here
constexpr float MAX_AUDIO_HZ = 20000.0f;
constexpr float MIN_RATIO = 0.0001f;  // low enough to play a recording at its own speed
constexpr float MAX_RATIO = 16.0f;
constexpr float MAX_FM_INDEX = 3.0f;  // 300 %: 2 octaves up
// The FM input of the carrier spans +-FM_RANGE_OCTAVES at full scale. FM in
// the Teensy library is exponential: index k raises the pitch by (1 + k) at
// the modulator's positive peak and lowers it by the same number of octaves.
constexpr float FM_RANGE_OCTAVES = 2.0f;
constexpr int TABLE_SIZE = 256;
constexpr uint32_t MAX_RECORDING_SAMPLES = 44100;  // 1 s per column
constexpr uint8_t MAX_BEND_RANGE = 24;  // semitones: two octaves each way

struct Voice {
  uint8_t note;
  uint8_t velocity;
  bool held;           // key is down (envelope may still be releasing after)
  bool sustained;      // key is up but the sustain pedal holds the note
  bool running;        // its oscillators are computing (see synthService)
  uint32_t startedAt;  // allocation order, for voice stealing
};

Voice voices[VOICE_COUNT] = {};
uint32_t voiceCounter = 0;
uint32_t lastNoteAt = 0;

// Defaults reproduce the plain synth: bandlimited square at the MIDI pitch,
// velocity-sensitive, peaking at 0.75 V per voice (4 voices reach full scale).
SynthSettings settings = {
    {
        {true, Shape::Square, true, 1.0f, LevelSource::Velocity, 0.75f, 0.0f, 0.5f, 0.0f},
        {false, Shape::Sine, false, 5.0f, LevelSource::Fixed, 0.02f, 0.0f, 0.5f, 0.0f},
        {false, Shape::Sine, false, 6.0f, LevelSource::Fixed, 0.3f, 0.0f, 0.5f, 0.0f},
    },
    5.0f,    // attack ms
    100.0f,  // decay ms
    1.0f,    // sustain: an organ-style hold, as before decay existed
    30.0f,   // release ms
    {},
    {},
    2,  // +-2 semitones, the General MIDI default
    0,  // omni
    // Filter off; when switched on, a classic pluck: 1 kHz with half key
    // tracking, opened 3 octaves by its envelope and settling back.
    {FilterType::Off, 1000.0f, 0.2f, 0.5f, 3.0f, 0.5f, 2.0f, 300.0f, 0.3f, 200.0f},
    // Full volume, limiter at full scale (so nothing changes below it),
    // effects off, each ready with a moderate setting.
    {1.0f, false, true, 0.0f,
     false, 0.8f, 0.5f, 0.5f,
     false, 350.0f, 0.35f, 0.6f, 0.3f, true,
     false, 0.6f, 0.5f, 0.25f},
    // Crusher off; when switched on, a clear 8-bit sound at 11 kHz.
    {false, 8.0f, 11025.0f, 0.0f, 1.0f},
};
const SynthSettings DEFAULTS = settings;
FilterType filterRouted = FilterType::Off;  // the routing audioSetup() made

MidiControls controls = {0, 0, false};
uint32_t changeCount = 0;
float bendFactor = 1.0f;  // pitch multiplier from the bend wheel

// Wavetables for shapes the library lacks (one per section), plus a constant
// table that makes the AM modulator output 1.0 when AM is off.
int16_t sectionTables[SECTION_COUNT][TABLE_SIZE];
int16_t constantTable[TABLE_SIZE];
// Recordings loaded for the Recording type, one per column.
DMAMEM int16_t sectionSamples[SECTION_COUNT][MAX_RECORDING_SAMPLES];
AudioSynthSample *const samplers[SECTION_COUNT] = {carrierSamples, fmSamples, amSamples};

// What each column plays through: its oscillator, its recording, or a live
// input.
enum class Source : uint8_t { Oscillator, Recording, Microphone, Analog };

struct Routing {
  Source carrier, fm, am;
  bool operator==(const Routing &o) const {
    return carrier == o.carrier && fm == o.fm && am == o.am;
  }
};
Routing routing = {Source::Oscillator, Source::Oscillator, Source::Oscillator};

Source sourceOf(uint8_t section, bool active) {
  if (!active) {
    return Source::Oscillator;
  }
  switch (settings.sections[section].shape) {
    case Shape::Recording:
      return settings.recordingSamples[section] >= 2 ? Source::Recording : Source::Oscillator;
    case Shape::Microphone:
      return Source::Microphone;
    case Shape::AnalogIn:
      return Source::Analog;
    default:
      return Source::Oscillator;
  }
}

bool isLive(Source source) {
  return source == Source::Microphone || source == Source::Analog;
}

AudioStream &liveInput(Source source) {
  return source == Source::Analog ? static_cast<AudioStream &>(analogLevel) : micBoost;
}

AudioStream &pick(Source source, AudioStream &oscillator, AudioStream &recording,
                  AudioStream &live) {
  return source == Source::Recording ? recording : isLive(source) ? live : oscillator;
}

void reconnect(AudioConnection &connection, AudioStream &from, AudioStream &to, uint8_t input) {
  connection.disconnect();
  connection.connect(from, 0, to, input);
}

// Connects each voice's carrier, FM, and AM paths to the oscillator,
// recording, or live stage each column uses.
void applyRouting() {
  const Routing wanted = {sourceOf(0, true), sourceOf(1, settings.sections[1].enabled),
                          sourceOf(2, settings.sections[2].enabled)};
  if (wanted == routing) {
    return;
  }
  routing = wanted;
  for (int i = 0; i < VOICE_COUNT; ++i) {
    AudioStream &carrier = pick(wanted.carrier, voiceCarriers[i], carrierSamples[i],
                                liveCarriers[i]);
    // A live carrier can't be frequency modulated; FM then feeds the idle
    // oscillator.
    AudioStream &fmTarget = wanted.carrier == Source::Recording
                                ? static_cast<AudioStream &>(carrierSamples[i])
                                : voiceCarriers[i];
    reconnect(fmToCarrier[i], pick(wanted.fm, voiceFm[i], fmSamples[i], liveFms[i]), fmTarget, 0);
    reconnect(carrierToMultiply[i], carrier, voiceAmMultiply[i], 0);
    reconnect(amToMultiply[i], pick(wanted.am, voiceAm[i], amSamples[i], liveAms[i]),
              voiceAmMultiply[i], 1);
    if (isLive(wanted.carrier)) {
      reconnect(liveCarrierInputs[i], liveInput(wanted.carrier), liveCarriers[i], 0);
    }
    if (isLive(wanted.fm)) {
      reconnect(liveFmInputs[i], liveInput(wanted.fm), liveFms[i], 0);
    }
    if (isLive(wanted.am)) {
      reconnect(liveAmInputs[i], liveInput(wanted.am), liveAms[i], 0);
    }
  }
}

// Sets frequency, level, and offset on whichever oscillator type is in use.
template <typename Oscillator>
void setOscillator(Oscillator &oscillator, float hz, float amplitude, float offset) {
  oscillator.frequency(hz);
  oscillator.amplitude(amplitude);
  oscillator.offset(offset);
}

float sectionLevel(const ModSection &s, uint8_t velocity) {
  switch (s.levelSource) {
    case LevelSource::Velocity: {
      // Squared curve: sounds more even to the ear than a straight line.
      const float normalized = velocity / 127.0f;
      return s.level *
             (MIN_VELOCITY_GAIN + (1.0f - MIN_VELOCITY_GAIN) * normalized * normalized);
    }
    case LevelSource::ModWheel:
      return s.level * (controls.modWheel / 127.0f);  // wheel down = none
    default:
      return s.level;
  }
}

float sectionFrequency(const ModSection &s, uint8_t note) {
  if (!s.frequencyFromMidi) {
    return s.frequency;
  }
  const float noteHz = 440.0f * powf(2.0f, (static_cast<float>(note) - 69.0f) / 12.0f);
  return min(noteHz * bendFactor * s.frequency, MAX_AUDIO_HZ);
}

bool shapeUsesTable(Shape shape, float symmetry) {
  return shape == Shape::Dc || shape == Shape::Trapezium || shape == Shape::SinePower ||
         (shape == Shape::Sine && fabsf(symmetry - 0.5f) > 0.001f);
}

// Fills a 256-point table for the table-based shapes. Symmetry s:
//   Sine: the positive half-cycle takes fraction s of the period.
//   Trapezium: a variable-symmetry triangle doubled and clipped (25 % edges at 50 %).
//   SinePower: sign(sin) * |sin|^p, with p = 10 at s = 0, 1 at s = 0.5, 0.1 at s = 1.
void fillTable(int16_t *table, Shape shape, float s) {
  const float sym = constrain(s, 0.001f, 0.999f);
  const float power = powf(10.0f, (0.5f - s) * 2.0f);
  for (int i = 0; i < TABLE_SIZE; ++i) {
    const float x = static_cast<float>(i) / TABLE_SIZE;
    float y = 0.0f;
    switch (shape) {
      case Shape::Dc:
        y = 1.0f;
        break;
      case Shape::Sine:
        y = x < sym ? sinf(PI * x / sym) : -sinf(PI * (x - sym) / (1.0f - sym));
        break;
      case Shape::Trapezium: {
        const float triangle = x < sym ? -1.0f + 2.0f * x / sym
                                       : 1.0f - 2.0f * (x - sym) / (1.0f - sym);
        y = constrain(2.0f * triangle, -1.0f, 1.0f);
        break;
      }
      case Shape::SinePower: {
        const float sine = sinf(2.0f * PI * x);
        y = (sine < 0 ? -1.0f : 1.0f) * powf(fabsf(sine), power);
        break;
      }
      default:
        break;
    }
    table[i] = static_cast<int16_t>(constrain(y, -1.0f, 1.0f) * 32767.0f);
  }
}

// Library waveform type for the carrier (AudioSynthWaveformModulated, whose
// pulse width and triangle slope come from the shape input).
short carrierType(Shape shape, float symmetry) {
  if (shapeUsesTable(shape, symmetry)) {
    return WAVEFORM_ARBITRARY;
  }
  switch (shape) {
    case Shape::Square:
      return fabsf(symmetry - 0.5f) < 0.001f ? WAVEFORM_BANDLIMIT_SQUARE
                                             : WAVEFORM_BANDLIMIT_PULSE;
    case Shape::Pulse:
      return WAVEFORM_BANDLIMIT_PULSE;
    case Shape::Triangle:
      return WAVEFORM_TRIANGLE_VARIABLE;
    case Shape::RampUp:
      return WAVEFORM_BANDLIMIT_SAWTOOTH;
    case Shape::RampDown:
      return WAVEFORM_BANDLIMIT_SAWTOOTH_REVERSE;
    case Shape::Noise:
      return WAVEFORM_SAMPLE_HOLD;
    default:
      return WAVEFORM_SINE;
  }
}

// Library waveform type for a modulator (AudioSynthWaveform, which has its
// own pulseWidth()).
short modulatorType(Shape shape, float symmetry) {
  if (shapeUsesTable(shape, symmetry)) {
    return WAVEFORM_ARBITRARY;
  }
  switch (shape) {
    case Shape::Square:
    case Shape::Pulse:
      return WAVEFORM_PULSE;
    case Shape::Triangle:
      return WAVEFORM_TRIANGLE_VARIABLE;
    case Shape::RampUp:
      return WAVEFORM_SAWTOOTH;
    case Shape::RampDown:
      return WAVEFORM_SAWTOOTH_REVERSE;
    case Shape::Noise:
      return WAVEFORM_SAMPLE_HOLD;
    default:
      return WAVEFORM_SINE;
  }
}

// Applies waveform shapes, tables, and symmetry for all voices.
void applyShapes() {
  const ModSection &carrier = settings.sections[0];
  const ModSection &fm = settings.sections[1];
  const ModSection &am = settings.sections[2];
  for (uint8_t s = 0; s < SECTION_COUNT; ++s) {
    fillTable(sectionTables[s], settings.sections[s].shape, settings.sections[s].symmetry);
  }

  AudioNoInterrupts();
  // Shape input: -1..1 maps to 0..100 % pulse width / triangle rise time.
  carrierShape.amplitude(constrain(2.0f * carrier.symmetry - 1.0f, -1.0f, 1.0f));
  for (int i = 0; i < VOICE_COUNT; ++i) {
    voiceCarriers[i].begin(carrierType(carrier.shape, carrier.symmetry));
    voiceCarriers[i].arbitraryWaveform(sectionTables[0], MAX_AUDIO_HZ);
    voiceCarriers[i].frequencyModulation(FM_RANGE_OCTAVES);

    for (uint8_t s = 0; s < SECTION_COUNT; ++s) {
      samplers[s][i].setData(sectionSamples[s], settings.recordingSamples[s]);
    }
    carrierSamples[i].frequencyModulation(FM_RANGE_OCTAVES);

    voiceFm[i].begin(modulatorType(fm.shape, fm.symmetry));
    voiceFm[i].arbitraryWaveform(sectionTables[1], MAX_AUDIO_HZ);
    voiceFm[i].pulseWidth(fm.symmetry);

    if (am.enabled) {
      voiceAm[i].begin(modulatorType(am.shape, am.symmetry));
      voiceAm[i].arbitraryWaveform(sectionTables[2], MAX_AUDIO_HZ);
      voiceAm[i].pulseWidth(am.symmetry);
    } else {
      voiceAm[i].begin(WAVEFORM_ARBITRARY);
      voiceAm[i].arbitraryWaveform(constantTable, MAX_AUDIO_HZ);
    }
  }
  AudioInterrupts();
  applyRouting();
}

bool voiceSounding(int v) {
  return voices[v].held || voices[v].sustained || voiceEnvelopes[v].isActive();
}

// Applies pitch, levels, and modulation depths for one voice. Every stage the
// voice doesn't use gets amplitude 0, so it stops computing; a silent voice
// stops all of them.
void applyVoice(int v) {
  Voice &voice = voices[v];
  const ModSection &carrier = settings.sections[0];
  const ModSection &fm = settings.sections[1];
  const ModSection &am = settings.sections[2];

  AudioNoInterrupts();
  // Silence every stage, then set the one each column uses.
  voiceCarriers[v].amplitude(0.0f);
  carrierSamples[v].amplitude(0.0f);
  liveCarriers[v].amplitude(0.0f);
  voiceFm[v].amplitude(0.0f);  // no FM output: the carrier runs unmodulated
  voiceFm[v].offset(0.0f);
  fmSamples[v].amplitude(0.0f);
  liveFms[v].amplitude(0.0f);
  voiceAm[v].amplitude(0.0f);
  amSamples[v].amplitude(0.0f);
  liveAms[v].amplitude(0.0f);
  voice.running = voiceSounding(v);
  if (!voice.running) {
    AudioInterrupts();
    return;
  }

  const float carrierHz = sectionFrequency(carrier, voice.note);
  const float carrierLevel =
      carrier.enabled ? min(sectionLevel(carrier, voice.velocity) / DAC_PEAK_VOLTS, 1.0f) : 0.0f;
  const float carrierOffset = constrain(carrier.offset / DAC_PEAK_VOLTS, -1.0f, 1.0f);
  if (routing.carrier == Source::Recording) {
    setOscillator(carrierSamples[v], carrierHz, carrierLevel, carrierOffset);
  } else if (isLive(routing.carrier)) {
    liveCarriers[v].amplitude(carrierLevel);
    liveCarriers[v].offset(carrierOffset);
  } else {
    setOscillator(voiceCarriers[v], carrierHz, carrierLevel, carrierOffset);
  }

  if (fm.enabled) {
    // Peak deviation (1 + index) and offset (1 + offset), in octaves, as a
    // fraction of the carrier's FM range. Amplitude 0 would stop the
    // modulator's output (and its offset), hence the small minimum.
    const float depth = max(log2f(1.0f + sectionLevel(fm, voice.velocity)) / FM_RANGE_OCTAVES,
                            0.0001f);
    const float shift = constrain(log2f(1.0f + fm.offset) / FM_RANGE_OCTAVES, -1.0f, 1.0f);
    const float hz = sectionFrequency(fm, voice.note);
    if (routing.fm == Source::Recording) {
      setOscillator(fmSamples[v], hz, depth, shift);
    } else if (isLive(routing.fm)) {
      liveFms[v].amplitude(depth);
      liveFms[v].offset(shift);
    } else {
      setOscillator(voiceFm[v], hz, depth, shift);
    }
  }

  if (am.enabled) {
    // Multiplier = (1 + offset + index * m) / (1 + |offset| + index), so its
    // peak never exceeds 1.
    const float index = sectionLevel(am, voice.velocity);
    const float scale = 1.0f + fabsf(am.offset) + index;
    const float depth = max(index / scale, 0.0001f);
    const float center = (1.0f + am.offset) / scale;
    const float hz = sectionFrequency(am, voice.note);
    if (routing.am == Source::Recording) {
      setOscillator(amSamples[v], hz, depth, center);
    } else if (isLive(routing.am)) {
      liveAms[v].amplitude(depth);
      liveAms[v].offset(center);
    } else {
      setOscillator(voiceAm[v], hz, depth, center);
    }
  } else {
    voiceAm[v].amplitude(1.0f);  // constant table: multiplier = 1
    voiceAm[v].offset(0.0f);
  }

  const FilterSettings &filter = settings.filter;
  if (filter.type != FilterType::Off) {
    // Key tracking moves the cutoff with the played (and bent) pitch, about C4.
    const float octavesFromC4 = (voice.note - C4_NOTE) / 12.0f + log2f(bendFactor);
    const float cutoff = constrain(filter.cutoffHz * exp2f(filter.keyTrack * octavesFromC4),
                                   MIN_CUTOFF_HZ, MAX_CUTOFF_HZ);
    // Harder notes open the filter further, by `velocity` of the amount.
    const float envelope = fabsf(filter.envOctaves) *
                           (1.0f - filter.velocity + filter.velocity * voice.velocity / 127.0f);
    if (filter.type == FilterType::Ladder) {
      voiceLadders[v].frequency(cutoff);
      voiceLadders[v].octaveControl(envelope);
    } else {
      voiceFilters[v].frequency(cutoff);
      voiceFilters[v].octaveControl(envelope);
    }
  }
  AudioInterrupts();
}

void applyAllVoices() {
  for (int i = 0; i < VOICE_COUNT; ++i) {
    applyVoice(i);
  }
}

void updateNoteLed() {
  bool anyHeld = false;
  for (const Voice &voice : voices) {
    anyHeld = anyHeld || voice.held || voice.sustained;
  }
  digitalWrite(LED_BUILTIN, anyHeld ? HIGH : LOW);
}

void releaseVoice(int v) {
  voiceEnvelopes[v].noteOff();
  filterEnvelopes[v].noteOff();
  voices[v].held = false;
  voices[v].sustained = false;
}

bool anySectionUses(LevelSource source) {
  for (const ModSection &s : settings.sections) {
    if (s.enabled && s.levelSource == source) {
      return true;
    }
  }
  return false;
}

void updateBendFactor() {
  bendFactor = powf(2.0f, controls.pitchBend / 8192.0f * settings.bendRangeSemitones / 12.0f);
}

// Picks a voice for a new note: the same note if it is still sounding, then
// a silent voice, then the oldest released (fading) voice, then the oldest
// held voice.
int chooseVoice(uint8_t note) {
  for (int i = 0; i < VOICE_COUNT; ++i) {
    if (voiceEnvelopes[i].isActive() && voices[i].note == note) {
      return i;
    }
  }
  for (int i = 0; i < VOICE_COUNT; ++i) {
    if (!voiceEnvelopes[i].isActive()) {
      return i;
    }
  }
  int oldestReleased = -1;
  int oldestHeld = 0;
  for (int i = 0; i < VOICE_COUNT; ++i) {
    if (!voices[i].held && !voices[i].sustained &&
        (oldestReleased < 0 || voices[i].startedAt < voices[oldestReleased].startedAt)) {
      oldestReleased = i;
    }
    if (voices[i].startedAt < voices[oldestHeld].startedAt) {
      oldestHeld = i;
    }
  }
  return oldestReleased >= 0 ? oldestReleased : oldestHeld;
}

bool inRange(float value, float low, float high) {
  return value >= low && value <= high;  // also rejects NaN
}

bool adsrValid(float attackMs, float decayMs, float sustain, float releaseMs) {
  return inRange(attackMs, 0.0f, MAX_ENVELOPE_MS) && inRange(decayMs, 0.0f, MAX_ENVELOPE_MS) &&
         inRange(sustain, 0.0f, 1.0f) && inRange(releaseMs, 0.0f, MAX_ENVELOPE_MS);
}

void toWire(const SynthSettings &from, protocol::SettingsBody &body) {
  body = {};
  body.attackMs = from.attackMs;
  body.releaseMs = from.releaseMs;
  body.decayMs = from.decayMs;
  body.sustain = from.sustain;
  for (uint8_t i = 0; i < SECTION_COUNT; ++i) {
    const ModSection &s = from.sections[i];
    body.sections[i] = {s.enabled,  static_cast<uint8_t>(s.shape),
                        s.frequencyFromMidi, s.frequency,
                        static_cast<uint8_t>(s.levelSource), s.level,
                        s.offset,   s.symmetry, s.phaseDegrees};
    memcpy(body.recordingNames[i], from.recordingNames[i], protocol::NAME_LENGTH);
    body.recordingSamples[i] = from.recordingSamples[i];
  }
  body.bendRangeSemitones = from.bendRangeSemitones;
  body.midiChannel = from.midiChannel;
  const FilterSettings &f = from.filter;
  body.filter = {static_cast<uint8_t>(f.type), f.cutoffHz, f.resonance, f.keyTrack,
                 f.envOctaves, f.velocity, f.attackMs, f.decayMs, f.sustain, f.releaseMs};
  const MasterSettings &m = from.master;
  body.master = {m.volume,        m.dcBlock,      m.limiter,       m.ceilingDb,
                 m.chorusOn,      m.chorusRateHz, m.chorusDepth,   m.chorusMix,
                 m.delayOn,       m.delayMs,      m.delayFeedback, m.delayTone,
                 m.delayMix,      m.delayPingPong, m.reverbOn,     m.reverbSize,
                 m.reverbDamping, m.reverbMix};
  const CrusherSettings &c = from.crusher;
  body.crusher = {c.on, c.bits, c.rateHz, c.drive, c.mix};
}

// Filter settings shared by every voice: envelope shape and direction,
// resonance.
void applyFilterShape() {
  const FilterSettings &f = settings.filter;
  AudioNoInterrupts();
  filterEnvelopeLevel.amplitude(f.envOctaves < 0.0f ? -1.0f : 1.0f);
  for (int i = 0; i < VOICE_COUNT; ++i) {
    filterEnvelopes[i].attack(f.attackMs);
    filterEnvelopes[i].decay(f.decayMs);
    filterEnvelopes[i].sustain(f.sustain);
    filterEnvelopes[i].release(f.releaseMs);
    voiceLadders[i].resonance(f.resonance);
    const float q = 0.7f + 4.3f * f.resonance;  // the state-variable filter's Q range
    using Mode = AudioFilterVoice::Mode;
    const Mode mode = f.type == FilterType::BandPass    ? Mode::BandPass
                      : f.type == FilterType::HighPass  ? Mode::HighPass
                      : f.type == FilterType::LowPass24 ? Mode::LowPass24
                                                        : Mode::LowPass;
    voiceFilters[i].setMode(mode, q);
  }
  AudioInterrupts();
}

// Routes each voice through the filter type in use, or around the filters.
// An unused filter gets no audio and stops computing.
void applyFilterRouting() {
  const FilterType type = settings.filter.type;
  if (type == filterRouted) {
    return;
  }
  filterRouted = type;
  for (int i = 0; i < VOICE_COUNT; ++i) {
    filterInputs[i].disconnect();
    envelopeInputs[i].disconnect();
    switch (type) {
      case FilterType::Off:
        envelopeInputs[i].connect(voiceAmMultiply[i], 0, voiceEnvelopes[i], 0);
        break;
      case FilterType::Ladder:
        filterInputs[i].connect(voiceAmMultiply[i], 0, voiceLadders[i], 0);
        envelopeInputs[i].connect(voiceLadders[i], 0, voiceEnvelopes[i], 0);
        break;
      default:  // the state-variable types: the mode picks the response
        filterInputs[i].connect(voiceAmMultiply[i], 0, voiceFilters[i], 0);
        envelopeInputs[i].connect(voiceFilters[i], 0, voiceEnvelopes[i], 0);
        break;
    }
  }
}

bool sectionValid(Section section, const ModSection &s) {
  if (static_cast<uint8_t>(s.shape) >= SHAPE_COUNT ||
      static_cast<uint8_t>(s.levelSource) >= LEVEL_SOURCE_COUNT || !inRange(s.symmetry, 0.0f, 1.0f) ||
      !inRange(s.phaseDegrees, 0.0f, 360.0f)) {
    return false;
  }
  if (s.shape == Shape::Recording &&
      settings.recordingSamples[static_cast<uint8_t>(section)] < 2) {
    return false;  // load a recording into this column first
  }
  const bool frequencyOk = s.frequencyFromMidi
                               ? inRange(s.frequency, MIN_RATIO, MAX_RATIO)
                               : inRange(s.frequency, 0.01f, MAX_AUDIO_HZ);
  if (!frequencyOk) {
    return false;
  }
  switch (section) {
    case Section::Carrier:
      return inRange(s.level, 0.0f, DAC_PEAK_VOLTS) &&
             inRange(s.offset, -DAC_PEAK_VOLTS, DAC_PEAK_VOLTS);
    case Section::Fm:
      return inRange(s.level, 0.0f, MAX_FM_INDEX) && inRange(s.offset, -0.75f, MAX_FM_INDEX);
    case Section::Am:
      return inRange(s.level, 0.0f, 1.0f) && inRange(s.offset, -1.0f, 1.0f);
  }
  return false;
}

}  // namespace

void synthSetup() {
  for (int16_t &sample : constantTable) {
    sample = 32767;
  }
  for (int i = 0; i < VOICE_COUNT; ++i) {
    voiceEnvelopes[i].attack(settings.attackMs);
    voiceEnvelopes[i].hold(0.0f);
    voiceEnvelopes[i].decay(settings.decayMs);
    voiceEnvelopes[i].sustain(settings.sustain);
    voiceEnvelopes[i].release(settings.releaseMs);
    filterEnvelopes[i].hold(0.0f);
    // The ladder oversamples 4x; linear interpolation instead of its default
    // polyphase FIR keeps eight of them affordable.
    voiceLadders[i].interpolationMethod(LADDER_FILTER_INTERPOLATION_LINEAR);
    voices[i] = {60, 100, false, false, false, 0};
  }
  applyFilterShape();
  applyFilterRouting();
  applyShapes();
  applyAllVoices();
  masterBus.configure(settings.master);
  masterBus.configureCrusher(settings.crusher);
}

void synthNoteOn(uint8_t note, uint8_t velocity) {
  const int v = chooseVoice(note);
  voices[v] = {note, velocity, true, false, false, ++voiceCounter};
  applyVoice(v);
  AudioNoInterrupts();
  // Restart the modulators at their configured phase, so every note starts
  // the same way.
  voiceFm[v].phase(settings.sections[1].phaseDegrees);
  voiceAm[v].phase(settings.sections[2].phaseDegrees);
  fmSamples[v].phase(settings.sections[1].phaseDegrees);
  amSamples[v].phase(settings.sections[2].phaseDegrees);
  carrierSamples[v].phase(0.0f);  // a recording starts from its beginning
  voiceEnvelopes[v].noteOn();
  if (settings.filter.type != FilterType::Off) {
    filterEnvelopes[v].noteOn();
  }
  latencyProbe.markNoteOn();
  AudioInterrupts();
  lastNoteAt = millis();
  updateNoteLed();
}

uint32_t synthLastNoteAt() {
  return lastNoteAt;
}

void synthService() {
  for (int i = 0; i < VOICE_COUNT; ++i) {
    if (!voices[i].held && !voices[i].sustained && voiceEnvelopes[i].isActive()) {
      // A note-on to a voice that is still sounding (a stolen voice, or a
      // repeated note) first fades it out for 5 ms, and the envelope ignores
      // noteOff() during that fade: a key released that quickly would stick.
      // Repeat the noteOff until it takes; once the envelope is releasing,
      // further calls do nothing.
      voiceEnvelopes[i].noteOff();
      filterEnvelopes[i].noteOff();  // the same 5 ms trap
    }
    if (voices[i].running && !voiceSounding(i)) {
      applyVoice(i);  // the release has finished: stop its oscillators
    }
  }
}

void synthNoteOff(uint8_t note) {
  for (int i = 0; i < VOICE_COUNT; ++i) {
    if (voices[i].held && voices[i].note == note) {
      if (controls.sustain) {
        voices[i].held = false;
        voices[i].sustained = true;  // released when the pedal comes up
      } else {
        releaseVoice(i);
      }
    }
  }
  updateNoteLed();
}

void synthAllNotesOff() {
  // Every voice, not just the held ones, so nothing can be left sounding.
  for (int i = 0; i < VOICE_COUNT; ++i) {
    releaseVoice(i);
  }
  updateNoteLed();
}

void synthPitchBend(int16_t value) {
  value = constrain(value, -8192, 8191);
  if (value == controls.pitchBend) {
    return;
  }
  controls.pitchBend = value;
  updateBendFactor();
  applyAllVoices();
}

void synthModWheel(uint8_t value) {
  value = min(value, static_cast<uint8_t>(127));
  if (value == controls.modWheel) {
    return;
  }
  controls.modWheel = value;
  if (anySectionUses(LevelSource::ModWheel)) {
    applyAllVoices();
  }
}

void synthSustain(bool down) {
  if (down == controls.sustain) {
    return;
  }
  controls.sustain = down;
  if (!down) {
    for (int i = 0; i < VOICE_COUNT; ++i) {
      if (voices[i].sustained) {
        releaseVoice(i);
      }
    }
    updateNoteLed();
  }
}

void synthResetControllers() {
  synthSustain(false);
  synthModWheel(0);
  synthPitchBend(0);
}

const MidiControls &synthMidiControls() {
  return controls;
}

bool synthSetMidiOptions(uint8_t bendRangeSemitones, uint8_t midiChannel) {
  if (bendRangeSemitones > MAX_BEND_RANGE || midiChannel > 16) {
    return false;
  }
  settings.bendRangeSemitones = bendRangeSemitones;
  settings.midiChannel = midiChannel;
  ++changeCount;
  updateBendFactor();
  applyAllVoices();
  return true;
}

bool synthSetSection(Section section, const ModSection &value) {
  if (static_cast<uint8_t>(section) >= SECTION_COUNT || !sectionValid(section, value)) {
    return false;
  }
  settings.sections[static_cast<uint8_t>(section)] = value;
  ++changeCount;
  applyShapes();
  applyAllVoices();  // held notes pick up the change immediately
  return true;
}

protocol::Status synthLoadRecording(Section section, const char *name) {
  const uint8_t s = static_cast<uint8_t>(section);
  if (s >= SECTION_COUNT) {
    return protocol::Status::BadRequest;
  }
  // Detach every voice before overwriting the buffer it reads.
  for (int i = 0; i < VOICE_COUNT; ++i) {
    samplers[s][i].setData(nullptr, 0);
  }
  settings.recordingSamples[s] = 0;
  memset(settings.recordingNames[s], 0, protocol::NAME_LENGTH);
  uint32_t length = 0;
  const protocol::Status status =
      recorderLoadSamples(name, sectionSamples[s], MAX_RECORDING_SAMPLES, length);
  if (status == protocol::Status::Ok) {
    // Scale the peak to full scale, so Amplitude sets the recording's peak
    // (the microphone records at only a few percent of full scale).
    int32_t peak = 1;
    for (uint32_t i = 0; i < length; ++i) {
      peak = max(peak, abs(static_cast<int32_t>(sectionSamples[s][i])));
    }
    for (uint32_t i = 0; i < length; ++i) {
      sectionSamples[s][i] = static_cast<int16_t>(sectionSamples[s][i] * 32767 / peak);
    }
    settings.recordingSamples[s] = length;
    memcpy(settings.recordingNames[s], name, strnlen(name, protocol::NAME_LENGTH - 1));
  } else if (settings.sections[s].shape == Shape::Recording) {
    settings.sections[s].shape = Shape::Sine;  // nothing to play any more
  }
  ++changeCount;
  applyShapes();
  applyAllVoices();
  return status;
}

bool synthSetEnvelope(float attackMs, float decayMs, float sustain, float releaseMs) {
  if (!adsrValid(attackMs, decayMs, sustain, releaseMs)) {
    return false;
  }
  settings.attackMs = attackMs;
  settings.decayMs = decayMs;
  settings.sustain = sustain;
  settings.releaseMs = releaseMs;
  ++changeCount;
  AudioNoInterrupts();
  for (AudioEffectEnvelope &envelope : voiceEnvelopes) {
    envelope.attack(attackMs);
    envelope.decay(decayMs);
    envelope.sustain(sustain);
    envelope.release(releaseMs);
  }
  AudioInterrupts();
  return true;
}

bool synthSetFilter(const FilterSettings &f) {
  if (static_cast<uint8_t>(f.type) >= FILTER_TYPE_COUNT ||
      !inRange(f.cutoffHz, MIN_CUTOFF_HZ, MAX_CUTOFF_HZ) || !inRange(f.resonance, 0.0f, 1.0f) ||
      !inRange(f.keyTrack, 0.0f, 1.0f) ||
      !inRange(f.envOctaves, -MAX_FILTER_ENV_OCTAVES, MAX_FILTER_ENV_OCTAVES) ||
      !inRange(f.velocity, 0.0f, 1.0f) ||
      !adsrValid(f.attackMs, f.decayMs, f.sustain, f.releaseMs)) {
    return false;
  }
  settings.filter = f;
  ++changeCount;
  applyFilterShape();
  applyFilterRouting();
  applyAllVoices();
  return true;
}

bool synthSetMaster(const MasterSettings &m) {
  if (!inRange(m.volume, 0.0f, 1.0f) || !inRange(m.ceilingDb, -24.0f, 0.0f) ||
      !inRange(m.chorusRateHz, 0.05f, 5.0f) || !inRange(m.chorusDepth, 0.0f, 1.0f) ||
      !inRange(m.chorusMix, 0.0f, 1.0f) || !inRange(m.delayMs, 10.0f, 1000.0f) ||
      (m.delayPingPong && m.delayMs > 500.0f) || !inRange(m.delayFeedback, 0.0f, 0.95f) ||
      !inRange(m.delayTone, 0.0f, 1.0f) || !inRange(m.delayMix, 0.0f, 1.0f) ||
      !inRange(m.reverbSize, 0.0f, 1.0f) || !inRange(m.reverbDamping, 0.0f, 1.0f) ||
      !inRange(m.reverbMix, 0.0f, 1.0f)) {
    return false;
  }
  settings.master = m;
  ++changeCount;
  masterBus.configure(m);
  return true;
}

bool synthSetCrusher(const CrusherSettings &c) {
  if (!inRange(c.bits, 1.0f, 16.0f) || !inRange(c.rateHz, 1000.0f, 44100.0f) ||
      !inRange(c.drive, 0.0f, 1.0f) || !inRange(c.mix, 0.0f, 1.0f)) {
    return false;
  }
  settings.crusher = c;
  ++changeCount;
  masterBus.configureCrusher(c);
  return true;
}

const SynthSettings &synthSettings() {
  return settings;
}

void synthSettingsToWire(protocol::SettingsBody &body) {
  toWire(settings, body);
  sequencerToWire(body, false);
}

void synthDefaultsToWire(protocol::SettingsBody &body) {
  toWire(DEFAULTS, body);
  sequencerToWire(body, true);
}

FilterSettings synthFilterFromWire(const protocol::FilterWire &w) {
  return {static_cast<FilterType>(w.type), w.cutoffHz, w.resonance, w.keyTrack,
          w.envOctaves, w.velocity, w.attackMs, w.decayMs, w.sustain, w.releaseMs};
}

MasterSettings synthMasterFromWire(const protocol::MasterWire &w) {
  return {w.volume,       w.dcBlock != 0,  w.limiter != 0,  w.ceilingDb,
          w.chorusOn != 0, w.chorusRateHz, w.chorusDepth,   w.chorusMix,
          w.delayOn != 0, w.delayMs,       w.delayFeedback, w.delayTone,
          w.delayMix,     w.delayPingPong != 0, w.reverbOn != 0, w.reverbSize,
          w.reverbDamping, w.reverbMix};
}

CrusherSettings synthCrusherFromWire(const protocol::CrusherWire &w) {
  return {w.on != 0, w.bits, w.rateHz, w.drive, w.mix};
}

ModSection synthSectionFromWire(
const protocol::ModSectionWire &w) {
  return {w.enabled != 0,  static_cast<Shape>(w.shape), w.frequencyFromMidi != 0,
          w.frequency,     static_cast<LevelSource>(w.levelSource), w.level,
          w.offset,        w.symmetry,                  w.phaseDegrees};
}

uint32_t synthChangeCount() {
  return changeCount;
}

void synthVoiceMasks(uint8_t &sounding, uint8_t &held) {
  sounding = 0;
  held = 0;
  for (int i = 0; i < VOICE_COUNT; ++i) {
    if (voiceEnvelopes[i].isActive()) {
      sounding |= 1 << i;
    }
    if (voices[i].held || voices[i].sustained) {
      held |= 1 << i;
    }
  }
}
