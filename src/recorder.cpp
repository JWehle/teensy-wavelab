#include "recorder.h"

#include <SD.h>

#include "audio_system.h"

namespace {

using protocol::RecordingResult;
using protocol::Status;

constexpr char FOLDER[] = "/recordings";
constexpr size_t PATH_LENGTH = sizeof(FOLDER) + 1 + protocol::NAME_LENGTH;
constexpr uint32_t SAMPLE_RATE = 44100;

// 1.5 s of audio between the audio interrupt and the card: covers the
// longest write stalls SD cards are allowed (~250 ms) several times over, and
// the ~0.6 s space reservation at the start of a recording.
constexpr uint32_t RING_SAMPLES = 65536;
// Samples per SD transfer. 8 KB writes at 512-byte-aligned offsets are the
// card's fast path.
constexpr uint32_t IO_SAMPLES = 4096;
// WAV header padded to one sector, so audio data starts sector-aligned.
constexpr uint32_t HEADER_BYTES = 512;
constexpr uint32_t MAX_DURATION_MS = 12UL * 3600 * 1000;  // WAV files top out near 13.5 h
// Open-ended recordings preallocate this much contiguous space (trimmed at
// the end), which keeps write times short and even.
constexpr uint32_t PREALLOCATE_SECONDS = 600;
constexpr uint32_t MIC_TIMEOUT_MS = 1000;
constexpr uint32_t HEADER_UPDATE_MS = 5000;  // keeps a file usable after power loss
constexpr int DOWNLOAD_CHUNKS_PER_LOOP = 8;

// The INMP441 records quietly (a whistle peaks around 5% of full scale), so
// playback boosts the peak to PLAYBACK_TARGET_PEAK of full scale, capped at
// PLAYBACK_MAX_GAIN so near-silence isn't amplified into hiss.
constexpr float PLAYBACK_TARGET_PEAK = 0.7f;
constexpr float PLAYBACK_MAX_GAIN = 32.0f;

DMAMEM int16_t ringStorage[RING_SAMPLES];
AudioRingBuffer ring(ringStorage, RING_SAMPLES);
// Room for IO_SAMPLES stereo frames, downmixed in place.
int16_t ioBuffer[IO_SAMPLES * 2] __attribute__((aligned(4)));

bool cardReady = false;
// Counting used space reads the card's whole allocation table (over 10 ms),
// so it's counted once when the card is mounted and then kept up to date as
// files are written and deleted (to within a cluster per file).
uint64_t usedBytes = 0;

// A recording list in progress: one entry per loop pass, so a long list
// never holds up MIDI handling.
struct Listing {
  bool active = false;
  FsFile folder;
  uint32_t count = 0;
} listing;
RecorderMode mode = RecorderMode::Idle;

struct WavInfo {
  uint32_t dataOffset;
  uint32_t dataBytes;
  uint32_t sampleRate;
  uint8_t channels;
  uint16_t peak;  // from our "tnpk" chunk; 0 if absent
};

struct Recording {
  FsFile file;
  char name[protocol::NAME_LENGTH];
  uint32_t target;  // samples; 0 = until stopped
  uint32_t written;
  uint32_t startedAt;
  uint32_t headerUpdatedAt;
  uint32_t peak;
  int16_t minimum;
  int16_t maximum;
  double sumSquares;
  bool failed;
  bool fromSynth;  // resampling: no microphone timeout
} recording;

struct Playback {
  FsFile file;
  char name[protocol::NAME_LENGTH];
  uint32_t remainingBytes;
  uint32_t samples;
  uint8_t channels;
} playback;

struct Download {
  FsFile file;
  char name[protocol::NAME_LENGTH];
  bool active;
  uint32_t offset;  // samples sent
  uint32_t remainingBytes;
  uint8_t channels;
} download;

// ----- helpers -----

void putU16(uint8_t *p, uint16_t v) { memcpy(p, &v, 2); }
void putU32(uint8_t *p, uint32_t v) { memcpy(p, &v, 4); }

struct CivilTime {
  int year;
  unsigned month, day, hour, minute, second;
};

// Seconds since 1970 -> calendar date (Howard Hinnant's civil_from_days).
CivilTime toCivil(uint32_t t) {
  const int32_t z = static_cast<int32_t>(t / 86400) + 719468;
  const int32_t era = z / 146097;
  const uint32_t doe = static_cast<uint32_t>(z - era * 146097);
  const uint32_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  const uint32_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const uint32_t mp = (5 * doy + 2) / 153;
  CivilTime c;
  c.day = doy - (153 * mp + 2) / 5 + 1;
  c.month = mp < 10 ? mp + 3 : mp - 9;
  c.year = static_cast<int>(yoe) + era * 400 + (c.month <= 2);
  const uint32_t secs = t % 86400;
  c.hour = secs / 3600;
  c.minute = secs / 60 % 60;
  c.second = secs % 60;
  return c;
}

// Calendar date -> seconds since 1970 (days_from_civil).
uint32_t fromCivil(int year, unsigned month, unsigned day, unsigned hour, unsigned minute,
                   unsigned second) {
  year -= month <= 2;
  const int era = year / 400;
  const unsigned yoe = static_cast<unsigned>(year - era * 400);
  const unsigned doy = (153 * (month > 2 ? month - 3 : month + 9) + 2) / 5 + day - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  const int32_t days = era * 146097 + static_cast<int32_t>(doe) - 719468;
  return static_cast<uint32_t>(days) * 86400 + hour * 3600 + minute * 60 + second;
}

// SdFat asks for the time whenever it stamps a file.
void fileDateTime(uint16_t *date, uint16_t *time) {
  const CivilTime c = toCivil(rtc_get());
  *date = FS_DATE(c.year, c.month, c.day);
  *time = FS_TIME(c.hour, c.minute, c.second);
}

bool ensureCard() {
  if (cardReady && !SD.mediaPresent()) {
    cardReady = false;
  }
  if (!cardReady) {
    cardReady = SD.begin(BUILTIN_SDCARD);
    if (cardReady && !SD.exists(FOLDER)) {
      SD.mkdir(FOLDER);
    }
    if (cardReady) {
      usedBytes = SD.usedSize();  // at power-up or when a card is inserted
    }
  }
  return cardReady;
}

// Copies a host-supplied name, rejecting anything that isn't a plain file name.
bool readName(const char *raw, char *name) {
  const size_t length = strnlen(raw, protocol::NAME_LENGTH);
  if (length == 0 || length == protocol::NAME_LENGTH || raw[0] == '.' ||
      strpbrk(raw, "/\\:") != nullptr) {
    return false;
  }
  memcpy(name, raw, length + 1);
  return true;
}

// name is at most NAME_LENGTH - 1 characters (see readName).
void makePath(const char *name, char (&path)[PATH_LENGTH]) {
  const size_t folderLength = sizeof(FOLDER) - 1;
  const size_t nameLength = strnlen(name, protocol::NAME_LENGTH - 1);
  memcpy(path, FOLDER, folderLength);
  path[folderLength] = '/';
  memcpy(path + folderLength + 1, name, nameLength);
  path[folderLength + 1 + nameLength] = '\0';
}

void copyName(char *destination, const char *name) {
  memset(destination, 0, protocol::NAME_LENGTH);
  memcpy(destination, name, strnlen(name, protocol::NAME_LENGTH - 1));
}

bool readWavInfo(FsFile &file, WavInfo &info) {
  uint8_t header[12];
  file.seekSet(0);
  if (file.read(header, 12) != 12 || memcmp(header, "RIFF", 4) != 0 ||
      memcmp(header + 8, "WAVE", 4) != 0) {
    return false;
  }
  const uint64_t fileSize = file.fileSize();
  bool haveFormat = false;
  info = {};
  uint64_t position = 12;
  while (position + 8 <= fileSize) {
    uint8_t chunk[8];
    file.seekSet(position);
    if (file.read(chunk, 8) != 8) {
      return false;
    }
    uint32_t size;
    memcpy(&size, chunk + 4, 4);
    if (memcmp(chunk, "fmt ", 4) == 0) {
      uint8_t format[16];
      if (size < 16 || file.read(format, 16) != 16) {
        return false;
      }
      uint16_t tag, channels, bits;
      memcpy(&tag, format, 2);
      memcpy(&channels, format + 2, 2);
      memcpy(&info.sampleRate, format + 4, 4);
      memcpy(&bits, format + 14, 2);
      // 0xFFFE is WAVE_FORMAT_EXTENSIBLE, which plain PCM files often use.
      if ((tag != 1 && tag != 0xFFFE) || bits != 16 || channels < 1 || channels > 2) {
        return false;
      }
      info.channels = channels;
      haveFormat = true;
    } else if (memcmp(chunk, "tnpk", 4) == 0 && size >= 2) {
      file.read(&info.peak, 2);
    } else if (memcmp(chunk, "data", 4) == 0) {
      if (!haveFormat) {
        return false;
      }
      info.dataOffset = position + 8;
      const uint64_t available = fileSize - info.dataOffset;
      info.dataBytes = static_cast<uint32_t>(min(static_cast<uint64_t>(size), available));
      info.dataBytes -= info.dataBytes % (2 * info.channels);
      return true;
    }
    position += 8 + size + (size & 1);
  }
  return false;
}

// Writes the 512-byte header: RIFF, fmt, our peak chunk, padding, data.
bool writeHeader(FsFile &file, uint32_t dataBytes, uint16_t peak) {
  uint8_t h[HEADER_BYTES] = {};
  memcpy(h, "RIFF", 4);
  putU32(h + 4, HEADER_BYTES - 8 + dataBytes);
  memcpy(h + 8, "WAVE", 4);
  memcpy(h + 12, "fmt ", 4);
  putU32(h + 16, 16);
  putU16(h + 20, 1);                // PCM
  putU16(h + 22, 1);                // mono
  putU32(h + 24, SAMPLE_RATE);
  putU32(h + 28, SAMPLE_RATE * 2);  // bytes per second
  putU16(h + 32, 2);                // bytes per frame
  putU16(h + 34, 16);               // bits per sample
  memcpy(h + 36, "tnpk", 4);        // peak |sample|, for playback gain
  putU32(h + 40, 4);
  putU16(h + 44, peak);
  const uint32_t padding = HEADER_BYTES - 48 - 8 - 8;
  memcpy(h + 48, "JUNK", 4);
  putU32(h + 52, padding);
  memcpy(h + HEADER_BYTES - 8, "data", 4);
  putU32(h + HEADER_BYTES - 4, dataBytes);
  return file.seekSet(0) && file.write(h, HEADER_BYTES) == HEADER_BYTES;
}

// Averages stereo frames into mono, in place. Returns the frame count.
uint32_t toMono(uint32_t bytes, uint8_t channels) {
  const uint32_t frames = bytes / (2 * channels);
  if (channels == 2) {
    for (uint32_t i = 0; i < frames; ++i) {
      ioBuffer[i] = static_cast<int16_t>((ioBuffer[2 * i] + ioBuffer[2 * i + 1]) / 2);
    }
  }
  return frames;
}

// ----- recording -----

// Moves samples from the ring to the card: whole IO blocks only, unless
// `everything`.
void flushRecording(bool everything) {
  Recording &r = recording;
  while (!r.failed) {
    const uint32_t available = ring.available();
    if (available == 0 || (!everything && available < IO_SAMPLES)) {
      return;
    }
    const uint32_t count = min(available, IO_SAMPLES);
    ring.pop(ioBuffer, count);
    for (uint32_t i = 0; i < count; ++i) {
      const int32_t s = ioBuffer[i];
      r.peak = max(r.peak, static_cast<uint32_t>(abs(s)));
      r.minimum = min(r.minimum, static_cast<int16_t>(s));
      r.maximum = max(r.maximum, static_cast<int16_t>(s));
      r.sumSquares += static_cast<double>(s) * s;
    }
    if (r.file.write(ioBuffer, count * 2) != count * 2) {
      r.failed = true;
      return;
    }
    r.written += count;
  }
}

uint16_t recordedPeak() {
  return static_cast<uint16_t>(min(recording.peak, static_cast<uint32_t>(UINT16_MAX)));
}

void finishRecording(RecordingResult result) {
  Recording &r = recording;
  sdCapture.stop();
  flushRecording(true);
  if (r.failed) {
    result = RecordingResult::CardError;
  }
  char path[PATH_LENGTH];
  makePath(r.name, path);
  if (result == RecordingResult::NoMicData || r.written == 0) {
    r.file.close();
    SD.remove(path);
  } else {
    writeHeader(r.file, r.written * 2, recordedPeak());
    r.file.truncate(HEADER_BYTES + static_cast<uint64_t>(r.written) * 2);
    usedBytes += r.file.fileSize();
    r.file.close();
  }
  mode = RecorderMode::Idle;

  protocol::RecordingDoneBody body = {};
  body.result = static_cast<uint8_t>(result);
  body.samples = r.written;
  body.peak = recordedPeak();
  body.rms = r.written ? sqrt(r.sumSquares / r.written) : 0.0f;
  body.minimum = r.written ? r.minimum : 0;
  body.maximum = r.written ? r.maximum : 0;
  body.droppedBlocks = sdCapture.droppedBlocks();
  copyName(body.name, r.name);
  protocol::sendBody(protocol::Event::RecordingDone, body);
}

void serviceRecording() {
  Recording &r = recording;
  flushRecording(false);
  if (r.failed) {
    finishRecording(RecordingResult::CardError);
  } else if (!sdCapture.isActive()) {
    finishRecording(RecordingResult::LengthReached);
  } else if (!r.fromSynth && sdCapture.captured() == 0 &&
             millis() - r.startedAt > MIC_TIMEOUT_MS) {
    finishRecording(RecordingResult::NoMicData);  // check microphone wiring
  } else if (millis() - r.headerUpdatedAt >= HEADER_UPDATE_MS) {
    // Record the length so far, so the file plays even if power is lost.
    r.headerUpdatedAt = millis();
    const uint64_t end = HEADER_BYTES + static_cast<uint64_t>(r.written) * 2;
    if (!writeHeader(r.file, r.written * 2, recordedPeak()) || !r.file.seekSet(end) ||
        !r.file.sync()) {
      r.failed = true;
    }
  }
}

// ----- playback -----

void refillPlayback() {
  Playback &p = playback;
  while (p.remainingBytes > 0 && ring.space() >= IO_SAMPLES) {
    const uint32_t want = min(p.remainingBytes, IO_SAMPLES * 2 * p.channels);
    const int got = p.file.read(ioBuffer, want);
    if (got <= 0) {
      p.remainingBytes = 0;  // read error or card removed: play what we have
      break;
    }
    ring.push(ioBuffer, toMono(got, p.channels));
    p.remainingBytes -= min(static_cast<uint32_t>(got), p.remainingBytes);
  }
  if (p.remainingBytes == 0) {
    sdPlayback.finishInput();
  }
}

// ----- download -----

void serviceDownload() {
  Download &d = download;
  struct __attribute__((packed)) Chunk {
    protocol::RecordingChunkHeader header;
    int16_t samples[protocol::RECORDING_CHUNK_SAMPLES];
  };
  static Chunk chunk;
  for (int i = 0; i < DOWNLOAD_CHUNKS_PER_LOOP && d.remainingBytes > 0; ++i) {
    const uint32_t want = min(d.remainingBytes,
                              static_cast<uint32_t>(protocol::RECORDING_CHUNK_SAMPLES) * 2 *
                                  d.channels);
    const int got = d.file.read(ioBuffer, want);
    if (got <= 0) {
      d.remainingBytes = 0;
      break;
    }
    const uint32_t frames = toMono(got, d.channels);
    chunk.header.offset = d.offset;
    memcpy(chunk.samples, ioBuffer, frames * 2);
    protocol::send(protocol::Event::RecordingChunk, &chunk, sizeof(chunk.header) + frames * 2);
    d.offset += frames;
    d.remainingBytes -= min(static_cast<uint32_t>(got), d.remainingBytes);
  }
  if (d.remainingBytes == 0) {
    d.file.close();
    d.active = false;
    protocol::send(protocol::Event::RecordingEnd);
  }
}

bool nameInUse(const char *name) {
  return (mode == RecorderMode::Recording && strcmp(name, recording.name) == 0) ||
         (mode == RecorderMode::Playing && strcmp(name, playback.name) == 0) ||
         (download.active && strcmp(name, download.name) == 0);
}

bool endsWithWav(const char *name) {
  const size_t length = strlen(name);
  return length > 4 && strcasecmp(name + length - 4, ".wav") == 0;
}

}  // namespace

// ----- public -----

Status recorderStartRecording(uint32_t durationMs, uint32_t localTime, bool fromSynth) {
  if (mode != RecorderMode::Idle || download.active) {
    return Status::Busy;
  }
  if (durationMs > MAX_DURATION_MS) {
    return Status::BadRequest;
  }
  if (localTime != 0) {
    rtc_set(localTime);
  }
  if (!ensureCard()) {
    return Status::NoCard;
  }
  FsDateTime::setCallback(fileDateTime);

  Recording &r = recording;
  const CivilTime c = toCivil(rtc_get());
  char path[PATH_LENGTH];
  for (int attempt = 1; attempt < 100; ++attempt) {
    char suffix[4] = "";
    if (attempt > 1) {
      snprintf(suffix, sizeof(suffix), "_%d", attempt);
    }
    snprintf(r.name, sizeof(r.name), "%s_%04d-%02u-%02u_%02u-%02u-%02u%s.wav",
             fromSynth ? "syn" : "rec", c.year, c.month, c.day, c.hour, c.minute, c.second,
             suffix);
    makePath(r.name, path);
    if (!SD.exists(path)) {
      break;
    }
  }
  r.file = SD.sdfs.open(path, O_RDWR | O_CREAT | O_EXCL);
  if (!r.file) {
    cardReady = false;  // try a fresh SD.begin() next time
    return Status::Failed;
  }

  r.target = durationMs ? static_cast<uint32_t>(durationMs * (SAMPLE_RATE / 1000.0) + 0.5) : 0;
  r.written = 0;
  r.peak = 0;
  r.minimum = INT16_MAX;
  r.maximum = INT16_MIN;
  r.sumSquares = 0;
  r.failed = false;
  r.startedAt = r.headerUpdatedAt = millis();
  // Capture first: the ring holds the audio while the card reserves space.
  ring.reset();
  r.fromSynth = fromSynth;
  captureInput.disconnect();
  if (fromSynth) {
    captureInput.connect(masterBus, 2, sdCapture, 0);  // mono, after the limiter
  } else {
    captureInput.connect(microphoneInput, 0, sdCapture, 0);
  }
  sdCapture.start(&ring, r.target, fromSynth);

  // Reserving contiguous space (~0.6 s for 10 minutes) keeps later writes
  // short and even. Longer recordings grow the file as they go.
  const uint32_t reserve = r.target ? min(r.target, PREALLOCATE_SECONDS * SAMPLE_RATE)
                                    : PREALLOCATE_SECONDS * SAMPLE_RATE;
  r.file.preAllocate(HEADER_BYTES + static_cast<uint64_t>(reserve) * 2);  // best effort
  if (!writeHeader(r.file, 0, 0)) {
    sdCapture.stop();
    r.file.close();
    SD.remove(path);
    return Status::Failed;
  }
  mode = RecorderMode::Recording;

  protocol::RecordingStartedBody body = {};
  copyName(body.name, r.name);
  body.targetSamples = r.target;
  protocol::sendBody(protocol::Event::RecordingStarted, body);
  return Status::Ok;
}

Status recorderPlay(const char *rawName) {
  Playback &p = playback;
  char name[protocol::NAME_LENGTH];
  if (!readName(rawName, name)) {
    return Status::BadRequest;
  }
  if (mode != RecorderMode::Idle) {
    return Status::Busy;
  }
  if (!ensureCard()) {
    return Status::NoCard;
  }
  char path[PATH_LENGTH];
  makePath(name, path);
  p.file = SD.sdfs.open(path, O_RDONLY);
  if (!p.file) {
    return Status::NotFound;
  }
  WavInfo info;
  if (!readWavInfo(p.file, info) || info.sampleRate != SAMPLE_RATE) {
    p.file.close();
    return Status::BadRequest;  // only 16-bit 44.1 kHz WAV files can play
  }
  copyName(p.name, name);
  p.file.seekSet(info.dataOffset);
  p.remainingBytes = info.dataBytes;
  p.channels = info.channels;
  p.samples = info.dataBytes / (2 * info.channels);

  ring.reset();
  sdPlayback.stop();
  refillPlayback();  // start with a full ring
  const float gain = info.peak ? min(PLAYBACK_TARGET_PEAK * 32767.0f / info.peak,
                                     PLAYBACK_MAX_GAIN)
                               : 1.0f;
  outputMixerLeft.gain(MIX_PLAYBACK, gain);
  outputMixerRight.gain(MIX_PLAYBACK, gain);
  sdPlayback.start(&ring);
  if (p.remainingBytes == 0) {
    sdPlayback.finishInput();  // the whole file fit in the ring
  }
  mode = RecorderMode::Playing;

  protocol::PlaybackStartedBody body = {};
  body.gain = gain;
  body.samples = p.samples;
  copyName(body.name, name);
  protocol::sendBody(protocol::Event::PlaybackStarted, body);
  return Status::Ok;
}

Status recorderDownload(const char *rawName) {
  Download &d = download;
  char name[protocol::NAME_LENGTH];
  if (!readName(rawName, name)) {
    return Status::BadRequest;
  }
  if (d.active || mode == RecorderMode::Recording) {
    return Status::Busy;
  }
  if (!ensureCard()) {
    return Status::NoCard;
  }
  char path[PATH_LENGTH];
  makePath(name, path);
  d.file = SD.sdfs.open(path, O_RDONLY);
  if (!d.file) {
    return Status::NotFound;
  }
  WavInfo info;
  if (!readWavInfo(d.file, info)) {
    d.file.close();
    return Status::BadRequest;
  }
  copyName(d.name, name);
  d.file.seekSet(info.dataOffset);
  d.remainingBytes = info.dataBytes;
  d.channels = info.channels;
  d.offset = 0;
  d.active = true;
  const protocol::RecordingHeaderBody header = {info.dataBytes / (2 * info.channels),
                                                info.sampleRate};
  protocol::sendBody(protocol::Event::RecordingHeader, header);
  return Status::Ok;
}

Status recorderLoadSamples(const char *rawName, int16_t *destination, uint32_t capacity,
                           uint32_t &length) {
  length = 0;
  char name[protocol::NAME_LENGTH];
  if (!readName(rawName, name)) {
    return Status::BadRequest;
  }
  if (!ensureCard()) {
    return Status::NoCard;
  }
  char path[PATH_LENGTH];
  makePath(name, path);
  FsFile file = SD.sdfs.open(path, O_RDONLY);
  if (!file) {
    return Status::NotFound;
  }
  WavInfo info;
  if (!readWavInfo(file, info) || info.sampleRate != SAMPLE_RATE) {
    return Status::BadRequest;
  }
  const uint32_t frames = info.dataBytes / (2 * info.channels);
  if (frames < 2 || frames > capacity) {
    return Status::BadRequest;  // too long (or empty)
  }
  file.seekSet(info.dataOffset);
  uint32_t loaded = 0;
  while (loaded < frames) {
    const uint32_t want = min(frames - loaded, IO_SAMPLES) * 2 * info.channels;
    const int got = file.read(ioBuffer, want);
    if (got <= 0) {
      return Status::Failed;
    }
    const uint32_t count = min(toMono(got, info.channels), frames - loaded);
    memcpy(destination + loaded, ioBuffer, count * 2);
    loaded += count;
  }
  length = frames;
  return Status::Ok;
}

Status recorderList() {
  if (listing.active) {
    listing.folder.close();  // start over
    listing.active = false;
  }
  if (!ensureCard()) {
    protocol::RecordingListEndBody end = {};
    protocol::sendBody(protocol::Event::RecordingListEnd, end);
    return Status::Ok;  // the empty, card-less list is the answer
  }
  listing.folder = SD.sdfs.open(FOLDER, O_RDONLY);
  listing.count = 0;
  listing.active = true;  // recorderService() sends the entries
  return Status::Ok;
}

namespace {

// Sends the next recording entry, or the end of the list.
void serviceListing() {
  FsFile entry;
  if (!listing.folder || !entry.openNext(&listing.folder, O_RDONLY)) {
    listing.folder.close();
    listing.active = false;
    protocol::RecordingListEndBody end = {};
    end.count = listing.count;
    end.cardPresent = 1;
    end.totalBytes = SD.totalSize();
    end.freeBytes = end.totalBytes > usedBytes ? end.totalBytes - usedBytes : 0;
    protocol::sendBody(protocol::Event::RecordingListEnd, end);
    return;
  }
  {
    protocol::RecordingEntryBody body = {};
    entry.getName(body.name, sizeof(body.name));
    if (!entry.isDir() && body.name[0] != '.' && endsWithWav(body.name)) {
      WavInfo info;
      if (readWavInfo(entry, info)) {
        body.samples = info.dataBytes / (2 * info.channels);
        body.sampleRate = info.sampleRate;
        body.channels = info.channels;
        body.peak = info.peak;
      }
      uint16_t date, time;
      if (entry.getCreateDateTime(&date, &time) && FS_YEAR(date) >= 1980) {
        body.created = fromCivil(FS_YEAR(date), FS_MONTH(date), FS_DAY(date), FS_HOUR(time),
                                 FS_MINUTE(time), FS_SECOND(time));
      }
      body.bytes = static_cast<uint32_t>(min(entry.fileSize(), static_cast<uint64_t>(UINT32_MAX)));
      protocol::sendBody(protocol::Event::RecordingEntry, body);
      ++listing.count;
    }
    entry.close();
  }
}

}  // namespace

Status recorderDelete(const char *rawName) {
  char name[protocol::NAME_LENGTH];
  if (!readName(rawName, name)) {
    return Status::BadRequest;
  }
  if (nameInUse(name)) {
    return Status::Busy;
  }
  if (!ensureCard()) {
    return Status::NoCard;
  }
  char path[PATH_LENGTH];
  makePath(name, path);
  FsFile file = SD.sdfs.open(path, O_RDONLY);
  const uint64_t bytes = file ? file.fileSize() : 0;
  file.close();
  if (!SD.remove(path)) {
    return Status::NotFound;
  }
  usedBytes = usedBytes > bytes ? usedBytes - bytes : 0;
  return Status::Ok;
}

void recorderStop() {
  if (mode == RecorderMode::Recording) {
    finishRecording(RecordingResult::Stopped);
  } else if (mode == RecorderMode::Playing) {
    sdPlayback.stop();
  }
}

void recorderService() {
  if (mode == RecorderMode::Recording) {
    serviceRecording();
  } else if (mode == RecorderMode::Playing) {
    refillPlayback();
    if (!sdPlayback.isPlaying()) {
      playback.file.close();
      mode = RecorderMode::Idle;
      protocol::send(protocol::Event::PlaybackDone);
    }
  }
  if (download.active) {
    serviceDownload();
  }
  if (listing.active) {
    serviceListing();
  }
}

RecorderMode recorderMode() {
  return mode;
}

uint32_t recorderRecordedSamples() {
  return mode == RecorderMode::Recording ? sdCapture.captured() : recording.written;
}

uint32_t recorderPlaybackPosition() {
  return sdPlayback.position();
}

uint32_t recorderTargetSamples() {
  if (mode == RecorderMode::Recording) {
    return recording.target;
  }
  return mode == RecorderMode::Playing ? playback.samples : 0;
}

bool recorderCardPresent() {
  // While recording, the card is known good; skip the status query.
  return mode == RecorderMode::Recording || ensureCard();
}
