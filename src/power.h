// INA226 current sensor on Wire (SDA pin 18, SCL pin 19), address 0x44,
// 0.1 ohm shunt. It measures the 5 V supply to the PCM5102A.
#pragma once

#include <Arduino.h>

bool powerSetup();
bool powerSensorFound();
bool powerRead(float &busVolts, float &currentMilliamps);
