#include "presets.h"

#include <SD.h>

#include "recorder.h"
#include "sequencer.h"
#include "synth.h"

namespace {

using protocol::Status;

constexpr char FOLDER[] = "/presets";
constexpr char EXTENSION[] = ".tsp";
constexpr char AUTOSAVE_NAME[] = ".last";  // hidden from the preset list
constexpr size_t MAX_NAME = 31;
constexpr size_t PATH_LENGTH = sizeof(FOLDER) + 1 + MAX_NAME + sizeof(EXTENSION);
// Saves this long after the last change, so dragging a slider writes once.
constexpr uint32_t AUTOSAVE_DELAY_MS = 2000;

constexpr char MAGIC[4] = {'T', 'S', 'L', 'P'};
constexpr uint16_t FILE_VERSION = 1;

// The file is the Settings event body (see PROTOCOL.md) with a header and a
// checksum. The body only ever grows at its end, so an older, shorter body
// still loads: the fields it lacks take their power-up defaults.
constexpr uint16_t OLDEST_BODY_SIZE = 214;  // before the filter and full ADSR
struct __attribute__((packed)) PresetFile {
  char magic[4];
  uint16_t version;
  uint16_t bodySize;
  protocol::SettingsBody body;
  uint32_t checksum;
};

uint32_t savedCount = 0;  // changeCount() when last autosaved
uint32_t seenCount = 0;
uint32_t changedAt = 0;

uint32_t changeCount() {
  return synthChangeCount() + sequencerChangeCount();
}

// FNV-1a.
uint32_t checksumOf(const void *data, size_t length) {
  const auto *bytes = static_cast<const uint8_t *>(data);
  uint32_t hash = 2166136261u;
  for (size_t i = 0; i < length; ++i) {
    hash = (hash ^ bytes[i]) * 16777619u;
  }
  return hash;
}

// Preset names: 1-31 letters, digits, spaces, '-', '_', '(' or ')'; not
// starting with a space.
bool validName(const char *raw, char *name) {
  const size_t length = strnlen(raw, protocol::NAME_LENGTH);
  if (length == 0 || length > MAX_NAME || raw[0] == ' ') {
    return false;
  }
  for (size_t i = 0; i < length; ++i) {
    const char c = raw[i];
    if (!isalnum(static_cast<unsigned char>(c)) && strchr(" -_()", c) == nullptr) {
      return false;
    }
  }
  memcpy(name, raw, length + 1);
  return true;
}

void makePath(const char *name, char (&path)[PATH_LENGTH]) {
  snprintf(path, sizeof(path), "%s/%.31s%s", FOLDER, name, EXTENSION);  // %.31s: MAX_NAME
}

bool cardReady() {
  if (!recorderCardPresent()) {
    return false;
  }
  if (!SD.exists(FOLDER)) {
    SD.mkdir(FOLDER);
  }
  return true;
}

Status writePreset(const char *name) {
  if (!cardReady()) {
    return Status::NoCard;
  }
  static PresetFile file;
  memcpy(file.magic, MAGIC, sizeof(MAGIC));
  file.version = FILE_VERSION;
  file.bodySize = sizeof(file.body);
  synthSettingsToWire(file.body);
  file.checksum = checksumOf(&file, offsetof(PresetFile, checksum));
  char path[PATH_LENGTH];
  makePath(name, path);
  // Overwrite in place: the file keeps its cluster, so the card only
  // rewrites one data sector and the directory entry (truncating would also
  // free and reallocate the cluster, roughly doubling the time loop() waits).
  FsFile out = SD.sdfs.open(path, O_RDWR | O_CREAT);
  if (!out) {
    return Status::Failed;
  }
  bool ok = out.write(&file, sizeof(file)) == sizeof(file);
  if (ok && out.fileSize() > sizeof(file)) {
    ok = out.truncate(sizeof(file));
  }
  out.close();
  return ok ? Status::Ok : Status::Failed;
}

// Applies a stored preset: envelope and MIDI options, then each column's
// recording (reloaded only if a different one is loaded), then the columns.
Status applyPreset(const protocol::SettingsBody &body) {
  bool ok = synthSetEnvelope(body.attackMs, body.decayMs, body.sustain, body.releaseMs);
  ok = synthSetFilter(synthFilterFromWire(body.filter)) && ok;
  ok = synthSetMaster(synthMasterFromWire(body.master)) && ok;
  ok = synthSetCrusher(synthCrusherFromWire(body.crusher)) && ok;

  ok = synthSetMidiOptions(body.bendRangeSemitones, body.midiChannel) && ok;
  ok = sequencerSetTempo(tempoFromWire(body.tempo)) && ok;
  ok = sequencerSetArp(arpFromWire(body.arp)) && ok;
  ok = sequencerSetPattern(patternFromWire(body.sequencer)) && ok;
  for (uint8_t s = 0; s < SECTION_COUNT; ++s) {
    const auto section = static_cast<Section>(s);
    char recording[protocol::NAME_LENGTH];
    memcpy(recording, body.recordingNames[s], sizeof(recording));
    recording[sizeof(recording) - 1] = '\0';
    if (recording[0] != '\0' && strcmp(recording, synthSettings().recordingNames[s]) != 0) {
      synthLoadRecording(section, recording);  // on failure the column has none
    }
    ModSection value = synthSectionFromWire(body.sections[s]);
    if (value.shape == Shape::Recording && synthSettings().recordingSamples[s] < 2) {
      value.shape = Shape::Sine;  // its recording is gone from the card
    }
    ok = synthSetSection(section, value) && ok;
  }
  return ok ? Status::Ok : Status::Failed;
}

Status readPreset(const char *name) {
  if (!cardReady()) {
    return Status::NoCard;
  }
  char path[PATH_LENGTH];
  makePath(name, path);
  FsFile in = SD.sdfs.open(path, O_RDONLY);
  if (!in) {
    return Status::NotFound;
  }
  // header (8 bytes), body, checksum
  static uint8_t raw[sizeof(PresetFile)];
  const int length = in.read(raw, sizeof(raw));
  in.close();
  constexpr size_t HEADER = offsetof(PresetFile, body);
  uint16_t version = 0;
  uint16_t bodySize = 0;
  if (length >= static_cast<int>(HEADER)) {
    memcpy(&version, raw + offsetof(PresetFile, version), sizeof(version));
    memcpy(&bodySize, raw + offsetof(PresetFile, bodySize), sizeof(bodySize));
  }
  uint32_t checksum = 0;
  const bool shaped = length >= static_cast<int>(HEADER) && memcmp(raw, MAGIC, 4) == 0 &&
                      version == FILE_VERSION && bodySize >= OLDEST_BODY_SIZE &&
                      bodySize <= sizeof(protocol::SettingsBody) &&
                      static_cast<size_t>(length) == HEADER + bodySize + sizeof(checksum);
  if (shaped) {
    memcpy(&checksum, raw + HEADER + bodySize, sizeof(checksum));
  }
  if (!shaped || checksum != checksumOf(raw, HEADER + bodySize)) {
    return Status::BadRequest;  // not a preset, damaged, or from a newer firmware
  }
  static protocol::SettingsBody body;
  synthDefaultsToWire(body);
  memcpy(&body, raw + HEADER, bodySize);
  return applyPreset(body);
}

}  // namespace

void presetsSetup() {
  readPreset(AUTOSAVE_NAME);  // nothing to do if there's no card or no file
  savedCount = seenCount = changeCount();
}

void presetsService() {
  const uint32_t count = changeCount();
  if (count == savedCount) {
    return;
  }
  if (count != seenCount) {
    seenCount = count;
    changedAt = millis();
    return;
  }
  // Wait for the settings to settle, and leave the card to the recorder
  // while it records or plays. The write holds up MIDI handling for about
  // 6 ms, so it also waits until nothing has been played for a while.
  uint8_t sounding, held;
  synthVoiceMasks(sounding, held);
  if (millis() - changedAt < AUTOSAVE_DELAY_MS || recorderMode() != RecorderMode::Idle ||
      sounding || held || millis() - synthLastNoteAt() < AUTOSAVE_DELAY_MS) {
    return;
  }
  savedCount = count;  // also on failure: try again after the next change
  writePreset(AUTOSAVE_NAME);
}

Status presetSave(const char *rawName) {
  char name[protocol::NAME_LENGTH];
  if (!validName(rawName, name)) {
    return Status::BadRequest;
  }
  return writePreset(name);
}

Status presetLoad(const char *rawName) {
  char name[protocol::NAME_LENGTH];
  if (!validName(rawName, name)) {
    return Status::BadRequest;
  }
  return readPreset(name);
}

Status presetDelete(const char *rawName) {
  char name[protocol::NAME_LENGTH];
  if (!validName(rawName, name)) {
    return Status::BadRequest;
  }
  if (!cardReady()) {
    return Status::NoCard;
  }
  char path[PATH_LENGTH];
  makePath(name, path);
  return SD.remove(path) ? Status::Ok : Status::NotFound;
}

Status presetList() {
  protocol::PresetListEndBody end = {};
  if (!cardReady()) {
    protocol::sendBody(protocol::Event::PresetListEnd, end);
    return Status::Ok;  // the empty, card-less list is the answer
  }
  end.cardPresent = 1;
  FsFile folder = SD.sdfs.open(FOLDER, O_RDONLY);
  FsFile entry;
  constexpr size_t EXTENSION_LENGTH = sizeof(EXTENSION) - 1;
  while (folder && entry.openNext(&folder, O_RDONLY)) {
    char name[protocol::NAME_LENGTH + EXTENSION_LENGTH] = {};
    entry.getName(name, sizeof(name));
    const size_t length = strlen(name);
    // Skip names too long to load (copied onto the card by hand).
    if (!entry.isDir() && name[0] != '.' && length > EXTENSION_LENGTH &&
        length - EXTENSION_LENGTH <= MAX_NAME &&
        strcasecmp(name + length - EXTENSION_LENGTH, EXTENSION) == 0) {
      protocol::FileNameBody body = {};
      memcpy(body.name, name, length - EXTENSION_LENGTH);
      protocol::sendBody(protocol::Event::PresetEntry, body);
      ++end.count;
    }
    entry.close();
  }
  protocol::sendBody(protocol::Event::PresetListEnd, end);
  return Status::Ok;
}
