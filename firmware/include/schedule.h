#pragma once
// Per-channel schedules and countdown (Step E).
//  - Schedules persist in NVS (namespace "sched", one JSON blob per channel) and
//    run fully on-device using NTP time (tz configurable, default Asia/Shanghai CST-8).
//  - Up to SCHED_MAX_PER_CHANNEL (8) entries per channel.
//  - Before time sync succeeds no schedule fires (time_synced=false reported).
//  - Non-blocking tick; each minute a matching entry fires once.
//  - Manual relay operations never cancel schedules.
//  - Missed schedule slots while powered off are NOT replayed (only the current
//    minute is evaluated).
//  - Countdowns are in-RAM only and are cancelled by reboot.
#include <Arduino.h>
#include <config.h>

void scheduleBegin();                 // load NVS schedules + timezone/NTP config
void scheduleLoop();                  // non-blocking: sync NTP when possible, fire due timers/countdowns
void scheduleOnWifiConnected();       // called when Wi-Fi becomes connected (configTime)

bool scheduleTimeSynced();
void scheduleFormatNow(char *out, size_t n);   // "YYYY-MM-DD HH:MM:SS" local, "--" if unsynced

const char *scheduleTz();
const char *scheduleNtp();
void scheduleSetTz(const char *tz);
void scheduleSetNtp(const char *ntp);

// Set/update one schedule entry (id 1..SCHED_MAX_PER_CHANNEL). Returns JSON ok flag via return.
bool scheduleSet(int ch, const char *sid, const char *timeHHMM, bool stateOn, uint8_t daysMask, bool enabled, bool *wasUpdate, int *assignedId);
bool scheduleDelete(int ch, const char *sid);
bool scheduleSetEnabled(int ch, const char *sid, bool enabled);
void scheduleSetChannel(int ch, int id, bool enabled, uint8_t hour, uint8_t minute, bool stateOn, uint8_t daysMask);
int scheduleCount(int ch);
int scheduleTotal();

void countdownStart(int ch, uint32_t seconds, bool stateOn);
void countdownCancel(int ch);
bool countdownActive(int ch);
uint32_t countdownRemaining(int ch);    // seconds
int countdownTarget(int ch);            // 0/1 == off/on

// Serialize everything for the state JSON / retained schedules topic.
String scheduleStateJson(const char *fieldPrefix = "");
