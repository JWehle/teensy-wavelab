#include "usb_throughput.h"

namespace {

constexpr uint32_t SLICE_US = 2000;

// 1, 2 .. 255, 1, 2 ..: never 0. Raw writes start at (bytes sent % 255),
// so the stream stays one unbroken sequence whatever the chunk size.
uint8_t pattern[protocol::THROUGHPUT_MAX_RAW_CHUNK + 255];

protocol::UsbThroughputBody job;
bool running = false;
bool started = false;
uint32_t sent = 0;
uint32_t startedAt = 0;
uint32_t writeCalls = 0;
uint32_t maxWriteUs = 0;
uint32_t shortWrites = 0;

void finish() {
  Serial.send_now();
  const uint32_t elapsedUs = micros() - startedAt;
  protocol::holdEvents(false);
  const protocol::ThroughputEndBody body = {sent, elapsedUs, writeCalls, maxWriteUs,
                                              shortWrites};
  protocol::sendBody(protocol::Event::ThroughputEnd, body);
  running = false;
}

}  // namespace

protocol::Status usbThroughputStart(const protocol::UsbThroughputBody &request) {
  using protocol::Status;
  if (running) {
    return Status::Busy;
  }
  const uint16_t maxChunk = request.mode == 0 ? protocol::THROUGHPUT_MAX_RAW_CHUNK
                                              : protocol::THROUGHPUT_MAX_FRAMED_CHUNK;
  if (request.mode > 1 || request.chunkBytes == 0 || request.chunkBytes > maxChunk ||
      request.totalBytes == 0 || request.totalBytes > protocol::THROUGHPUT_MAX_TOTAL) {
    return Status::BadRequest;
  }
  if (pattern[0] == 0) {
    for (size_t i = 0; i < sizeof(pattern); ++i) {
      pattern[i] = static_cast<uint8_t>(1 + i % 255);
    }
  }
  job = request;
  running = true;
  started = false;
  sent = 0;
  writeCalls = 0;
  maxWriteUs = 0;
  shortWrites = 0;
  return Status::Ok;
}

void usbThroughputService() {
  if (!running) {
    return;
  }
  if (!started) {
    // After the Ack, so in raw mode nothing else follows ThroughputStart.
    protocol::sendBody(protocol::Event::ThroughputStart, job);
    if (job.mode == 0) {
      protocol::holdEvents(true);
    }
    started = true;
    startedAt = micros();
  }
  const uint32_t sliceStart = micros();
  while (sent < job.totalBytes && micros() - sliceStart < SLICE_US) {
    if (!Serial.dtr()) {
      break;  // the host closed the port
    }
    const uint32_t count = min<uint32_t>(job.chunkBytes, job.totalBytes - sent);
    const uint32_t writeAt = micros();
    // A framed packet: type + count bytes, one COBS code per 254 of them
    // plus one, and the 0x00 that ends it.
    const size_t expected = job.mode == 0 ? count : (count + 1) + (count + 1) / 254 + 2;
    const size_t written =
        job.mode == 0 ? Serial.write(pattern + sent % 255, count)
                      : protocol::send(protocol::Event::ThroughputData, pattern, count);
    if (written != expected) {
      ++shortWrites;
    }
    maxWriteUs = max(maxWriteUs, micros() - writeAt);
    sent += count;
    ++writeCalls;
  }
  if (sent >= job.totalBytes || !Serial.dtr()) {
    finish();
  }
}
