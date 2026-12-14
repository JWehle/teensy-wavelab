#include "sequencer.h"

#include "synth.h"

namespace {

constexpr uint8_t NONE = 0xFF;
constexpr uint8_t STEPS_PER_BEAT[DIVISION_COUNT] = {1, 2, 3, 4, 6, 8};
constexpr uint32_t MIN_GATE_US = 2000;
constexpr uint8_t MAX_ARP_KEYS = 16;
constexpr uint8_t MAX_ARP_OCTAVES = 4;

const TempoSettings DEFAULT_TEMPO = {120.0f, 0.0f};
const ArpSettings DEFAULT_ARP = {false, ArpMode::Up, 1, 3, 0.5f, false};
// A C minor pentatonic bass riff in sixteenths.
const SequencerSettings DEFAULT_PATTERN = {
    16, 3, 0.5f, false,
    {{true, 48, 120}, {false, 48, 90}, {true, 60, 90}, {true, 58, 80},
     {true, 55, 110}, {false, 55, 90}, {true, 63, 90}, {true, 60, 80},
     {true, 46, 120}, {false, 46, 90}, {true, 58, 90}, {true, 55, 80},
     {true, 51, 100}, {true, 53, 90}, {true, 55, 95}, {true, 58, 100}}};

TempoSettings tempo = DEFAULT_TEMPO;
ArpSettings arpSettings = DEFAULT_ARP;
SequencerSettings pattern = DEFAULT_PATTERN;
uint32_t changeCount = 0;

// Where each key's note-on went, so its note-off follows it.
enum class Route : uint8_t { Direct, Arp, Transpose };
Route routes[128] = {};
bool pedal = false;

bool due(uint32_t at, uint32_t now) {
  return static_cast<int32_t>(now - at) >= 0;
}

double stepUsFor(uint8_t division) {
  return 60e6 / (tempo.bpm * STEPS_PER_BEAT[division]);
}

// Step k plays at origin + k steps, every odd step late by the swing. The
// times are computed from the step number, so they never drift.
struct Clock {
  uint32_t origin = 0;
  uint32_t count = 0;  // the next step's number
  double stepUs = 125000.0;

  uint32_t at(uint32_t k) const {
    double offset = k * stepUs;
    if (k & 1) {
      offset += tempo.swing * stepUs;
    }
    // Wraps like micros().
    return origin + static_cast<uint32_t>(static_cast<uint64_t>(offset + 0.5));
  }
  uint32_t next() const { return at(count); }
  // A new step length (or swing) from the next step on: that step keeps its time.
  void retime(double newStepUs, uint32_t nextAt) {
    stepUs = newStepUs;
    origin = 0;
    origin = nextAt - at(count);
  }
  // Moves past the step just played, skipping any missed while loop() stalled.
  void advance(uint32_t now) {
    ++count;
    while (due(next(), now)) {
      ++count;
    }
  }
};

// A note that is playing until its gate ends.
struct Gate {
  uint8_t note = NONE;
  uint32_t offAt = 0;

  void start(uint8_t n, uint8_t velocity, uint32_t now, float gate, double stepUs) {
    end();
    synthNoteOn(n, velocity);
    note = n;
    offAt = now + max(static_cast<uint32_t>(gate * stepUs), MIN_GATE_US);
  }
  void end() {
    if (note != NONE) {
      synthNoteOff(note);
      note = NONE;
    }
  }
  void service(uint32_t now) {
    if (note != NONE && due(offAt, now)) {
      end();
    }
  }
};

struct ArpState {
  uint8_t keys[MAX_ARP_KEYS];  // in the order played
  uint8_t velocities[MAX_ARP_KEYS];
  uint8_t keyCount = 0;
  bool down[128] = {};     // keys physically held
  uint8_t downCount = 0;
  bool running = false;
  uint8_t last = NONE;     // the last note played
  bool rising = true;      // up-down: the direction
  uint32_t position = 0;   // as played: the next index
  Clock clock;
  Gate gate;
} arp;

struct SequencerState {
  bool running = false;
  uint8_t next = 0;        // the step index to play next
  uint8_t current = NONE;  // the step index playing
  uint32_t currentAt = 0;  // when the current step was due
  bool skipNext = false;   // the next step was just recorded and is already sounding
  int8_t transpose = 0;
  Clock clock;
  Gate gate;
} seq;

struct RecordState {
  bool on = false;
  uint8_t cursor = 0;    // step recording: the step the next key fills
  bool changed = false;  // the pattern changed since sequencerTakeRecorded()
} rec;

// The arpeggio: each held key in each octave, with its key's velocity.
struct Entry {
  uint8_t note;
  uint8_t velocity;
};
constexpr size_t MAX_ENTRIES = MAX_ARP_KEYS * MAX_ARP_OCTAVES;

size_t buildArpeggio(Entry (&out)[MAX_ENTRIES], bool sorted) {
  size_t n = 0;
  for (uint8_t o = 0; o < arpSettings.octaves; ++o) {
    for (uint8_t k = 0; k < arp.keyCount; ++k) {
      const int note = arp.keys[k] + 12 * o;
      if (note <= 127) {
        out[n++] = {static_cast<uint8_t>(note), arp.velocities[k]};
      }
    }
  }
  if (sorted) {
    for (size_t i = 1; i < n; ++i) {  // insertion sort, then drop repeats
      const Entry e = out[i];
      size_t j = i;
      for (; j > 0 && out[j - 1].note > e.note; --j) {
        out[j] = out[j - 1];
      }
      out[j] = e;
    }
    size_t unique = 0;
    for (size_t i = 0; i < n; ++i) {
      if (unique == 0 || out[unique - 1].note != out[i].note) {
        out[unique++] = out[i];
      }
    }
    n = unique;
  }
  return n;
}

// The next note after the last one played. Up, down and up-down move from the
// last note's pitch, so keys added or released mid-arpeggio don't make it jump.
bool nextArpNote(Entry &chosen) {
  Entry e[MAX_ENTRIES];
  const ArpMode mode = arpSettings.mode;
  const size_t n = buildArpeggio(e, mode != ArpMode::AsPlayed);
  if (n == 0) {
    return false;
  }
  const uint8_t last = arp.last;
  auto above = [&](int &index) {
    for (size_t i = 0; i < n; ++i) {
      if (last == NONE || e[i].note > last) {
        index = i;
        return true;
      }
    }
    return false;
  };
  auto below = [&](int &index) {
    for (int i = static_cast<int>(n) - 1; i >= 0; --i) {
      if (last == NONE || e[i].note < last) {
        index = i;
        return true;
      }
    }
    return false;
  };
  int index = 0;
  switch (mode) {
    case ArpMode::Up:
      if (!above(index)) {
        index = 0;
      }
      break;
    case ArpMode::Down:
      if (!below(index)) {
        index = n - 1;
      }
      break;
    case ArpMode::UpDown:
      if (arp.rising ? !above(index) : !below(index)) {
        arp.rising = !arp.rising;  // turn at the top or bottom
        if (arp.rising ? !above(index) : !below(index)) {
          index = 0;  // a single note
        }
      }
      break;
    case ArpMode::Random:
      index = random(n);
      if (n > 1 && e[index].note == last) {
        index = (index + 1 + random(n - 1)) % n;
      }
      break;
    case ArpMode::AsPlayed:
      index = arp.position++ % n;
      break;
  }
  chosen = e[index];
  return true;
}

void arpPlayStep(uint32_t now) {
  Entry next;
  if (!nextArpNote(next)) {
    arp.running = false;
    return;
  }
  arp.gate.start(next.note, next.velocity, now, arpSettings.gate, arp.clock.stepUs);
  arp.last = next.note;
}

void arpStart() {
  const uint32_t now = micros();
  arp.running = true;
  arp.last = NONE;
  arp.rising = true;
  arp.position = 0;
  arp.clock.stepUs = stepUsFor(arpSettings.division);
  if (seq.running) {
    // Join the sequencer's beat: wait for the next step of the arpeggiator's
    // own division, counted from the sequencer's start.
    arp.clock.origin = seq.clock.origin;
    // The estimate's step is at most now (swing only delays steps).
    arp.clock.count = static_cast<uint32_t>((now - seq.clock.origin) / arp.clock.stepUs);
    while (due(arp.clock.next(), now)) {
      ++arp.clock.count;
    }
    return;
  }
  // Nothing to keep time with: the first note plays now, as a key would.
  arp.clock.origin = now;
  arp.clock.count = 0;
  arpPlayStep(now);
  arp.clock.advance(now);
}

void arpStop() {
  arp.running = false;  // the last note still ends at its gate
}

void arpRemove(uint8_t note) {
  for (uint8_t k = 0; k < arp.keyCount; ++k) {
    if (arp.keys[k] == note) {
      memmove(&arp.keys[k], &arp.keys[k + 1], arp.keyCount - k - 1);
      memmove(&arp.velocities[k], &arp.velocities[k + 1], arp.keyCount - k - 1);
      --arp.keyCount;
      return;
    }
  }
}

// Drops the keys no longer held, unless latch or the pedal holds them.
void arpDropReleased() {
  if (arpSettings.latch || pedal) {
    return;
  }
  for (int k = arp.keyCount - 1; k >= 0; --k) {
    if (!arp.down[arp.keys[k]]) {
      arpRemove(arp.keys[k]);
    }
  }
  if (arp.keyCount == 0) {
    arpStop();
  }
}

void arpKeyDown(uint8_t note, uint8_t velocity) {
  if (arp.downCount == 0 && arpSettings.latch && !pedal) {
    arp.keyCount = 0;  // a new chord after letting go replaces the latched one
  }
  if (!arp.down[note]) {
    arp.down[note] = true;
    ++arp.downCount;
  }
  arpRemove(note);  // a repeated key moves to the end of the played order
  if (arp.keyCount < MAX_ARP_KEYS) {
    arp.keys[arp.keyCount] = note;
    arp.velocities[arp.keyCount] = velocity;
    ++arp.keyCount;
  }
  if (!arp.running) {
    arpStart();
  }
}

void arpKeyUp(uint8_t note) {
  if (!arp.down[note]) {
    return;
  }
  arp.down[note] = false;
  --arp.downCount;
  arpDropReleased();
}

void arpClear() {
  arpStop();
  arp.gate.end();
  arp.keyCount = 0;
  arp.downCount = 0;
  memset(arp.down, 0, sizeof(arp.down));
}

void seqPlayStep(uint32_t now) {
  seq.current = seq.next;
  seq.next = (seq.next + 1) % pattern.length;
  const SequencerStep &step = pattern.steps[seq.current];
  seq.gate.end();
  const bool skip = seq.skipNext;
  seq.skipNext = false;
  if (step.on && !skip) {
    const int note = constrain(step.note + seq.transpose, 0, 127);
    seq.gate.start(static_cast<uint8_t>(note), step.velocity, now, pattern.gate,
                   seq.clock.stepUs);
  }
}

void recordChanged() {
  rec.changed = true;
  ++changeCount;
}

// Step recording: fills the step at the cursor and moves on. The pattern
// becomes the steps recorded so far; a full pattern ends the recording.
void recordStep(const SequencerStep &step) {
  pattern.steps[rec.cursor] = step;
  ++rec.cursor;
  pattern.length = rec.cursor;
  recordChanged();
  if (rec.cursor >= protocol::SEQUENCER_STEPS) {
    rec.on = false;
  }
}

// Live recording: the step nearest to now, the one playing or the next one.
// A key pressed just before a step lands on it, and that step then stays
// quiet once: the key is already sounding.
uint8_t nearestStep(uint32_t now, bool &isNext) {
  if (seq.current == NONE) {
    isNext = true;
    return seq.next;
  }
  const uint32_t sinceCurrent = now - seq.currentAt;
  const uint32_t untilNext = seq.clock.next() - now;
  isNext = static_cast<int32_t>(untilNext) >= 0 && untilNext < sinceCurrent;
  return isNext ? seq.next : seq.current;
}

void recordNote(uint8_t note, uint8_t velocity) {
  if (!seq.running) {
    recordStep({true, note, velocity});
    return;
  }
  bool isNext;
  const uint8_t index = nearestStep(micros(), isNext);
  pattern.steps[index] = {true, note, velocity};
  if (isNext) {
    seq.skipNext = true;
  }
  recordChanged();
}

bool inRange(float value, float low, float high) {
  return value >= low && value <= high;  // false for NaN
}

}  // namespace

void playNoteOn(uint8_t note, uint8_t velocity) {
  if (rec.on) {
    // Recording: the key plays as it is, and goes into the pattern.
    routes[note] = Route::Direct;
    synthNoteOn(note, velocity);
    recordNote(note, velocity);
  } else if (seq.running && pattern.keyTranspose) {
    seq.transpose = static_cast<int8_t>(note - 60);  // heard from the next step
    routes[note] = Route::Transpose;
  } else if (arpSettings.enabled) {
    routes[note] = Route::Arp;
    arpKeyDown(note, velocity);
  } else {
    routes[note] = Route::Direct;
    synthNoteOn(note, velocity);
  }
}

void playNoteOff(uint8_t note) {
  switch (routes[note]) {
    case Route::Direct:
      synthNoteOff(note);
      break;
    case Route::Arp:
      arpKeyUp(note);
      break;
    case Route::Transpose:
      break;
  }
  routes[note] = Route::Direct;
}

void playSustain(bool down) {
  pedal = down;
  if (arpSettings.enabled) {
    if (!down) {
      arpDropReleased();
    }
  } else {
    synthSustain(down);
  }
}

void playAllNotesOff() {
  seq.running = false;
  rec.on = false;
  seq.gate.end();
  arpClear();
  memset(routes, 0, sizeof(routes));
  synthAllNotesOff();
}

void sequencerService() {
  const uint32_t now = micros();
  // Gates first, so a note repeated on the next step restarts.
  seq.gate.service(now);
  arp.gate.service(now);
  if (seq.running && due(seq.clock.next(), now)) {
    seq.currentAt = seq.clock.next();
    seqPlayStep(now);
    seq.clock.advance(now);
  }
  if (arp.running && due(arp.clock.next(), now)) {
    arpPlayStep(now);
    arp.clock.advance(now);
  }
}

void sequencerRun(bool run) {
  if (run == seq.running) {
    return;
  }
  seq.gate.end();
  seq.running = run;
  if (!run) {
    rec.on = false;  // stopping ends a live recording
  }
  if (run) {
    seq.transpose = 0;
    seq.next = 0;
    seq.current = NONE;
    seq.skipNext = false;
    seq.clock.origin = micros();
    seq.clock.count = 0;
    seq.clock.stepUs = stepUsFor(pattern.division);
    sequencerService();  // the first step plays now
  }
}

bool sequencerRecord(RecordAction action) {
  switch (action) {
    case RecordAction::Stop:
      rec.on = false;
      return true;
    case RecordAction::Start:
      rec.on = true;
      rec.cursor = 0;  // step recording starts a new pattern from step 1
      return true;
    case RecordAction::Rest:
      if (!rec.on) {
        return false;
      }
      if (seq.running) {
        // Live: silences the nearest step.
        bool isNext;
        pattern.steps[nearestStep(micros(), isNext)].on = false;
        recordChanged();
      } else {
        const SequencerStep &previous = pattern.steps[rec.cursor > 0 ? rec.cursor - 1 : 0];
        recordStep({false, previous.note, previous.velocity});
      }
      return true;
    case RecordAction::Back:
      if (!rec.on || seq.running) {
        return false;
      }
      if (rec.cursor > 0) {
        --rec.cursor;
        pattern.length = rec.cursor > 0 ? rec.cursor : 1;

        if (rec.cursor == 0) {
          pattern.steps[0].on = false;
        }
        recordChanged();
      }
      return true;
  }
  return false;
}

uint8_t sequencerRecordState() {
  return rec.on ? (seq.running ? 2 : 1) : 0;
}

uint8_t sequencerRecordCursor() {
  return rec.cursor;
}

bool sequencerTakeRecorded() {
  const bool changed = rec.changed;
  rec.changed = false;
  return changed;
}

uint8_t sequencerStep() {
  return seq.running ? seq.current : NONE;
}

uint8_t arpNote() {
  return arp.gate.note;
}

bool sequencerSetTempo(const TempoSettings &t) {
  if (!inRange(t.bpm, 30.0f, 300.0f) || !inRange(t.swing, 0.0f, 0.5f)) {
    return false;
  }
  const uint32_t arpNext = arp.clock.next();
  const uint32_t seqNext = seq.clock.next();
  tempo = t;
  arp.clock.retime(stepUsFor(arpSettings.division), arpNext);
  seq.clock.retime(stepUsFor(pattern.division), seqNext);
  ++changeCount;
  return true;
}

bool sequencerSetArp(const ArpSettings &a) {
  if (static_cast<uint8_t>(a.mode) >= ARP_MODE_COUNT || a.octaves < 1 ||
      a.octaves > MAX_ARP_OCTAVES || a.division >= DIVISION_COUNT ||
      !inRange(a.gate, 0.05f, 1.0f)) {
    return false;
  }
  const bool wasEnabled = arpSettings.enabled;
  const uint32_t arpNext = arp.clock.next();
  arpSettings = a;
  arp.clock.retime(stepUsFor(a.division), arpNext);
  if (wasEnabled && !a.enabled) {
    arpClear();
    synthSustain(pedal);  // the pedal goes back to the synth
  } else if (!wasEnabled && a.enabled) {
    synthSustain(false);  // the pedal now holds the arpeggio
  } else if (a.enabled) {
    arpDropReleased();  // latch may have been turned off
  }
  ++changeCount;
  return true;
}

bool sequencerSetPattern(const SequencerSettings &p) {
  if (p.length < 1 || p.length > protocol::SEQUENCER_STEPS || p.division >= DIVISION_COUNT ||
      !inRange(p.gate, 0.05f, 1.0f)) {
    return false;
  }
  for (const SequencerStep &step : p.steps) {
    if (step.note > 127 || step.velocity < 1 || step.velocity > 127) {
      return false;
    }
  }
  const uint32_t seqNext = seq.clock.next();
  pattern = p;
  seq.clock.retime(stepUsFor(p.division), seqNext);
  seq.next %= p.length;
  if (seq.current != NONE && seq.current >= p.length) {
    seq.current = NONE;
  }
  rec.cursor = min(rec.cursor, p.length);
  ++changeCount;
  return true;
}

TempoSettings tempoFromWire(const protocol::TempoWire &w) {
  return {w.bpm, w.swing};
}

ArpSettings arpFromWire(const protocol::ArpWire &w) {
  return {w.enabled != 0, static_cast<ArpMode>(w.mode), w.octaves, w.division, w.gate,
          w.latch != 0};
}

SequencerSettings patternFromWire(const protocol::SequencerWire &w) {
  SequencerSettings p = {w.length, w.division, w.gate, w.keyTranspose != 0, {}};
  for (size_t i = 0; i < protocol::SEQUENCER_STEPS; ++i) {
    p.steps[i] = {w.steps[i].on != 0, w.steps[i].note, w.steps[i].velocity};
  }
  return p;
}

void sequencerToWire(protocol::SettingsBody &body, bool defaults) {
  const TempoSettings &t = defaults ? DEFAULT_TEMPO : tempo;
  const ArpSettings &a = defaults ? DEFAULT_ARP : arpSettings;
  const SequencerSettings &p = defaults ? DEFAULT_PATTERN : pattern;
  body.tempo = {t.bpm, t.swing};
  body.arp = {a.enabled, static_cast<uint8_t>(a.mode), a.octaves, a.division, a.gate, a.latch};
  body.sequencer.length = p.length;
  body.sequencer.division = p.division;
  body.sequencer.gate = p.gate;
  body.sequencer.keyTranspose = p.keyTranspose;
  for (size_t i = 0; i < protocol::SEQUENCER_STEPS; ++i) {
    body.sequencer.steps[i] = {p.steps[i].on, p.steps[i].note, p.steps[i].velocity};
  }
}

uint32_t sequencerChangeCount() {
  return changeCount;
}
