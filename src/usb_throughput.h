// USB throughput test: streams junk to the host as fast as USB takes it.
#pragma once

#include "protocol.h"

// Starts a test (Busy if one is running). The data goes out from
// usbThroughputService(), after the command's Ack.
protocol::Status usbThroughputStart(const protocol::UsbThroughputBody &request);

// Call from loop(). Writes for at most 2 ms per call, so MIDI and the
// sequencer keep running (a little late) during a test; audio is unaffected.
void usbThroughputService();
