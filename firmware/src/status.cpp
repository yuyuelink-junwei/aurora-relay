#include "status.h"
#include "app_config.h"
#include "config.h"
#include "relay_ctrl.h"
#include <ArduinoJson.h>
#include <PubSubClient.h>
#include <WiFi.h>
#include "bind_crypto.h"
#include "schedule.h"
#include "local_web.h"
#include <mbedtls/base64.h>

static WiFiClient g_mqttNet;
static PubSubClient g_mqtt(g_mqttNet);
static char g_deviceId[24] = {0};   // "esp32-<8hex>" used everywhere on MQTT
static bool g_wantConnect = false;
static uint32_t g_lastReconnect = 0;
static uint32_t g_reconnectDelay = 2000;
static uint32_t g_lastHeartbeat = 0;
static char g_claimNonce[33] = {0};
static bool g_claimInFlight = false;

String deviceIdString() { return String(g_deviceId); }
String deviceTokenString() { return String(g_cfg.deviceToken); }

static String cmdTopic() { return String("aurora/d/") + g_deviceId + "/cmd"; }
static String stateTopic() { return String("aurora/d/") + g_deviceId + "/state"; }
static String pairTopic() { return String("aurora/pair/") + g_deviceId; }
static String pairAckTopic() { return String("aurora/pair-ack/") + g_deviceId; }
static String availabilityTopic() { return String("aurora/d/") + g_deviceId + "/availability"; }
static String schedulesTopic() { return String("aurora/d/") + g_deviceId + "/schedules"; }

static void publishAvailability(bool online) {
  if (!g_mqtt.connected()) return;
  g_mqtt.publish(availabilityTopic().c_str(), online ? "online" : "offline", true);
}

// Retained state: channels[] is the multi-channel source of truth. Top-level
// relay/desired/mode/pulse_ms mirror channel 1 for legacy single-channel clients.
static void publishState(const char *source) {
  if (!g_mqtt.connected()) return;
  uint8_t n = relayChannelCount();
  JsonDocument doc;
  doc["online"] = true;
  JsonArray arr = doc["channels"].to<JsonArray>();
  for (uint8_t i = 0; i < n; i++) {
    int ch = i + 1;
    JsonObject c = arr.add<JsonObject>();
    c["ch"] = ch;
    c["relay"] = relayState(ch);
    c["desired"] = relayDesired(ch);
    c["mode"] = relayMode(ch) == 1 ? "momentary" : "toggle";
    c["pulse_ms"] = relayPulseMs(ch);
  }
  // Legacy mirrors of channel 1
  doc["relay"] = relayState(1);
  doc["desired"] = relayDesired(1);
  doc["mode"] = relayMode(1) == 1 ? "momentary" : "toggle";
  doc["pulse_ms"] = relayPulseMs(1);
  // Device metadata
  doc["id"] = g_deviceId;
  doc["channel_count"] = n;
  doc["heartbeat"] = true;           // capability flag: backend online watchdog applies
  doc["source"] = source;
  doc["fw"] = AURORA_FW_VERSION;
  doc["ip"] = WiFi.localIP().toString();
  doc["rssi"] = WiFi.RSSI();
  doc["active_low"] = RELAY_ACTIVE_LOW;
  doc["uptime"] = millis() / 1000;
  // Step E: schedules/time/countdown (device is the source of truth)
  {
    JsonDocument sd;
    deserializeJson(sd, scheduleStateJson());
    doc["time_synced"] = sd["time_synced"];
    doc["time"] = sd["time"];
    doc["tz"] = sd["tz"];
    doc["ntp"] = sd["ntp"];
    doc["schedules"] = sd["schedules"];
    if (sd["countdowns"].is<JsonArray>() && sd["countdowns"].as<JsonArray>().size() > 0) doc["countdowns"] = sd["countdowns"];
  }
  String payload;
  serializeJson(doc, payload);
  g_mqtt.publish(stateTopic().c_str(), payload.c_str(), true);
  // Retained independent topic with the current schedule list (device-source-of-truth).
  g_mqtt.publish(schedulesTopic().c_str(), scheduleStateJson().c_str(), true);
  publishAvailability(true);
}

void notifyState(const char *source) { publishState(source); }
void scheduleNotify(const char *source) { publishState(source); }

// After the account binding was saved on an already-WiFi-connected device:
// drop the provisioning session, generate a fresh nonce and publish a signed claim.
void statusReconnectClaim() {
  if (g_cfg.paired && g_cfg.mqttUser[0]) return;   // already bound to a console account
  g_claimInFlight = false;
  g_claimNonce[0] = 0;
  if (g_mqtt.connected()) { g_mqtt.disconnect(); }
  g_lastReconnect = 0;
  g_reconnectDelay = 500;
}

// ---------------------------------------------------------------------------
// Account binding pairing (Step B):
//   claim topic  : aurora/pair/{id}       payload {"id","owner","nonce","sig","fw","name","mac","ip"}
//                  sig = HMAC-SHA256(bindToken, "id|owner|nonce") hex (lowercase)
//   ack topic    : aurora/pair-ack/{id}   payload {"v":1,"iv":hex12B,"ct":base64,"tag":base64}
//                  ct = AES-256-GCM(key=HKDF-SHA256(ikm=bindToken, salt=id, info="aurora-pair-ack-v1"),
//                                    iv=12 random bytes, aad=id,
//                                    plaintext=JSON{mqtt_user,mqtt_pass,mqtt_host,mqtt_port,topic_prefix,nonce})
// The binding token never travels over MQTT; only the HMAC is published.
// ---------------------------------------------------------------------------
static void genNonce(char *out, size_t n) {
  // 16 random bytes -> 32 hex chars
  uint8_t rnd[16];
  for (int i = 0; i < 16; i++) rnd[i] = (uint8_t)(esp_random() & 0xFF);
  bindHexEncode(rnd, 16, out, n);
}

static void publishPairClaim() {
  if (!g_mqtt.connected()) return;
  if (g_cfg.paired && g_cfg.mqttUser[0]) {
    JsonDocument a;
    a["id"] = g_deviceId;
    a["paired"] = true;
    String out; serializeJson(a, out);
    g_mqtt.publish(pairTopic().c_str(), out.c_str(), false);
    return;
  }
  if (!g_cfg.bound) {
    // No bound owner/token configured: do not publish unsigned claims.
    Serial.println("[pair] not bound: set owner binding token in provisioning portal/BLE first");
    return;
  }
  if (!g_claimInFlight) {
    genNonce(g_claimNonce, sizeof(g_claimNonce));
    g_claimInFlight = true;
  }
  char sig[65];
  if (!bindHmacHex(g_cfg.bindToken, g_deviceId, g_cfg.owner, g_claimNonce, sig, sizeof(sig))) {
    Serial.println("[pair] HMAC failed");
    return;
  }
  JsonDocument doc;
  doc["id"] = g_deviceId;
  doc["owner"] = g_cfg.owner;
  doc["nonce"] = g_claimNonce;
  doc["sig"] = sig;
  doc["fw"] = AURORA_FW_VERSION;
  doc["name"] = String("AuroraRelay ") + g_deviceId;
  doc["mac"] = WiFi.macAddress();
  doc["ip"] = WiFi.localIP().toString();
  doc["channel_count"] = relayChannelCount();
  String payload;
  serializeJson(doc, payload);
  Serial.printf("[pair] signed claim -> %s owner=%s\n", pairTopic().c_str(), g_cfg.owner);
  g_mqtt.publish(pairTopic().c_str(), payload.c_str(), false);
}

static void handlePairAck(const byte *payload, unsigned int length) {
  if (!g_cfg.bound || !g_claimNonce[0]) { Serial.println("[pair] ack ignored: not bound / no claim nonce"); return; }
  // Envelope from backend (json, compact):
  //   {"v":1,"iv":"<24 hex chars = 12 bytes>","ct":"<base64 ciphertext>","tag":"<base64 16-byte GCM tag>"}
  // Fields: iv = hex, ct = base64, tag = base64 (separate field; NOT appended to ct).
  JsonDocument env;
  DeserializationError jerr = deserializeJson(env, payload, length);
  if (jerr) { Serial.printf("[pair] ack invalid: bad JSON (%s)\n", jerr.c_str()); return; }
  if (!env["v"].is<int>() || env["v"].as<int>() != 1) { Serial.println("[pair] ack invalid: missing/unsupported version v != 1"); return; }
  if (!env["iv"].is<const char *>() || !env["ct"].is<const char *>() || !env["tag"].is<const char *>()) {
    Serial.println("[pair] ack invalid: missing envelope field (need string iv, ct, tag)");
    return;
  }
  const char *ivHex = env["iv"].as<const char *>();
  const char *ctB64 = env["ct"].as<const char *>();
  const char *tagB64 = env["tag"].as<const char *>();
  uint8_t iv[12];
  size_t ivLen = bindHexDecode(ivHex, iv, sizeof(iv));
  if (ivLen != 12) { Serial.printf("[pair] ack invalid: iv decode failed (expected 24 hex chars = 12 bytes, got %u chars)\n", (unsigned)strlen(ivHex)); return; }
  // GCM tag is base64 (16 bytes -> 24 base64 chars, may end with '==') in a SEPARATE "tag" field.
  uint8_t tag[16];
  size_t tagLen = 0;
  if (!bindBase64Decode(tagB64, tag, sizeof(tag), &tagLen)) {
    Serial.printf("[pair] ack invalid: tag base64 decode failed (%u chars)\n", (unsigned)strlen(tagB64)); return;
  }
  if (tagLen != 16) { Serial.printf("[pair] ack invalid: GCM tag length %u != 16 bytes\n", (unsigned)tagLen); return; }
  size_t ctB64Len = strlen(ctB64);
  size_t ctCap = (ctB64Len / 4 + 1) * 3 + 4;
  uint8_t *ctBuf = (uint8_t *)malloc(ctCap);
  if (!ctBuf) { Serial.println("[pair] ack decode failed: out of memory for ct buffer"); return; }
  size_t ctBufLen = 0;
  if (!bindBase64Decode(ctB64, ctBuf, ctCap, &ctBufLen)) {
    free(ctBuf);
    Serial.printf("[pair] ack invalid: ct base64 decode failed (buff %u)\n", (unsigned)ctCap); return;
  }
  uint8_t key[32];
  if (!bindDeriveKey(g_cfg.bindToken, g_deviceId, key)) { free(ctBuf); Serial.println("[pair] ack decrypt failed: HKDF key derivation error"); return; }
  size_t ptLen = 0;
  uint8_t *pt = (uint8_t *)malloc(ctBufLen + 1);
  if (!pt) { memset(key, 0, sizeof(key)); free(ctBuf); Serial.println("[pair] ack decrypt failed: out of memory for plaintext"); return; }
  bool ok = bindAesGcmDecrypt(key, iv, ivLen, ctBuf, ctBufLen, tag, tagLen, g_deviceId, pt, ctBufLen, &ptLen);
  memset(key, 0, sizeof(key));
  free(ctBuf);
  if (!ok) {
    free(pt);
    Serial.printf("[pair] ack decrypt/auth failed: AES-256-GCM tag mismatch (ct=%u bytes; check bind token / id as AAD)\n", (unsigned)ctBufLen);
    return;
  }
  pt[ptLen] = 0;
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, (const char *)pt, ptLen);
  free(pt);
  if (err) { Serial.printf("[pair] ack decrypt ok but plaintext bad JSON (%s)\n", err.c_str()); return; }
  const char *nonce = doc["nonce"] | "";
  if (!nonce[0] || strcmp(nonce, g_claimNonce) != 0) { Serial.println("[pair] ack rejected: nonce mismatch (stale/replayed ack)"); return; }
  const char *user = doc["mqtt_user"] | "";
  const char *pass = doc["mqtt_pass"] | "";
  const char *prefix = doc["topic_prefix"] | "";
  if (!user[0] || !pass[0] || !prefix[0]) { Serial.println("[pair] ack invalid: plaintext missing mqtt_user/mqtt_pass/topic_prefix"); return; }
  strlcpy(g_cfg.mqttUser, user, sizeof(g_cfg.mqttUser));
  strlcpy(g_cfg.mqttPass, pass, sizeof(g_cfg.mqttPass));
  snprintf(g_cfg.topicPrefix, sizeof(g_cfg.topicPrefix), "%s/cmd", prefix);
  snprintf(g_cfg.stateTopic, sizeof(g_cfg.stateTopic), "%s/state", prefix);
  snprintf(g_cfg.configTopic, sizeof(g_cfg.configTopic), "%s/config", prefix);
  if (doc["mqtt_host"].is<const char *>() && strlen(doc["mqtt_host"] | "") > 0) {
    strlcpy(g_cfg.mqttHost, doc["mqtt_host"] | "", sizeof(g_cfg.mqttHost));
  }
  if (doc["mqtt_port"].is<unsigned int>()) g_cfg.mqttPort = doc["mqtt_port"] | (uint16_t)AURORA_DEFAULT_MQTT_PORT;
  g_cfg.paired = true;
  g_claimInFlight = false;
  g_claimNonce[0] = 0;
  configSave();
  Serial.println("[pair] decrypted credentials stored, reconnecting with device user");
  localWebAssistStop();     // pairing done: close the assist hotspot/portal
  g_mqtt.disconnect();
  g_reconnectDelay = 2000;
}

// ---------------------------------------------------------------------------
// Commands: {"action":"on|off|toggle|pulse|mode|pulse_ms|config","ch":1..N, ...}
// ch is 1-based and optional (defaults to 1). Invalid ch is ignored and logged.
// ---------------------------------------------------------------------------
static void handleCommand(const byte *payload, unsigned int length) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload, length);
  if (err) { Serial.printf("[mqtt] bad cmd json: %s\n", err.c_str()); return; }
  const char *action = doc["action"] | "";

  int ch = 1;
  if (doc["ch"].is<int>()) {
    ch = doc["ch"].as<int>();
  } else if (doc["ch"].is<const char *>()) {
    // tolerate "3" as string, reject non-numeric
    const char *cs = doc["ch"] | "";
    char *endp = nullptr;
    long v = strtol(cs, &endp, 10);
    if (endp == cs || *endp != 0) { Serial.printf("[mqtt] invalid ch '%s' ignored\n", cs); return; }
    ch = (int)v;
  } else if (!doc["ch"].isNull()) {
    Serial.println("[mqtt] invalid ch (non-numeric) ignored");
    return;
  }
  if (!relayValidChannel(ch)) {
    Serial.printf("[mqtt] invalid ch %d ignored (valid 1..%u)\n", ch, relayChannelCount());
    return;
  }

  bool changed = true;
  if (!strcmp(action, "on")) {
    if (relayMode(ch) == 1) relayPulse(ch); else relaySet(ch, true);
  } else if (!strcmp(action, "off")) {
    relaySet(ch, false);
  } else if (!strcmp(action, "toggle")) {
    if (relayMode(ch) == 1) relayPulse(ch); else relayToggle(ch);
  } else if (!strcmp(action, "pulse")) {
    relayPulse(ch);
  } else if (!strcmp(action, "mode")) {
    relaySetMode(ch, !strcmp(doc["mode"] | "toggle", "momentary") ? 1 : 0);
  } else if (!strcmp(action, "pulse_ms")) {
    relaySetPulseMs(ch, doc["ms"] | (uint32_t)MOMENTARY_PULSE_MS);
  } else if (!strcmp(action, "announce")) {
    // keepalive / refresh request
  } else if (!strcmp(action, "schedule_set")) {
    // {"action":"schedule_set","ch":1,"sched_id":"1","enabled":true,"time":"08:30","state":true,"days":[1,2]}
    const char *sid = doc["sched_id"] | "";
    char sidBuf[12]; strlcpy(sidBuf, sid, sizeof(sidBuf));
    const char *t = doc["time"] | "";
    // Partial update: only "enabled" with an existing id toggles enable/disable and
    // preserves time/state/days (so the console's 启用/停用 does not wipe the entry).
    if (!t[0] && sidBuf[0] && doc["enabled"].is<bool>()) {
      if (scheduleSetEnabled(ch, sidBuf, doc["enabled"].as<bool>())) { notifyState("schedule_enable"); }
      else Serial.printf("[sched] schedule enable rejected ch=%d id=%s\n", ch, sidBuf);
      return;
    }
    bool st = doc["state"] | false;
    uint8_t mask = 0;
    if (doc["days"].is<JsonArray>()) {
      for (int wd : doc["days"].as<JsonArray>()) { if (wd >= 0 && wd <= 6) mask |= (uint8_t)(1u << wd); }
    }
    bool enabled = doc["enabled"].is<bool>() ? (doc["enabled"].as<bool>()) : true;
    bool wasUpdate = false; int assigned = 0;
    if (scheduleSet(ch, sidBuf, t, st, mask, enabled, &wasUpdate, &assigned)) {
      Serial.printf("[sched] set ch%d id=%d update=%d\n", ch, assigned, wasUpdate ? 1 : 0);
      notifyState("schedule_set");
    } else {
      Serial.printf("[sched] schedule_set rejected ch=%d (invalid time or full)\n", ch);
    }
    return;
  } else if (!strcmp(action, "schedule_delete")) {
    const char *sid = doc["sched_id"] | "";
    if (scheduleDelete(ch, sid)) { notifyState("schedule_delete"); }
    else Serial.printf("[sched] schedule_delete rejected ch=%d id=%s\n", ch, sid);
    return;
  } else if (!strcmp(action, "countdown")) {
    uint32_t secs = 0;
    if (doc["delay"].is<unsigned int>()) secs = doc["delay"].as<unsigned int>();
    else if (doc["minutes"].is<unsigned int>()) secs = doc["minutes"].as<unsigned int>() * 60u;
    bool st = doc["state"].is<bool>() ? doc["state"].as<bool>() : true;
    if (secs >= 1) { countdownStart(ch, secs, st); notifyState("countdown_start"); }
    else Serial.printf("[sched] countdown rejected ch=%d (missing delay/minutes)\n", ch);
    return;
  } else if (!strcmp(action, "config")) {
    if (doc["tz"].is<const char *>()) scheduleSetTz(doc["tz"] | "");
    if (doc["ntp"].is<const char *>()) scheduleSetNtp(doc["ntp"] | "");
    if (doc["mode"].is<const char *>()) relaySetMode(ch, !strcmp(doc["mode"] | "toggle", "momentary") ? 1 : 0);
    if (doc["pulse_ms"].is<unsigned long>()) relaySetPulseMs(ch, doc["pulse_ms"] | (uint32_t)MOMENTARY_PULSE_MS);
    publishState("config");
    return;
  } else {
    changed = false;
  }
  if (changed) publishState("mqtt");
  else Serial.printf("[mqtt] unknown action '%s'\n", action);
}

static void onMqttMessage(char *topic, byte *payload, unsigned int length) {
  Serial.printf("[mqtt] msg on %s len=%u\n", topic, length);
  if (!strcmp(topic, pairAckTopic().c_str())) { handlePairAck(payload, length); return; }
  if (!strcmp(topic, cmdTopic().c_str())) { handleCommand(payload, length); return; }
}

void mqttBegin() {
  snprintf(g_deviceId, sizeof(g_deviceId), "esp32-%08lx", (unsigned long)(ESP.getEfuseMac() & 0xFFFFFFFF));
  g_mqtt.setServer(g_cfg.mqttHost[0] ? g_cfg.mqttHost : AURORA_DEFAULT_MQTT_HOST, g_cfg.mqttPort ? g_cfg.mqttPort : AURORA_DEFAULT_MQTT_PORT);
  g_mqtt.setCallback(onMqttMessage);
  g_mqtt.setBufferSize(4096);   // Step E: state JSON with up to 4*8 schedules
  g_mqtt.setKeepAlive(15);   // faster offline detection (LWT fires ~15-22s after power loss)
  g_wantConnect = true;
}

bool mqttConnected() { return g_mqtt.connected(); }

void onMqttConnected() {
  g_mqtt.subscribe(pairAckTopic().c_str());
  if (g_cfg.paired && g_cfg.mqttUser[0]) {
    g_mqtt.subscribe(cmdTopic().c_str());
    publishState("boot");
    g_lastHeartbeat = millis();
  } else {
    publishPairClaim();
  }
  g_reconnectDelay = 2000;
}

void mqttReconnect() {
  if (!g_wantConnect || g_mqtt.connected()) return;
  if (WiFi.status() != WL_CONNECTED) return;
  uint32_t now = millis();
  if (now - g_lastReconnect < g_reconnectDelay) return;
  g_lastReconnect = now;
  // Paired: per-device account. Unpaired: dedicated low-privilege provisioning account
  // (broker has allow_anonymous=false; the provision account can only touch pairing topics).
  const char *user = g_cfg.mqttUser[0] && g_cfg.paired ? g_cfg.mqttUser : AURORA_PROV_USER;
  const char *pass = (g_cfg.mqttUser[0] && g_cfg.paired) ? g_cfg.mqttPass : AURORA_PROV_PASS;
  String clientId = String("esp32-") + g_deviceId;
  if (!pass || !pass[0]) {
    Serial.println("[mqtt] provisioning password not configured (AURORA_PROV_PASS)");
  }
  // Last Will and Testament: if the device loses power / network, the broker
  // publishes retained "offline" on the availability topic so the console,
  // Home Assistant and other clients immediately (after keepalive expiry) see
  // the device as offline. Payload/topic/qos/retain must match publishAvailability().
  bool ok = g_mqtt.connect(clientId.c_str(), user, pass, availabilityTopic().c_str(), 1, true, "offline", true);
  if (ok) {
    Serial.println("[mqtt] connected");
    onMqttConnected();
  } else {
    int st = g_mqtt.state();
    Serial.printf("[mqtt] connect failed rc=%d\n", st);
    // CONNACK 5 = not authorised. If the device credentials were revoked (e.g.
    // the device was removed from the console), drop back to the provisioning
    // account so the signed claim can be published again for re-binding.
    if (st == 5 && g_cfg.paired && strcmp(user, AURORA_PROV_USER) != 0) {
      Serial.println("[pair] device credentials rejected -> enter pairing mode (reconnecting as provisioning account)");
      g_cfg.paired = false;
      g_cfg.mqttUser[0] = 0;
      g_cfg.mqttPass[0] = 0;
      g_claimInFlight = false;
      g_claimNonce[0] = 0;
      configSave();          // persists paired=false, keeps owner/bindToken
      g_reconnectDelay = 2000;
      g_lastReconnect = 0;
      return;
    }
    g_reconnectDelay = min<uint32_t>(g_reconnectDelay * 2, 30000);
  }
}

void mqttLoop() {
  if (g_mqtt.connected()) {
    g_mqtt.loop();
    // Lightweight availability heartbeat: lets the backend watchdog detect a
    // frozen/power-cut device even if its TCP connection lingers. The broker
    // LWT ("offline", retained) is the primary fast path on keepalive timeout.
    if (g_cfg.paired && millis() - g_lastHeartbeat > 12000u) {
      g_lastHeartbeat = millis();
      publishAvailability(true);
    }
  } else {
    mqttReconnect();
  }
}
