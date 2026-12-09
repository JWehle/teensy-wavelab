#include "power.h"

#include <Wire.h>

namespace {

constexpr uint8_t INA226_ADDRESS = 0x44;  // found by I2C scan
constexpr float SHUNT_OHMS = 0.1f;        // "R100" on the board
constexpr uint8_t REG_CONFIG = 0x00;
constexpr uint8_t REG_SHUNT = 0x01;
constexpr uint8_t REG_BUS = 0x02;
constexpr uint8_t REG_MANUFACTURER = 0xFE;
constexpr uint16_t TEXAS_INSTRUMENTS_ID = 0x5449;
// Continuous shunt + bus, 1.1 ms conversions, 16-sample averaging.
constexpr uint16_t CONFIG_VALUE = 0x4527;

bool found = false;

bool readRegister(uint8_t reg, uint16_t &value) {
  Wire.beginTransmission(INA226_ADDRESS);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) {
    return false;
  }
  if (Wire.requestFrom(INA226_ADDRESS, static_cast<uint8_t>(2)) != 2) {
    return false;
  }
  const uint16_t high = static_cast<uint16_t>(Wire.read());
  const uint16_t low = static_cast<uint16_t>(Wire.read());
  value = static_cast<uint16_t>(high << 8 | low);
  return true;
}

bool writeRegister(uint8_t reg, uint16_t value) {
  Wire.beginTransmission(INA226_ADDRESS);
  Wire.write(reg);
  Wire.write(static_cast<uint8_t>(value >> 8));
  Wire.write(static_cast<uint8_t>(value & 0xFF));
  return Wire.endTransmission() == 0;
}

}  // namespace

bool powerSetup() {
  Wire.begin();
  Wire.setClock(400000);  // fast mode: a reading blocks loop() for less time
  uint16_t manufacturer = 0;
  found = readRegister(REG_MANUFACTURER, manufacturer) &&
          manufacturer == TEXAS_INSTRUMENTS_ID &&
          writeRegister(REG_CONFIG, CONFIG_VALUE);
  return found;
}

bool powerSensorFound() {
  return found;
}

bool powerRead(float &busVolts, float &currentMilliamps) {
  uint16_t shuntRaw = 0;
  uint16_t busRaw = 0;
  if (!readRegister(REG_SHUNT, shuntRaw) || !readRegister(REG_BUS, busRaw)) {
    return false;
  }
  const float shuntMillivolts = static_cast<int16_t>(shuntRaw) * 0.0025f;
  busVolts = busRaw * 0.00125f;
  currentMilliamps = shuntMillivolts / SHUNT_OHMS;
  return true;
}
