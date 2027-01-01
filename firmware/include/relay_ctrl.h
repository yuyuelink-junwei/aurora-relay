#pragma once
// Multi-channel relay abstraction: active-low GPIO outputs with per-channel
// persistent state (desired on/off, mode, pulse width) in NVS namespace "relay".
#include <Arduino.h>
#include <config.h>

void relayInit();
void relayTick();                                   // per-channel non-blocking pulse timeout

uint8_t relayChannelCount();                        // == CHANNEL_COUNT
bool relayValidChannel(int ch);                     // ch is 1..CHANNEL_COUNT

// Channel index is 1-based (1..CHANNEL_COUNT).
void relaySet(int ch, bool on, bool persist = true);
void relayToggle(int ch);
void relayPulse(int ch);
bool relayState(int ch);                            // physical state
bool relayDesired(int ch);                          // remembered desired state
bool relayPulseActive(int ch);
uint8_t relayMode(int ch);                          // 0 toggle, 1 momentary
void relaySetMode(int ch, uint8_t mode);
uint32_t relayPulseMs(int ch);
void relaySetPulseMs(int ch, uint32_t ms);
uint8_t relayPin(int ch);                           // GPIO of channel (1-based)

// Note: the internal Channel struct lives in relay_ctrl.cpp.

