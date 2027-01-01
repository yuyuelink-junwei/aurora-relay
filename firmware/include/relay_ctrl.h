#pragma once
// Relay abstraction: active-low GPIO with persistent desired state.
#include <Arduino.h>

void relayInit();
void relaySet(bool on, bool persist = true);   // persist=true saves desired state to NVS
bool relayState();
bool relayDesired();
void relayTick();                              // momentary pulse countdown
void relaySetMode(uint8_t mode);               // 0=toggle 1=momentary
uint8_t relayMode();
void relaySetPulseMs(uint32_t ms);
uint32_t relayPulseMs();
void relayToggle();
void relayPulse();                             // momentary jog (energise for relayPulseMs)
bool relayPulseActive();
