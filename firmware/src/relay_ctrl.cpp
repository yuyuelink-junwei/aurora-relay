#include "relay_ctrl.h"
#include "config.h"
#include <Preferences.h>

// NVS namespace "relay": desired (remembered) relay state across power loss.
static Preferences relayPrefs;
static bool g_state = false;        // physical relay state (true = energised / ON)
static bool g_desired = false;      // desired state remembered across reboots
static uint8_t g_mode = 0;          // 0 toggle, 1 momentary
static uint32_t g_pulseMs = MOMENTARY_PULSE_MS;
static uint32_t g_pulseUntil = 0;
static bool g_pulsing = false;

static void relayWritePin(bool on) {
  // Active-low module: ON => LOW, OFF => HIGH.
  int level = RELAY_ACTIVE_LOW ? (on ? LOW : HIGH) : (on ? HIGH : LOW);
  digitalWrite(PIN_RELAY, level);
  g_state = on;
}

void relayInit() {
  pinMode(PIN_RELAY, OUTPUT);
  pinMode(PIN_BUTTON, INPUT_PULLUP);
#if PIN_STATUS_LED != 255
  pinMode(PIN_STATUS_LED, OUTPUT);
  digitalWrite(PIN_STATUS_LED, LOW);
#endif
#if PIN_EXTERNAL_RESET != 255
  pinMode(PIN_EXTERNAL_RESET, INPUT_PULLUP);
#endif
  // Safe default OFF until NVS is read.
  relayWritePin(false);
  if (relayPrefs.begin("relay", true)) {
    g_desired = relayPrefs.getBool("on", false);
    g_mode = relayPrefs.getUChar("mode", 0);
    g_pulseMs = relayPrefs.getUInt("pulse", MOMENTARY_PULSE_MS);
    relayPrefs.end();
  }
  if (g_mode > 1) g_mode = 0;
  if (g_pulseMs < 100 || g_pulseMs > 600000) g_pulseMs = MOMENTARY_PULSE_MS;
  // Restore remembered state (power-loss memory).
  relayWritePin(g_desired);
  Serial.printf("[relay] restored desired=%d mode=%u pulse=%ums pin_level=%d\n", g_desired ? 1 : 0, g_mode, g_pulseMs, digitalRead(PIN_RELAY));
}

void relaySet(bool on, bool persist) {
  g_desired = on;
  g_pulsing = false;
  relayWritePin(on);
  if (persist) {
    if (relayPrefs.begin("relay", false)) {
      relayPrefs.putBool("on", on);
      relayPrefs.end();
    }
  }
  Serial.printf("[relay] set on=%d (GPIO%d=%d)\n", on ? 1 : 0, PIN_RELAY, digitalRead(PIN_RELAY));
}

bool relayState() { return g_state; }
bool relayDesired() { return g_desired; }

void relayToggle() { relaySet(!g_state, true); }

void relayPulse() {
  // Momentary jog: energise for g_pulseMs, then release and restore desired state.
  relayWritePin(true);
  g_pulsing = true;
  g_pulseUntil = millis() + g_pulseMs;
  Serial.printf("[relay] pulse %ums\n", g_pulseMs);
}

bool relayPulseActive() { return g_pulsing; }

void relayTick() {
  if (g_pulsing && (int32_t)(millis() - g_pulseUntil) >= 0) {
    g_pulsing = false;
    relayWritePin(g_desired);
    Serial.printf("[relay] pulse done -> desired=%d\n", g_desired ? 1 : 0);
  }
}

void relaySetMode(uint8_t mode) {
  if (mode > 1) return;
  g_mode = mode;
  if (relayPrefs.begin("relay", false)) { relayPrefs.putUChar("mode", mode); relayPrefs.end(); }
}

uint8_t relayMode() { return g_mode; }

void relaySetPulseMs(uint32_t ms) {
  if (ms < 100) ms = 100;
  if (ms > 600000) ms = 600000;
  g_pulseMs = ms;
  if (relayPrefs.begin("relay", false)) { relayPrefs.putUInt("pulse", ms); relayPrefs.end(); }
}

uint32_t relayPulseMs() { return g_pulseMs; }
