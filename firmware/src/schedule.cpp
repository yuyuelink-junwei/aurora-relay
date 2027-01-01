#include "schedule.h"
#include "relay_ctrl.h"
#include "app_config.h"
#include <Preferences.h>
#include <ArduinoJson.h>
#include <WiFi.h>
#include <time.h>
#include <string.h>

static constexpr int MAX_CH = 4;                  // matches CHANNEL_COUNT default
static constexpr int MAX_SCHED = 8;
static Preferences schedPrefs;
static const char *SCHED_NVS_NS = "sched";

struct SchedEntry {
  bool used;
  bool enabled;
  uint8_t hour, minute;
  bool stateOn;          // desired relay state when fired
  uint8_t daysMask;      // bit0=Sunday .. bit6=Saturday; 0 => once (fire today/next occurrence, then disable)
  uint32_t lastKey;      // last fired minute key (prevents double firing in the same minute)
};

static SchedEntry g_sched[MAX_CH][MAX_SCHED];
static char g_tz[32] = "CST-8";
static char g_ntp[48] = "ntp.aliyun.com";
static bool g_timeConfigured = false;
static uint32_t g_lastSyncAttempt = 0;

struct Countdown { bool active; uint32_t fireAtMs; uint32_t seconds; bool stateOn; };
static Countdown g_cd[MAX_CH];

static bool schedValidCh(int ch) { return ch >= 1 && ch <= MAX_CH && ch <= (int)relayChannelCount(); }

// ------------------------------------------------------------------ time/NTP
static void schedApplyTz() {
  setenv("TZ", g_tz, 1);
  tzset();
}

static void schedConfigureTime() {
  if (WiFi.status() != WL_CONNECTED) return;
  schedApplyTz();
  configTime(0, 0, g_ntp);
  g_timeConfigured = true;
  Serial.printf("[sched] NTP config server=%s tz=%s\n", g_ntp, g_tz);
}

bool scheduleTimeSynced() {
  time_t now = time(nullptr);
  return now > 1700000000;    // valid epoch after 2023 => SNTP synced
}

void scheduleFormatNow(char *out, size_t n) {
  if (!out || n == 0) return;
  time_t now = time(nullptr);
  if (now <= 1700000000) { strlcpy(out, "--", n); return; }
  struct tm tm;
  localtime_r(&now, &tm);
  snprintf(out, n, "%04d-%02d-%02d %02d:%02d:%02d", tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec);
}

const char *scheduleTz() { return g_tz; }
const char *scheduleNtp() { return g_ntp; }

void scheduleSetTz(const char *tz) {
  if (!tz || !tz[0]) return;
  strlcpy(g_tz, tz, sizeof(g_tz));
  schedApplyTz();
  if (schedPrefs.begin(SCHED_NVS_NS, false)) { schedPrefs.putString("tz", g_tz); schedPrefs.end(); }
  schedConfigureTime();
  Serial.printf("[sched] tz=%s\n", g_tz);
}

void scheduleSetNtp(const char *ntp) {
  if (!ntp || !ntp[0]) return;
  strlcpy(g_ntp, ntp, sizeof(g_ntp));
  if (schedPrefs.begin(SCHED_NVS_NS, false)) { schedPrefs.putString("ntp", g_ntp); schedPrefs.end(); }
  schedConfigureTime();
  Serial.printf("[sched] ntp=%s\n", g_ntp);
}

// ------------------------------------------------------------------ NVS
static void schedSaveChannel(int ch) {
  JsonDocument d;
  JsonArray arr = d.to<JsonArray>();
  for (int i = 0; i < MAX_SCHED; i++) {
    SchedEntry &s = g_sched[ch - 1][i];
    if (!s.used) continue;
    JsonObject o = arr.add<JsonObject>();
    o["id"] = i + 1;
    o["enabled"] = s.enabled;
    char t[8]; snprintf(t, sizeof(t), "%02u:%02u", s.hour, s.minute); o["time"] = t;
    o["state"] = s.stateOn;
    o["days"] = s.daysMask;
  }
  String out; serializeJson(d, out);
  if (schedPrefs.begin(SCHED_NVS_NS, false)) {
    char key[12]; snprintf(key, sizeof(key), "c%d", ch);
    schedPrefs.putString(key, out);
    schedPrefs.end();
  }
}

static void schedLoadAll() {
  memset(g_sched, 0, sizeof(g_sched));
  memset(g_cd, 0, sizeof(g_cd));
  if (!schedPrefs.begin(SCHED_NVS_NS, true)) return;
  String tz = schedPrefs.getString("tz", "CST-8"); strlcpy(g_tz, tz.c_str(), sizeof(g_tz));
  String ntp = schedPrefs.getString("ntp", "ntp.aliyun.com"); strlcpy(g_ntp, ntp.c_str(), sizeof(g_ntp));
  for (int ch = 1; ch <= CHANNEL_COUNT && ch <= MAX_CH; ch++) {
    char key[12]; snprintf(key, sizeof(key), "c%d", ch);
    String js = schedPrefs.getString(key, "");
    if (!js.length()) continue;
    JsonDocument d;
    if (deserializeJson(d, js)) continue;
    JsonArray arr = d.as<JsonArray>();
    for (JsonObject o : arr) {
      int id = o["id"] | 0;
      if (id < 1 || id > MAX_SCHED) continue;
      SchedEntry &s = g_sched[ch - 1][id - 1];
      s.used = true;
      s.enabled = o["enabled"] | true;
      const char *t = o["time"] | "00:00";
      int hh = 0, mm = 0; sscanf(t, "%d:%d", &hh, &mm);
      s.hour = (uint8_t)(hh % 24); s.minute = (uint8_t)(mm % 60);
      s.stateOn = o["state"] | false;
      s.daysMask = (uint8_t)(o["days"] | 0);
      s.lastKey = 0;
    }
  }
  schedPrefs.end();
}

void scheduleBegin() {
  schedLoadAll();
  schedApplyTz();
  Serial.printf("[sched] loaded total=%d tz=%s ntp=%s\n", scheduleTotal(), g_tz, g_ntp);
}

void scheduleOnWifiConnected() {
  schedApplyTz();
  if (!g_timeConfigured || millis() - g_lastSyncAttempt > 60000) {
    g_lastSyncAttempt = millis();
    schedConfigureTime();
  }
}

// ------------------------------------------------------------------ CRUD
static int schedFreeId(int ch) {
  for (int i = 0; i < MAX_SCHED; i++) if (!g_sched[ch - 1][i].used) return i + 1;
  return 0;
}

static int schedFindId(int ch, const char *sid) {
  if (!sid || !sid[0]) return 0;
  int id = atoi(sid);
  if (id >= 1 && id <= MAX_SCHED && g_sched[ch - 1][id - 1].used) return id;
  return 0;
}

bool scheduleSet(int ch, const char *sid, const char *timeHHMM, bool stateOn, uint8_t daysMask, bool enabled, bool *wasUpdate, int *assignedId) {
  if (!schedValidCh(ch)) return false;
  int hh = 0, mm = 0;
  if (!timeHHMM || sscanf(timeHHMM, "%d:%d", &hh, &mm) < 2 || hh < 0 || hh > 23 || mm < 0 || mm > 59) return false;
  int id = schedFindId(ch, sid);
  bool upd = id != 0;
  if (!id) id = schedFreeId(ch);
  if (!id) return false;   // full (max 8 per channel)
  SchedEntry &s = g_sched[ch - 1][id - 1];
  s.used = true; s.enabled = enabled; s.hour = (uint8_t)hh; s.minute = (uint8_t)mm; s.stateOn = stateOn; s.daysMask = daysMask & 0x7F; s.lastKey = 0;
  schedSaveChannel(ch);
  if (wasUpdate) *wasUpdate = upd;
  if (assignedId) *assignedId = id;
  return true;
}

bool scheduleDelete(int ch, const char *sid) {
  if (!schedValidCh(ch)) return false;
  int id = schedFindId(ch, sid);
  if (!id) return false;
  memset(&g_sched[ch - 1][id - 1], 0, sizeof(SchedEntry));
  schedSaveChannel(ch);
  return true;
}

bool scheduleSetEnabled(int ch, const char *sid, bool enabled) {
  if (!schedValidCh(ch)) return false;
  int id = schedFindId(ch, sid);
  if (!id) return false;
  g_sched[ch - 1][id - 1].enabled = enabled;
  schedSaveChannel(ch);
  return true;
}

void scheduleSetChannel(int ch, int id, bool enabled, uint8_t hour, uint8_t minute, bool stateOn, uint8_t daysMask) {
  if (!schedValidCh(ch) || id < 1 || id > MAX_SCHED) return;
  SchedEntry &s = g_sched[ch - 1][id - 1];
  s.used = true; s.enabled = enabled; s.hour = hour % 24; s.minute = minute % 60; s.stateOn = stateOn; s.daysMask = daysMask & 0x7F; s.lastKey = 0;
  schedSaveChannel(ch);
}

int scheduleCount(int ch) {
  if (!schedValidCh(ch)) return 0;
  int n = 0; for (int i = 0; i < MAX_SCHED; i++) if (g_sched[ch - 1][i].used) n++;
  return n;
}
int scheduleTotal() { int n = 0; for (int ch = 1; ch <= CHANNEL_COUNT && ch <= MAX_CH; ch++) n += scheduleCount(ch); return n; }

// ------------------------------------------------------------------ countdown
void countdownStart(int ch, uint32_t seconds, bool stateOn) {
  if (!schedValidCh(ch) || seconds < 1) return;
  if (seconds > 86400u) seconds = 86400u;   // max 24h
  g_cd[ch - 1].active = true;
  g_cd[ch - 1].seconds = seconds;
  g_cd[ch - 1].fireAtMs = millis() + seconds * 1000u;
  g_cd[ch - 1].stateOn = stateOn;
  Serial.printf("[sched] ch%d countdown start %us -> %s\n", ch, (unsigned)seconds, stateOn ? "ON" : "OFF");
}
void countdownCancel(int ch) { if (schedValidCh(ch)) { g_cd[ch - 1].active = false; g_cd[ch - 1].seconds = 0; } }
bool countdownActive(int ch) { return schedValidCh(ch) ? g_cd[ch - 1].active : false; }
uint32_t countdownRemaining(int ch) {
  if (!schedValidCh(ch) || !g_cd[ch - 1].active) return 0;
  uint32_t now = millis();
  if ((int32_t)(g_cd[ch - 1].fireAtMs - now) <= 0) return 0;
  return (g_cd[ch - 1].fireAtMs - now + 999) / 1000;
}
int countdownTarget(int ch) { return (schedValidCh(ch) && g_cd[ch - 1].active) ? (g_cd[ch - 1].stateOn ? 1 : 0) : 0; }

// ------------------------------------------------------------------ loop
void scheduleLoop() {
  uint32_t nowMs = millis();
  // Countdowns (no NTP dependency).
  for (int ch = 1; ch <= CHANNEL_COUNT && ch <= MAX_CH; ch++) {
    Countdown &cd = g_cd[ch - 1];
    if (cd.active && (int32_t)(nowMs - cd.fireAtMs) >= 0) {
      bool st = cd.stateOn;
      cd.active = false; cd.seconds = 0;
      Serial.printf("[sched] ch%d countdown fired -> %s\n", ch, st ? "ON" : "OFF");
      relaySet(ch, st, true);
      // state publish is triggered by caller via publishState callback
      extern void scheduleNotify(const char *source);
      scheduleNotify("countdown");
    }
  }
  // Time-based schedules only after NTP sync.
  if (!scheduleTimeSynced()) return;
  time_t now = time(nullptr);
  struct tm tm;
  localtime_r(&now, &tm);
  uint32_t dayKey = (uint32_t)((tm.tm_year + 1900) * 10000 + (tm.tm_mon + 1) * 100 + tm.tm_mday);
  uint32_t minuteKey = dayKey * 1000u + (uint32_t)(tm.tm_hour * 60 + tm.tm_min);
  uint8_t wday = (uint8_t)(tm.tm_wday % 7);   // 0=Sunday
  for (int ch = 1; ch <= CHANNEL_COUNT && ch <= MAX_CH; ch++) {
    for (int i = 0; i < MAX_SCHED; i++) {
      SchedEntry &s = g_sched[ch - 1][i];
      if (!s.used || !s.enabled) continue;
      if (s.hour != tm.tm_hour || s.minute != tm.tm_min) continue;
      if (s.lastKey == minuteKey) continue;           // already fired this minute
      if (s.daysMask != 0 && !(s.daysMask & (1u << wday))) continue;
      s.lastKey = minuteKey;
      bool st = s.stateOn;
      // once (daysMask==0) disables itself after firing; weekly repeats stay enabled.
      if (s.daysMask == 0) s.enabled = false;
      schedSaveChannel(ch);
      Serial.printf("[sched] ch%d schedule id=%d fired -> %s%s\n", ch, i + 1, st ? "ON" : "OFF", s.daysMask == 0 ? " (once, disabled)" : "");
      relaySet(ch, st, true);
      extern void scheduleNotify(const char *source);
      scheduleNotify("schedule");
    }
  }
}

// ------------------------------------------------------------------ JSON
String scheduleStateJson(const char *fieldPrefix) {
  (void)fieldPrefix;
  JsonDocument d;
  char nowBuf[24]; scheduleFormatNow(nowBuf, sizeof(nowBuf));
  time_t tnow = time(nullptr);
  bool synced = scheduleTimeSynced();
  // Resolve next run for each schedule entry (local time).
  JsonArray arr = d["schedules"].to<JsonArray>();
  for (int ch = 1; ch <= CHANNEL_COUNT && ch <= MAX_CH; ch++) {
    for (int i = 0; i < MAX_SCHED; i++) {
      SchedEntry &s = g_sched[ch - 1][i];
      if (!s.used) continue;
      JsonObject o = arr.add<JsonObject>();
      o["ch"] = ch; o["id"] = i + 1; o["enabled"] = s.enabled;
      char t[8]; snprintf(t, sizeof(t), "%02u:%02u", s.hour, s.minute); o["time"] = t;
      o["state"] = s.stateOn;
      JsonArray days = o["days"].to<JsonArray>();
      for (int w = 0; w < 7; w++) if (s.daysMask & (1u << w)) days.add(w);
      // next execution (unix seconds, local interpretation; 0 if unsynced/disabled)
      long long nextTs = 0;
      if (synced && s.enabled) {
        struct tm tmNow; localtime_r(&tnow, &tmNow);
        for (int add = 0; add < 8; add++) {
          struct tm cand = tmNow;
          cand.tm_mday += add; cand.tm_hour = s.hour; cand.tm_min = s.minute; cand.tm_sec = 0; cand.tm_isdst = -1;
          time_t ct = mktime(&cand);
          if (ct < 0) continue;
          struct tm ctTm; localtime_r(&ct, &ctTm);
          if (ctTm.tm_hour != s.hour || ctTm.tm_min != s.minute) continue;   // DST/overflow guard
          if (ct <= tnow) continue;
          if (s.daysMask != 0 && !(s.daysMask & (1u << (ctTm.tm_wday % 7)))) continue;
          nextTs = (long long)ct; break;
        }
      }
      o["next"] = nextTs;
    }
  }
  JsonArray cds = d["countdowns"].to<JsonArray>();
  for (int ch = 1; ch <= CHANNEL_COUNT && ch <= MAX_CH; ch++) {
    Countdown &cd = g_cd[ch - 1];
    if (!cd.active) continue;
    JsonObject o = cds.add<JsonObject>();
    o["ch"] = ch; o["remaining"] = countdownRemaining(ch); o["state"] = cd.stateOn;
  }
  d["time_synced"] = synced;
  d["time"] = synced ? String(nowBuf) : String("--");
  d["tz"] = g_tz;
  d["ntp"] = g_ntp;
  String out; serializeJson(d, out);
  return out;
}
