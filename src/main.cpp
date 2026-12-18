// Teensy Synth Lab: Teensy 4.1 MIDI synth and sampler + PCM5102A DAC +
// INMP441 mic + SD card + INA226 power monitor.
// All host communication uses the binary protocol in protocol.h; run
// host/teensy_gui.py to control the board.
#include <Arduino.h>

#include "audio_system.h"
#include "diagnostics.h"
#include "midi_input.h"
#include "power.h"
#include "presets.h"
#include "protocol.h"
#include "recorder.h"
#include "sequencer.h"
#include "synth.h"
#include "usb_throughput.h"

namespace {

uint16_t telemetryPeriodMs = 0;
uint32_t lastTelemetryAt = 0;
float micPeak = 0.0f;
float micRms = 0.0f;
float analogInputPeak = 0.0f;
uint32_t loopMaxUs = 0;  // longest loop() pass since the last telemetry packet
uint32_t loopPasses = 0;
uint32_t loopWindowStartedAt = 0;  // micros() when the telemetry window began

void sendSettings() {
  protocol::SettingsBody body;
  synthSettingsToWire(body);
  protocol::sendBody(protocol::Event::Settings, body);
}

// Collects printed text so it can be sent as a Log event.
class TextBuffer : public Print {
 public:
  size_t write(uint8_t value) override {
    if (length_ + 1 < sizeof(text_)) {
      text_[length_++] = static_cast<char>(value);
      text_[length_] = '\0';
    }
    return 1;
  }
  const char *text() const { return text_; }

 private:
  char text_[1000] = {};
  size_t length_ = 0;
};

// If the previous run crashed, the Teensy keeps a report across the reboot.
void sendCrashReportOnce() {
  static bool sent = false;
  if (sent || !CrashReport) {
    return;
  }
  sent = true;
  static TextBuffer report;
  CrashReport.printTo(report);
  protocol::sendLog(report.text());
}

void sendPong() {
  sendCrashReportOnce();
  const protocol::PongBody body = {
      protocol::VERSION,
      millis(),
      powerSensorFound(),
      static_cast<uint32_t>(AUDIO_SAMPLE_RATE_EXACT + 0.5f),
      recorderCardPresent(),
      VOICE_COUNT,
  };
  protocol::sendBody(protocol::Event::Pong, body);
}

void sendTelemetry() {
  float busVolts = 0.0f;
  float currentMilliamps = 0.0f;
  const bool powerValid = powerSensorFound() && powerRead(busVolts, currentMilliamps);
  uint8_t sounding = 0;
  uint8_t held = 0;
  synthVoiceMasks(sounding, held);

  protocol::TelemetryBody body = {};
  body.uptimeMs = millis();
  body.powerValid = powerValid;
  body.busVolts = busVolts;
  body.currentMilliamps = currentMilliamps;
  body.audioCpu = AudioProcessorUsage();
  body.audioCpuMax = AudioProcessorUsageMax();
  body.audioMemory = AudioMemoryUsage();
  body.audioMemoryMax = AudioMemoryUsageMax();
  body.audioMode = testSoundActive() ? 3 : static_cast<uint8_t>(recorderMode());
  body.recordedSamples = recorderRecordedSamples();
  body.playbackPosition = recorderPlaybackPosition();
  body.targetSamples = recorderTargetSamples();
  body.micPeak = micPeak;
  body.micRms = micRms;
  body.voicesSounding = sounding;
  body.voicesHeld = held;
  body.analogPeak = analogInputPeak;
  const MidiControls &controls = synthMidiControls();
  body.pitchBend = controls.pitchBend;
  body.modWheel = controls.modWheel;
  body.sustain = controls.sustain;
  body.loopMaxUs = loopMaxUs;
  const uint32_t now = micros();
  body.loopAvgUs = loopPasses ? min((now - loopWindowStartedAt) / loopPasses, 65535UL) : 0;
  loopPasses = 0;
  loopWindowStartedAt = now;
  const AudioMasterBus::Meter meter = masterBus.takeMeter();
  body.busPeak = meter.busPeak;
  body.outputPeak = meter.outputPeak;
  body.limiterDb = meter.reductionDb;
  uint16_t lateUpdates, updateMaxUs;  // packed fields can't bind to references
  latencyProbe.takeDeadlineStats(lateUpdates, updateMaxUs);
  body.lateUpdates = lateUpdates;
  body.updateMaxUs = updateMaxUs;
  body.sequencerStep = sequencerStep();
  body.arpNote = arpNote();
  body.updateStartFrame = latencyProbe.startFrame();
  body.sequencerRecord = sequencerRecordState();
  body.recordCursor = sequencerRecordCursor();
  protocol::sendBody(protocol::Event::Telemetry, body);
  micPeak = 0.0f;
  analogInputPeak = 0.0f;
  loopMaxUs = 0;
}

// Keeps the loudest mic reading between telemetry packets.
void serviceMicMeters() {
  if (microphonePeak.available()) {
    micPeak = max(micPeak, microphonePeak.read());
  }
  if (analogPeak.available()) {
    analogInputPeak = max(analogInputPeak, analogPeak.read());
  }
  if (microphoneRms.available()) {
    micRms = microphoneRms.read();
  }
}

template <typename T>
bool readBody(const uint8_t *body, size_t length, T &out) {
  if (length != sizeof(T)) {
    return false;
  }
  memcpy(&out, body, sizeof(T));
  return true;
}

protocol::Status handleCommand(protocol::Command command, const uint8_t *body,
                               size_t length) {
  using protocol::Command;
  using protocol::Status;
  switch (command) {
    case Command::Ping:
      sendPong();
      return Status::Ok;

    case Command::GetSettings:
      sendSettings();
      return Status::Ok;

    case Command::SetTelemetry: {
      protocol::SetTelemetryBody request;
      if (!readBody(body, length, request)) {
        return Status::BadRequest;
      }
      telemetryPeriodMs = request.periodMs;
      AudioProcessorUsageMaxReset();
      AudioMemoryUsageMaxReset();
      return Status::Ok;
    }

    case Command::SetModulation: {
      protocol::SetModulationBody request;
      if (!readBody(body, length, request) || request.section >= SECTION_COUNT ||
          !synthSetSection(static_cast<Section>(request.section), synthSectionFromWire(request.value))) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::LoadSectionRecording: {
      protocol::LoadSectionRecordingBody request;
      if (!readBody(body, length, request) || request.section >= SECTION_COUNT) {
        return Status::BadRequest;
      }
      const Status status =
          synthLoadRecording(static_cast<Section>(request.section), request.name);
      sendSettings();  // also on failure: the column's recording is gone
      return status;
    }

    case Command::SetMaster: {
      protocol::MasterWire request;
      if (!readBody(body, length, request) || !synthSetMaster(synthMasterFromWire(request))) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::SetCrusher: {
      protocol::CrusherWire request;
      if (!readBody(body, length, request) || request.on > 1 ||
          !synthSetCrusher(synthCrusherFromWire(request))) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::SetTempo: {
      protocol::TempoWire request;
      if (!readBody(body, length, request) || !sequencerSetTempo(tempoFromWire(request))) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::SetArp: {
      protocol::ArpWire request;
      if (!readBody(body, length, request) || !sequencerSetArp(arpFromWire(request))) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::SetSequencer: {
      protocol::SequencerWire request;
      if (!readBody(body, length, request) ||
          !sequencerSetPattern(patternFromWire(request))) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::SequencerRecord: {
      protocol::SequencerRecordBody request;
      if (!readBody(body, length, request) || request.action > 3 ||
          !sequencerRecord(static_cast<RecordAction>(request.action))) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::SequencerRun: {
      protocol::SequencerRunBody request;
      if (!readBody(body, length, request) || request.run > 1) {
        return Status::BadRequest;
      }
      sequencerRun(request.run == 1);
      return Status::Ok;
    }

    case Command::SetFilter: {
      protocol::FilterWire request;
      if (!readBody(body, length, request) || !synthSetFilter(synthFilterFromWire(request))) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::SetEnvelope: {
      protocol::SetEnvelopeBody request;
      if (!readBody(body, length, request) ||
          !synthSetEnvelope(request.attackMs, request.decayMs, request.sustain,
                            request.releaseMs)) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::NoteOn: {
      protocol::NoteOnBody request;
      if (!readBody(body, length, request) || request.note > 127 ||
          request.velocity == 0 || request.velocity > 127) {
        return Status::BadRequest;
      }
      playNoteOn(request.note, request.velocity);
      return Status::Ok;
    }

    case Command::NoteOff: {
      protocol::NoteOffBody request;
      if (!readBody(body, length, request) || request.note > 127) {
        return Status::BadRequest;
      }
      playNoteOff(request.note);
      return Status::Ok;
    }

    case Command::AllNotesOff:
      playAllNotesOff();
      return Status::Ok;

    case Command::SetMidiOptions: {
      protocol::SetMidiOptionsBody request;
      if (!readBody(body, length, request) ||
          !synthSetMidiOptions(request.bendRangeSemitones, request.midiChannel)) {
        return Status::BadRequest;
      }
      sendSettings();
      return Status::Ok;
    }

    case Command::MidiInject: {
      protocol::MidiInjectBody request;
      // Channel messages only, with 7-bit data.
      if (!readBody(body, length, request) || request.status < 0x80 ||
          request.status >= 0xF0 || request.data1 > 127 || request.data2 > 127) {
        return Status::BadRequest;
      }
      midiInputHandle(request.status, request.data1, request.data2);
      return Status::Ok;
    }

    case Command::TestSound: {
      protocol::TestSoundBody request;
      if (!readBody(body, length, request)) {
        return Status::BadRequest;
      }
      return startTestSound(request.kind);
    }

    case Command::RecordStart: {
      protocol::RecordStartBody request;
      if (!readBody(body, length, request)) {
        return Status::BadRequest;
      }
      if (request.source > 1) {
        return Status::BadRequest;
      }
      return testSoundActive() ? Status::Busy
                               : recorderStartRecording(request.durationMs, request.localTime,
                                                        request.source == 1);
    }

    case Command::PlayFile: {
      protocol::FileNameBody request;
      if (!readBody(body, length, request)) {
        return Status::BadRequest;
      }
      return testSoundActive() ? Status::Busy : recorderPlay(request.name);
    }

    case Command::DownloadFile: {
      protocol::FileNameBody request;
      if (!readBody(body, length, request)) {
        return Status::BadRequest;
      }
      return recorderDownload(request.name);
    }

    case Command::ListRecordings:
      return recorderList();

    case Command::DeleteRecording: {
      protocol::FileNameBody request;
      if (!readBody(body, length, request)) {
        return Status::BadRequest;
      }
      return recorderDelete(request.name);
    }

    case Command::SavePreset:
    case Command::LoadPreset:
    case Command::DeletePreset: {
      protocol::FileNameBody request;
      if (!readBody(body, length, request)) {
        return Status::BadRequest;
      }
      if (command == Command::SavePreset) {
        return presetSave(request.name);
      }
      if (command == Command::DeletePreset) {
        return presetDelete(request.name);
      }
      const Status status = presetLoad(request.name);
      sendSettings();  // also on failure: some columns may have changed
      return status;
    }

    case Command::ListPresets:
      return presetList();

    case Command::StopAudio:
      recorderStop();
      stopTestSound();
      playAllNotesOff();  // and stop the sequencer
      masterBus.clearEffects();  // cut delay and reverb tails too
      return Status::Ok;

    case Command::DacTest:
      return runDacTest();
    case Command::LoopbackTest:
      return runLoopbackTest();
    case Command::MidiProbe:
      return runMidiProbe();
    case Command::MidiRaw:
      return runMidiRaw();
    case Command::UsbThroughput: {
      protocol::UsbThroughputBody request;
      if (!readBody(body, length, request)) {
        return Status::BadRequest;
      }
      return usbThroughputStart(request);
    }
  }
  return Status::UnknownCommand;
}

void onPacket(uint8_t type, const uint8_t *body, size_t length) {
  const auto command = static_cast<protocol::Command>(type);
  protocol::sendAck(command, handleCommand(command, body, length));
}

}  // namespace

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, LOW);
  audioSetup();
  synthSetup();
  Serial.begin(115200);  // USB: the baud rate is ignored
  midiInputSetup();
  powerSetup();
  presetsSetup();  // restore the settings from before the last reset
  audioAlignUpdates();  // give every audio update the same, ample deadline
}

void loop() {
  const uint32_t startedAt = micros();
  protocol::poll(onPacket);
  usbThroughputService();
  midiInputService();
  sequencerService();
  synthService();
  presetsService();
  recorderService();
  testSoundService();
  serviceMicMeters();

  if (telemetryPeriodMs > 0 && millis() - lastTelemetryAt >= telemetryPeriodMs) {
    lastTelemetryAt = millis();
    sendTelemetry();
  }
  AudioLatencyProbe::Result latency;
  if (latencyProbe.read(latency)) {
    const protocol::NoteLatencyBody body = {
        static_cast<uint16_t>(min(latency.totalUs, 65535UL)),
        static_cast<uint16_t>(min(latency.waitUs, 65535UL))};
    protocol::sendBody(protocol::Event::NoteLatency, body);
  }
  // Recorded notes reach the host's pattern grid. Sent after the notes are
  // handled, at most every 50 ms, so recording never delays a key.
  static uint32_t recordedSentAt = 0;
  if (millis() - recordedSentAt >= 50 && sequencerTakeRecorded()) {
    recordedSentAt = millis();
    sendSettings();
  }
  loopMaxUs = max(loopMaxUs, micros() - startedAt);
  ++loopPasses;
}
