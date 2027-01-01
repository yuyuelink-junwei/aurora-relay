#include "status.h"
#include "app_config.h"
#include "config.h"
#include "relay_ctrl.h"
#include <ArduinoJson.h>
#include <PubSubClient.h>
#include <WiFi.h>

static WiFiClient g_mqttNet;
static PubSubClient g_mqtt(g_mqttNet);
static char g_deviceId[24] = {0};   // "esp32-<8hex>" used everywhere on MQTT
static bool g_wantConnect = false;
static uint32_t g_lastReconnect = 0;
static uint32_t g_reconnectDelay = 2000;
static bool g_onlineReported = false;

// hardware MAC hex string (12 chars)
static void macHex(char *out, size_t n) {
  uint64_t mac = ESP.getEfuseMac();
  snprintf(out, n, "%012llx", (unsigned long long)mac);
}

String deviceIdString() { return String(g_deviceId); }
String deviceTokenString() { return String(g_cfg.deviceToken); }

static String cmdTopic() { return String("aurora/d/") + g_deviceId + "/cmd"; }
static String stateTopic() { return String("aurora/d/") + g_deviceId + "/state"; }
static String pairTopic() { return String("aurora/pair/") + g_deviceId; }
static String pairAckTopic() { return String("aurora/pair-ack/") + g_deviceId; }
static String availabilityTopic() { return String("aurora/d/") + g_deviceId + "/availability"; }

static void publishAvailability(bool online) {
  if (!g_mqtt.connected()) return;
  g_mqtt.publish(availabilityTopic().c_str(), online ? "online" : "offline", true);
  g_onlineReported = online;
}

static void publishState(const char *source) {
  if (!g_mqtt.connected()) return;
  JsonDocument doc;
  doc["id"] = g_deviceId;
  doc["online"] = true;
  doc["relay"] = relayState();
  doc["desired"] = relayDesired();
  doc["mode"] = relayMode() == 1 ? "momentary" : "toggle";
  doc["pulse_ms"] = relayPulseMs();
  doc["source"] = source;
  doc["fw"] = AURORA_FW_VERSION;
  doc["ip"] = WiFi.localIP().toString();
  doc["rssi"] = WiFi.RSSI();
  doc["gpio"] = PIN_RELAY;
  doc["active_low"] = RELAY_ACTIVE_LOW;
  doc["uptime"] = millis() / 1000;
  String payload;
  serializeJson(doc, payload);
  g_mqtt.publish(stateTopic().c_str(), payload.c_str(), true);
  publishAvailability(true);
}

void notifyState(const char *source) { publishState(source); }

// ---------------------------------------------------------------------------
// Pairing: the device publishes a claim request on the bootstrap topic; the
// backend validates the claim token + 8-digit pairing code and replies with
// per-device MQTT credentials on the ack topic.
// ---------------------------------------------------------------------------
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
  JsonDocument doc;
  doc["id"] = g_deviceId;
  doc["token"] = g_cfg.deviceToken;
  doc["fw"] = AURORA_FW_VERSION;
  doc["name"] = String("AuroraRelay ") + g_deviceId;
  doc["mac"] = WiFi.macAddress();
  doc["ip"] = WiFi.localIP().toString();
  String payload;
  serializeJson(doc, payload);
  Serial.printf("[pair] claim -> %s\n", pairTopic().c_str());
  g_mqtt.publish(pairTopic().c_str(), payload.c_str(), false);
}

static void handlePairAck(const byte *payload, unsigned int length) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, length)) { Serial.println("[pair] bad ack json"); return; }
  const char *user = doc["mqtt_user"] | "";
  const char *pass = doc["mqtt_pass"] | "";
  const char *prefix = doc["topic_prefix"] | "";
  if (!user[0] || !pass[0] || !prefix[0]) { Serial.println("[pair] incomplete credentials in ack"); return; }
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
  configSave();
  Serial.println("[pair] credentials stored, reconnecting with device user");
  g_mqtt.disconnect();
  g_reconnectDelay = 2000;
}

// ---------------------------------------------------------------------------
// Commands (owner-only once paired)
// ---------------------------------------------------------------------------
static void handleCommand(const byte *payload, unsigned int length) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload, length);
  if (err) { Serial.printf("[mqtt] bad cmd json: %s\n", err.c_str()); return; }
  const char *action = doc["action"] | "";
  bool changed = true;
  if (!strcmp(action, "on")) {
    if (relayMode() == 1) relayPulse(); else relaySet(true);
  } else if (!strcmp(action, "off")) {
    relaySet(false);
  } else if (!strcmp(action, "toggle")) {
    if (relayMode() == 1) relayPulse(); else relayToggle();
  } else if (!strcmp(action, "pulse")) {
    relayPulse();
  } else if (!strcmp(action, "mode")) {
    relaySetMode(!strcmp(doc["mode"] | "toggle", "momentary") ? 1 : 0);
  } else if (!strcmp(action, "pulse_ms")) {
    relaySetPulseMs(doc["ms"] | (uint32_t)MOMENTARY_PULSE_MS);
  } else if (!strcmp(action, "run")) {
    relaySet(true);
  } else if (!strcmp(action, "config")) {
    if (doc["mode"].is<const char *>()) relaySetMode(!strcmp(doc["mode"] | "toggle", "momentary") ? 1 : 0);
    if (doc["pulse_ms"].is<unsigned long>()) relaySetPulseMs(doc["pulse_ms"] | (uint32_t)MOMENTARY_PULSE_MS);
  } else if (!strcmp(action, "announce")) {
    // keepalive / refresh request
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
  g_mqtt.setBufferSize(1024);
  g_mqtt.setKeepAlive(30);
  g_wantConnect = true;
}

bool mqttConnected() { return g_mqtt.connected(); }

void onMqttConnected() {
  g_mqtt.subscribe(pairAckTopic().c_str());
  if (g_cfg.paired && g_cfg.mqttUser[0]) {
    g_mqtt.subscribe(cmdTopic().c_str());
    publishState("boot");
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
  const char *user = g_cfg.mqttUser[0] && g_cfg.paired ? g_cfg.mqttUser : nullptr;
  const char *pass = user ? g_cfg.mqttPass : nullptr;
  String clientId = String("esp32-") + g_deviceId;
  bool ok = g_mqtt.connect(clientId.c_str(), user, pass, nullptr, 0, false, nullptr, true);
  if (ok) {
    Serial.println("[mqtt] connected");
    onMqttConnected();
  } else {
    Serial.printf("[mqtt] connect failed rc=%d\n", g_mqtt.state());
    g_reconnectDelay = min<uint32_t>(g_reconnectDelay * 2, 30000);
  }
}

void mqttLoop() {
  if (g_mqtt.connected()) g_mqtt.loop();
  else mqttReconnect();
}
