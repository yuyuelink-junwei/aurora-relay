#include "relay_ctrl.h"
#include "status.h"
#include "config.h"
#include <Preferences.h>

// NVS namespace "relay".
// New per-channel keys:  on1..onN, mode1..modeN, pulse1..pulseN  (stored as channel index 1..N)
// Legacy single-channel keys (migrated into channel 1 on first boot): on, mode, pulse
static Preferences relayPrefs;

struct Channel;
static void sanitize(Channel &c);

struct Channel {
  bool relay;        // physical output state (true = energised / ON)
  bool desired;      // remembered state restored after reboot / after a pulse
  uint8_t mode;      // 0 toggle, 1 momentary
  uint32_t pulseMs;  // pulse width for momentary actions
  uint32_t pulseUntil;
  bool pulsing;
};

static Channel g_ch[CHANNEL_COUNT];

static void writePin(uint8_t idx, bool on) {
  // Polarity from RELAY_ACTIVE_LOW (Step D default false => active HIGH: ON=HIGH, OFF=LOW). All channels.
  int level = RELAY_ACTIVE_LOW ? (on ? LOW : HIGH) : (on ? HIGH : LOW);
  pinMode(PIN_RELAYS[idx], OUTPUT);
  digitalWrite(PIN_RELAYS[idx], level);
}

bool relayValidChannel(int ch) { return ch >= 1 && ch <= (int)CHANNEL_COUNT; }
uint8_t relayChannelCount() { return CHANNEL_COUNT; }
uint8_t relayPin(int ch) { return relayValidChannel(ch) ? PIN_RELAYS[ch - 1] : 255; }

static void loadDefaults(int i) {
  g_ch[i].relay = false;
  g_ch[i].desired = false;
  g_ch[i].mode = 0;
  g_ch[i].pulseMs = MOMENTARY_PULSE_MS;
  g_ch[i].pulsing = false;
  g_ch[i].pulseUntil = 0;
}

static void sanitize(Channel &c) {
  if (c.mode > 1) c.mode = 0;
  if (c.pulseMs < PULSE_MS_MIN || c.pulseMs > PULSE_MS_MAX) c.pulseMs = MOMENTARY_PULSE_MS;
}

void relayInit() {
  pinMode(PIN_BUTTON, INPUT_PULLUP);
#if PIN_STATUS_LED != 255
  pinMode(PIN_STATUS_LED, OUTPUT);
  digitalWrite(PIN_STATUS_LED, LOW);
#endif

  // 1) Output the safe OFF level BEFORE switching each pin to OUTPUT, to avoid
  //    a brief active glitch on power-up (active-low: OFF = HIGH; active-high default: OFF = LOW).
  for (int i = 0; i < CHANNEL_COUNT; i++) {
    int offLevel = RELAY_ACTIVE_LOW ? HIGH : LOW;
    digitalWrite(PIN_RELAYS[i], offLevel);
    pinMode(PIN_RELAYS[i], OUTPUT);
    digitalWrite(PIN_RELAYS[i], offLevel);
    loadDefaults(i);
  }

  // 2) Read NVS: per-channel keys first; migrate legacy single-channel keys to ch 1.
  bool haveLegacy = false;
  bool legacyOn = false;
  uint8_t legacyMode = 0;
  uint32_t legacyPulse = MOMENTARY_PULSE_MS;
  if (relayPrefs.begin("relay", true)) {
    String k;
    haveLegacy = relayPrefs.isKey("on") || relayPrefs.isKey("mode") || relayPrefs.isKey("pulse");
    legacyOn = relayPrefs.getBool("on", false);
    legacyMode = relayPrefs.getUChar("mode", 0);
    legacyPulse = relayPrefs.getUInt("pulse", MOMENTARY_PULSE_MS);
    for (int i = 0; i < CHANNEL_COUNT; i++) {
      int n = i + 1;
      k = String("on") + n;
      if (relayPrefs.isKey(k.c_str())) g_ch[i].desired = relayPrefs.getBool(k.c_str(), false);
      k = String("mode") + n;
      if (relayPrefs.isKey(k.c_str())) g_ch[i].mode = relayPrefs.getUChar(k.c_str(), 0);
      k = String("pulse") + n;
      if (relayPrefs.isKey(k.c_str())) g_ch[i].pulseMs = relayPrefs.getUInt(k.c_str(), MOMENTARY_PULSE_MS);
      sanitize(g_ch[i]);
    }
    relayPrefs.end();
  }

  // 3) Apply legacy single-relay state to channel 1 and persist the migrated form.
  if (haveLegacy) {
    g_ch[0].desired = legacyOn;
    g_ch[0].mode = legacyMode;
    g_ch[0].pulseMs = legacyPulse;
    sanitize(g_ch[0]);
    if (relayPrefs.begin("relay", false)) {
      relayPrefs.putBool("on1", g_ch[0].desired);
      relayPrefs.putUChar("mode1", g_ch[0].mode);
      relayPrefs.putUInt("pulse1", g_ch[0].pulseMs);
      relayPrefs.putUChar("chcnt", CHANNEL_COUNT);
      relayPrefs.end();
    }
    Serial.printf("[relay] migrated legacy NVS keys to channel 1 (on=%d mode=%u pulse=%ums)\n",
                  g_ch[0].desired ? 1 : 0, g_ch[0].mode, g_ch[0].pulseMs);
  }

  // 4) Restore remembered desired state (power-loss memory). Momentary channels
  //    always boot with the relay released; their desired state remains OFF.
  for (int i = 0; i < CHANNEL_COUNT; i++) {
    bool restore = (g_ch[i].mode == 1) ? false : g_ch[i].desired;
    if (g_ch[i].mode == 1) g_ch[i].desired = false;
    g_ch[i].desired = restore;
    writePin(i, restore);
    g_ch[i].relay = restore;
    Serial.printf("[relay] ch%d GPIO%u desired=%d mode=%u pulse=%ums level=%d\n", i + 1, PIN_RELAYS[i],
                  restore ? 1 : 0, g_ch[i].mode, g_ch[i].pulseMs, digitalRead(PIN_RELAYS[i]));
  }
}

static void saveChannel(int idx) {
  if (relayPrefs.begin("relay", false)) {
    int n = idx + 1;
    String k = String("on") + n; relayPrefs.putBool(k.c_str(), g_ch[idx].desired);
    k = String("mode") + n; relayPrefs.putUChar(k.c_str(), g_ch[idx].mode);
    k = String("pulse") + n; relayPrefs.putUInt(k.c_str(), g_ch[idx].pulseMs);
    relayPrefs.putUChar("chcnt", CHANNEL_COUNT);
    relayPrefs.end();
  }
}

void relaySet(int ch, bool on, bool persist) {
  if (!relayValidChannel(ch)) { Serial.printf("[relay] invalid ch %d ignored\n", ch); return; }
  Channel &c = g_ch[ch - 1];
  c.pulsing = false;
  c.desired = on;
  c.relay = on;
  writePin(ch - 1, on);
  if (persist) saveChannel(ch - 1);
  Serial.printf("[relay] ch%d set on=%d (GPIO%u=%d)\n", ch, on ? 1 : 0, PIN_RELAYS[ch - 1], digitalRead(PIN_RELAYS[ch - 1]));
}

void relayToggle(int ch) {
  if (!relayValidChannel(ch)) return;
  relaySet(ch, !relayState(ch), true);
}

void relayPulse(int ch) {
  if (!relayValidChannel(ch)) return;
  Channel &c = g_ch[ch - 1];
  // Momentary jog: energise for pulseMs, then release; other channels unaffected.
  c.pulsing = true;
  c.relay = true;
  c.pulseUntil = millis() + c.pulseMs;
  writePin(ch - 1, true);
  Serial.printf("[relay] ch%d pulse %ums\n", ch, c.pulseMs);
}

bool relayPulseActive(int ch) { return relayValidChannel(ch) ? g_ch[ch - 1].pulsing : false; }
bool relayState(int ch) { return relayValidChannel(ch) ? g_ch[ch - 1].relay : false; }
bool relayDesired(int ch) { return relayValidChannel(ch) ? g_ch[ch - 1].desired : false; }
uint8_t relayMode(int ch) { return relayValidChannel(ch) ? g_ch[ch - 1].mode : 0; }
uint32_t relayPulseMs(int ch) { return relayValidChannel(ch) ? g_ch[ch - 1].pulseMs : MOMENTARY_PULSE_MS; }

void relaySetMode(int ch, uint8_t mode) {
  if (!relayValidChannel(ch) || mode > 1) return;
  g_ch[ch - 1].mode = mode;
  saveChannel(ch - 1);
}

void relaySetPulseMs(int ch, uint32_t ms) {
  if (!relayValidChannel(ch)) return;
  if (ms < PULSE_MS_MIN) ms = PULSE_MS_MIN;
  if (ms > PULSE_MS_MAX) ms = PULSE_MS_MAX;
  g_ch[ch - 1].pulseMs = ms;
  saveChannel(ch - 1);
}

void relayTick() {
  uint32_t now = millis();
  for (int i = 0; i < CHANNEL_COUNT; i++) {
    Channel &c = g_ch[i];
    if (c.pulsing && (int32_t)(now - c.pulseUntil) >= 0) {
      c.pulsing = false;
      // Release, then restore the remembered state (OFF for momentary channels).
      c.relay = false;
      c.desired = false;
      writePin(i, false);
      Serial.printf("[relay] ch%d pulse done -> released\n", i + 1);
      // Publish the released state immediately so the web console / HA / other
      // clients do not stay stuck showing "吸合" after a momentary pulse ends.
      notifyState("pulse");
    }
  }
}
