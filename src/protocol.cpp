#include "protocol.h"

namespace protocol {
namespace {

constexpr size_t MAX_PACKET = 1 + sizeof(RecordingChunkHeader) +
                              RECORDING_CHUNK_SAMPLES * sizeof(int16_t);
constexpr size_t MAX_ENCODED = MAX_PACKET + MAX_PACKET / 254 + 2;
constexpr size_t MAX_INCOMING = 64;

// COBS: rewrites the packet so it contains no 0x00 bytes, allowing 0x00 to
// mark the end of every packet.
size_t cobsEncode(const uint8_t *input, size_t length, uint8_t *output) {
  size_t write = 1;
  size_t codeIndex = 0;
  uint8_t code = 1;
  for (size_t read = 0; read < length; ++read) {
    if (input[read] == 0) {
      output[codeIndex] = code;
      code = 1;
      codeIndex = write++;
    } else {
      output[write++] = input[read];
      if (++code == 0xFF) {
        output[codeIndex] = code;
        code = 1;
        codeIndex = write++;
      }
    }
  }
  output[codeIndex] = code;
  return write;
}

// Returns the decoded length, or 0 if the frame is malformed.
size_t cobsDecode(const uint8_t *input, size_t length, uint8_t *output) {
  size_t read = 0;
  size_t write = 0;
  while (read < length) {
    const uint8_t code = input[read++];
    if (code == 0) {
      return 0;
    }
    for (uint8_t i = 1; i < code; ++i) {
      if (read >= length) {
        return 0;
      }
      output[write++] = input[read++];
    }
    if (code < 0xFF && read < length) {
      output[write++] = 0;
    }
  }
  return write;
}

uint8_t incoming[MAX_INCOMING];
size_t incomingLength = 0;
bool incomingOverflow = false;
bool eventsHeld = false;

}  // namespace

size_t send(Event type, const void *body, size_t length) {
  // With no host listening (DTR low), skip rather than stall on USB timeouts.
  if (eventsHeld || !Serial.dtr() || length + 1 > MAX_PACKET) {
    return 0;
  }
  static uint8_t packet[MAX_PACKET];
  static uint8_t encoded[MAX_ENCODED + 1];
  packet[0] = static_cast<uint8_t>(type);
  if (length > 0) {
    memcpy(packet + 1, body, length);
  }
  const size_t encodedLength = cobsEncode(packet, length + 1, encoded);
  encoded[encodedLength] = 0;
  return Serial.write(encoded, encodedLength + 1);
}

void sendAck(Command command, Status status) {
  const AckBody body = {static_cast<uint8_t>(command), static_cast<uint8_t>(status)};
  sendBody(Event::Ack, body);
}

void holdEvents(bool hold) {
  eventsHeld = hold;
}

void sendLog(const char *text) {
  send(Event::Log, text, strlen(text));
}

void poll(Handler handler) {
  while (Serial.available() > 0) {
    const uint8_t value = static_cast<uint8_t>(Serial.read());
    if (value != 0) {
      if (incomingLength < MAX_INCOMING) {
        incoming[incomingLength++] = value;
      } else {
        incomingOverflow = true;
      }
      continue;
    }

    if (!incomingOverflow && incomingLength > 0) {
      uint8_t decoded[MAX_INCOMING];
      const size_t decodedLength = cobsDecode(incoming, incomingLength, decoded);
      if (decodedLength > 0) {
        handler(decoded[0], decoded + 1, decodedLength - 1);
      }
    }
    incomingLength = 0;
    incomingOverflow = false;
  }
}

}  // namespace protocol
