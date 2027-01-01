#include <Arduino.h>
#include <ArduinoJson.h>
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>
#include <WiFi.h>
#include <esp_sleep.h>

#include "app_config.h"
#include "config.h"
#include "local_web.h"
#include "provisioning.h"
#include "relay_ctrl.h"
#include "status.h"
#include "schedule.h"

// ---------- BLE UART (Nordic UART Service) for phone app provisioning ----------
static BLECharacteristic *g_bleTx = nullptr;
static BLECharacteristic *g_bleRx = nullptr;
static volatile bool g_bleConnected = false;
static String g_bleBuf;
static volatile bool bleResetPending = false;

static void bleSendLine(const String &s) {
  if (!g_bleTx || !g_bleConnected) return;
  g_bleTx->setValue(s.c_str());
  g_bleTx->notify();
}

// Parse a channel suffix: "" -> 1; "2" -> 2; invalid -> -1
static int bleChannelArg(const String &arg) {
  if (arg.length() == 0) return 1;
  char *endp = nullptr;
  long v = strtol(arg.c_str(), &endp, 10);
  if (endp == arg.c_str() || *endp != 0) return -1;
  return (int)v;
}

static void bleHandleLine(String line) {
  line.trim();
  if (!line.length()) return;
  if (line == "PING") { bleSendLine("PONG"); return; }
  if (line == "INFO" || line.startsWith("INFO")) {
    JsonDocument d;
    d["device_id"] = deviceIdString();
    d["token"] = deviceTokenString();
    d["fw"] = AURORA_FW_VERSION;
    d["channel_count"] = relayChannelCount();
    JsonArray arr = d["channels"].to<JsonArray>();
    for (int ch = 1; ch <= (int)relayChannelCount(); ch++) {
      JsonObject c = arr.add<JsonObject>();
      c["ch"] = ch;
      c["relay"] = relayState(ch);
      c["mode"] = relayMode(ch) == 1 ? "momentary" : "toggle";
      c["pulse_ms"] = relayPulseMs(ch);
    }
    d["relay"] = relayState(1);
    d["mode"] = relayMode(1) == 1 ? "momentary" : "toggle";
    d["pulse_ms"] = relayPulseMs(1);
    d["paired"] = g_cfg.paired;
    d["bound"] = g_cfg.bound;
    d["owner"] = g_cfg.owner;
    d["online"] = WiFi.status() == WL_CONNECTED;
    String out; serializeJson(d, out); bleSendLine(out); return;
  }
  if (line.startsWith("WIFI:")) {
    // WIFI:ssid|password|mqtt_host|mqtt_port
    String rest = line.substring(5);
    int p1 = rest.indexOf('|'); int p2 = rest.indexOf('|', p1 + 1); int p3 = rest.indexOf('|', p2 + 1);
    String ssid = p1 >= 0 ? rest.substring(0, p1) : rest;
    String pass = p1 >= 0 ? (p2 >= 0 ? rest.substring(p1 + 1, p2) : rest.substring(p1 + 1)) : "";
    String host = p2 >= 0 ? (p3 >= 0 ? rest.substring(p2 + 1, p3) : rest.substring(p2 + 1)) : "";
    String port = p3 >= 0 ? rest.substring(p3 + 1) : "";
    if (!ssid.length()) { bleSendLine("{\"ok\":false,\"error\":\"ssid required\"}"); return; }
    strlcpy(g_cfg.wifiSsid, ssid.c_str(), sizeof(g_cfg.wifiSsid));
    strlcpy(g_cfg.wifiPass, pass.c_str(), sizeof(g_cfg.wifiPass));
    if (host.length()) strlcpy(g_cfg.mqttHost, host.c_str(), sizeof(g_cfg.mqttHost));
    if (port.length()) { int v = port.toInt(); if (v > 0) g_cfg.mqttPort = (uint16_t)v; }
    configSave();
    bleSendLine("{\"ok\":true,\"msg\":\"wifi saved\"}");
    WiFi.mode(WIFI_AP_STA);
    WiFi.begin(g_cfg.wifiSsid, g_cfg.wifiPass);
    return;
  }
  if (line.startsWith("RELAY:")) {
    // RELAY:ON|OFF|TOGGLE|PULSE[:ch]   (ch optional, default 1)
    String rest = line.substring(6);
    int colon = rest.indexOf(':');
    String action = colon >= 0 ? rest.substring(0, colon) : rest;
    String chArg = colon >= 0 ? rest.substring(colon + 1) : "";
    action.toLowerCase();
    int ch = bleChannelArg(chArg);
    if (!relayValidChannel(ch)) {
      Serial.printf("[ble] invalid ch in RELAY command ignored\n");
      bleSendLine("{\"ok\":false,\"error\":\"invalid ch\"}");
      return;
    }
    if (action == "on") { if (relayMode(ch) == 1) relayPulse(ch); else relaySet(ch, true); }
    else if (action == "off") relaySet(ch, false);
    else if (action == "pulse") relayPulse(ch);
    else if (action == "toggle") { if (relayMode(ch) == 1) relayPulse(ch); else relayToggle(ch); }
    else { bleSendLine("{\"ok\":false,\"error\":\"unknown relay action\"}"); return; }
    notifyState("ble");
    JsonDocument r; r["ok"] = true; r["ch"] = ch; r["relay"] = relayState(ch);
    String out; serializeJson(r, out); bleSendLine(out);
    return;
  }
  if (line.startsWith("MODE:")) {
    // MODE:TOGGLE|MOMENTARY[:ch]
    String rest = line.substring(5);
    int colon = rest.indexOf(':');
    String m = colon >= 0 ? rest.substring(0, colon) : rest;
    String chArg = colon >= 0 ? rest.substring(colon + 1) : "";
    m.toLowerCase();
    int ch = bleChannelArg(chArg);
    if (!relayValidChannel(ch)) { bleSendLine("{\"ok\":false,\"error\":\"invalid ch\"}"); return; }
    relaySetMode(ch, m == "momentary" ? 1 : 0);
    notifyState("ble");
    JsonDocument r; r["ok"] = true; r["ch"] = ch; r["mode"] = relayMode(ch) == 1 ? "momentary" : "toggle";
    String out; serializeJson(r, out); bleSendLine(out);
    return;
  }
  if (line.startsWith("BIND:")) {
    // BIND:<owner>|<token>   owner default kernoq if empty prefix "BIND:|<token>"
    String rest = line.substring(5);
    int bar = rest.indexOf('|');
    String owner = bar >= 0 ? rest.substring(0, bar) : "";
    String tok = bar >= 0 ? rest.substring(bar + 1) : "";
    owner.trim(); tok.trim();
    if (!owner.length()) owner = String(BIND_OWNER_DEFAULT);
    if (tok.length() < 32) { bleSendLine("{\"ok\":false,\"error\":\"token required (min 32 chars)\"}"); return; }
    configSetBinding(owner.c_str(), tok.c_str());
    configSave();
    Serial.printf("[ble] binding stored owner=%s\n", owner.c_str());
    bleSendLine("{\"ok\":true,\"msg\":\"binding saved\"}");   // never echo the token
    return;
  }
  if (line == "FACTORY_RESET") { bleSendLine("{\"ok\":true,\"msg\":\"resetting\"}"); bleResetPending = true; return; }
  bleSendLine("{\"ok\":false,\"error\":\"unknown command\"}");
}

class BleRxCallbacks : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic *c) override {
    // Legacy API return type differs: core 2.x returns std::string, core 3.x returns String.
#if ESP_ARDUINO_VERSION_MAJOR >= 3
    String v = c->getValue();
#else
    std::string raw = c->getValue();
    String v(raw.c_str());
#endif
    if (v.length() == 0) return;
    for (size_t i = 0; i < v.length(); i++) {
      char ch = v[i];
      if (ch == '\n' || ch == '\r') {
        if (g_bleBuf.length()) { bleHandleLine(g_bleBuf); g_bleBuf = ""; }
      } else if (g_bleBuf.length() < 320) {
        g_bleBuf += ch;
      }
    }
  }
};

class BleServerCallbacks : public BLEServerCallbacks {
  void onConnect(BLEServer *) override { g_bleConnected = true; Serial.println("[ble] connected"); }
  void onDisconnect(BLEServer *s) override { g_bleConnected = false; Serial.println("[ble] disconnected"); s->getAdvertising()->start(); }
};

static void bleBegin() {
  char name[24];
  snprintf(name, sizeof(name), "KernoQ-RELAY-%04X", (unsigned)(ESP.getEfuseMac() & 0xFFFF));
  BLEDevice::init(name);
  BLEDevice::setPower(ESP_PWR_LVL_P9);
  BLEServer *srv = BLEDevice::createServer();
  srv->setCallbacks(new BleServerCallbacks());
  BLEService *svc = srv->createService("6E400001-B5A3-F393-E0A9-E50E24DCCA9E");
  g_bleTx = svc->createCharacteristic("6E400003-B5A3-F393-E0A9-E50E24DCCA9E", BLECharacteristic::PROPERTY_NOTIFY);
  g_bleTx->addDescriptor(new BLE2902());
  g_bleRx = svc->createCharacteristic("6E400002-B5A3-F393-E0A9-E50E24DCCA9E",
      BLECharacteristic::PROPERTY_WRITE | BLECharacteristic::PROPERTY_WRITE_NR);
  g_bleRx->setCallbacks(new BleRxCallbacks());
  svc->start();
  BLEAdvertising *adv = BLEDevice::getAdvertising();
  adv->addServiceUUID(svc->getUUID());
  adv->setScanResponse(true);
  adv->setMinPreferred(0x06);
  adv->start();
  Serial.printf("[ble] advertising as %s\n", name);
}

// ---------- Button (GPIO14): short press toggles ch1, 5s long press = factory reset ----------
static bool g_btnLast = HIGH;
static uint32_t g_btnDownAt = 0;
static bool g_btnPressed = false;
static bool g_btnLongFired = false;

static void buttonTick() {
  bool raw = digitalRead(PIN_BUTTON);
  uint32_t now = millis();
  if (raw == LOW && g_btnLast == HIGH) {
    g_btnDownAt = now;
    g_btnPressed = true;
    g_btnLongFired = false;
  }
  g_btnLast = raw;
  if (g_btnPressed && raw == LOW && !g_btnLongFired && now - g_btnDownAt >= BUTTON_LONG_PRESS_MS) {
    g_btnLongFired = true;
    factoryResetNow();  // does not return (restart)
  }
  if (raw == HIGH && g_btnPressed) {
    uint32_t held = now - g_btnDownAt;
    g_btnPressed = false;
    if (!g_btnLongFired && held >= BUTTON_DEBOUNCE_MS) {
      if (relayMode(1) == 1) relayPulse(1); else relayToggle(1);
      notifyState("button");
      Serial.printf("[btn] short press (%lums) -> ch1 relay=%d\n", (unsigned long)held, relayState(1) ? 1 : 0);
    }
  }
}

static bool g_provStarted = false;
static bool g_assistStarted = false;
static uint32_t g_lastWifiRetry = 0;

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\n[aurora] AuroraRelay ESP32 boot (multi-channel)");
  configLoad();
  relayInit();
  scheduleBegin();
  mqttBegin();
  buttonTick();

  bool wifiConfigured = g_cfg.wifiSsid[0] != 0;
  if (!wifiConfigured) {
    // First boot (or after factory reset): start BLE + SoftAP hotspot provisioning.
    Serial.println("[aurora] no Wi-Fi configured -> provisioning mode");
    provisionBegin();
    bleBegin();
    g_provStarted = true;
  } else {
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.begin(g_cfg.wifiSsid, g_cfg.wifiPass);
    Serial.printf("[aurora] connecting Wi-Fi '%s'\n", g_cfg.wifiSsid);
  }
}

void loop() {
  buttonTick();
  relayTick();
  scheduleLoop();
  if (bleResetPending) { bleResetPending = false; factoryResetNow(); }
  if (g_provStarted) {
    provisionLoop();
    // If the portal saved Wi-Fi and we got an IP, localWebHandle() reboots.
    // Otherwise keep serving the portal.
  } else if (WiFi.status() == WL_CONNECTED) {
    scheduleOnWifiConnected();
    // Unpaired but has Wi-Fi (e.g. device record was deleted in the console):
    // run the MQTT provisioning client and expose the pairing-assist hotspot
    // portal so the account binding token can be entered/updated.
    if (!g_cfg.paired && !g_assistStarted) {
      g_assistStarted = localWebAssistStart();
    } else if (g_cfg.paired && g_assistStarted) {
      localWebAssistStop();
      g_assistStarted = false;
      localWebStop();
    }
    if (g_assistStarted) localWebHandle();
    mqttLoop();
  } else {
    // Reconnect Wi-Fi every 15 s while keeping the relay state.
    if (millis() - g_lastWifiRetry > 15000) {
      g_lastWifiRetry = millis();
      WiFi.disconnect();
      WiFi.begin(g_cfg.wifiSsid, g_cfg.wifiPass);
    }
#if PIN_STATUS_LED != 255
    digitalWrite(PIN_STATUS_LED, (millis() / 500) % 2);
#endif
  }
  delay(2);
}
