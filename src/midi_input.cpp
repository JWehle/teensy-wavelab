#include "midi_input.h"

#include "protocol.h"
#include "sequencer.h"
#include "synth.h"

namespace {

uint8_t runningStatus = 0;
uint8_t activeStatus = 0;
uint8_t messageData[2] = {};
uint8_t dataCount = 0;

uint8_t messageDataLength(uint8_t status) {
  switch (status & 0xF0) {
    case 0xC0:  // program change
    case 0xD0:  // channel pressure
      return 1;
    default:
      return 2;
  }
}

void handleControlChange(uint8_t controller, uint8_t value) {
  switch (controller) {
    case 1:  // modulation wheel
      synthModWheel(value);
      break;
    case 64:  // sustain (damper) pedal
      playSustain(value >= 64);
      break;
    case 120:  // all sound off
    case 123:  // all notes off
      playAllNotesOff();  // also stops the sequencer and arpeggiator
      break;
    case 121:  // reset all controllers
      playSustain(false);
      synthResetControllers();
      break;
    default:
      break;
  }
}

void processByte(uint8_t value) {
  if (value >= 0xF8) {
    return;  // real-time messages (clock, active sensing) can appear anywhere
  }
  if (value & 0x80) {
    dataCount = 0;
    // Channel status bytes start running status; system messages cancel it.
    runningStatus = value < 0xF0 ? value : 0;
    activeStatus = runningStatus;
    return;
  }
  if (activeStatus == 0) {
    if (runningStatus == 0) {
      return;  // data byte with no status (e.g. inside SysEx)
    }
    activeStatus = runningStatus;
  }
  messageData[dataCount++] = value;
  if (dataCount == messageDataLength(activeStatus)) {
    midiInputHandle(activeStatus, messageData[0], dataCount > 1 ? messageData[1] : 0);
    activeStatus = runningStatus;
    dataCount = 0;
  }
}

}  // namespace

void midiInputHandle(uint8_t status, uint8_t first, uint8_t second) {
  const uint8_t type = status & 0xF0;
  const uint8_t channel = synthSettings().midiChannel;
  if (channel == 0 || (status & 0x0F) == channel - 1) {
    switch (type) {
      case 0x90:
        if (second > 0) {
          playNoteOn(first, second);
          break;
        }
        [[fallthrough]];  // Note On with velocity 0 is a Note Off
      case 0x80:
        playNoteOff(first);
        break;
      case 0xB0:
        handleControlChange(first, second);
        break;
      case 0xE0:
        synthPitchBend(static_cast<int16_t>((second << 7 | first) - 8192));
        break;
      default:
        break;
    }
  }
  const protocol::MidiMessageBody body = {status, first, second};
  protocol::sendBody(protocol::Event::MidiMessage, body);
}

void midiInputSetup() {
  // SD card writes can stall loop() for tens of ms; 1 KB holds ~330 ms of
  // MIDI (the default 64 bytes holds ~20 ms).
  static uint8_t extraReceiveBuffer[1024];
  Serial1.addMemoryForRead(extraReceiveBuffer, sizeof(extraReceiveBuffer));
  Serial1.begin(MIDI_BAUD);
}

void midiInputService() {
  while (Serial1.available() > 0) {
    processByte(static_cast<uint8_t>(Serial1.read()));
  }
}
