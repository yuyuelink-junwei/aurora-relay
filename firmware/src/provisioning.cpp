#include "provisioning.h"
#include "app_config.h"
#include "config.h"
#include "local_web.h"
#include "relay_ctrl.h"
#include "status.h"
#include <WiFi.h>
#include <esp_random.h>

static bool g_provActive = false;
static uint32_t g_provStart = 0;
static bool g_apOnly = false;

void provisionBegin() {
  if (g_provActive) return;
  g_provActive = true;
  g_apOnly = false;
  g_provStart = millis();
  // 1) SoftAP hotspot "AuroraRelay-XXXX" + captive portal on 192.168.4.1
  WiFi.mode(WIFI_AP);
  String ssid = String("AuroraRelay-") + String((uint32_t)(ESP.getEfuseMac() & 0xFFFF), HEX);
  ssid.toUpperCase();
  WiFi.softAP(ssid.c_str(), AP_PASSWORD, 1, false, 4);
  Serial.printf("[prov] AP '%s' ip=%s pass=%s\n", ssid.c_str(), WiFi.softAPIP().toString().c_str(), AP_PASSWORD);
  localWebBegin();
  localWebSetApMode(true);
}

void provisionStop() {
  if (!g_provActive) return;
  g_provActive = false;
  localWebStop();
  WiFi.softAPdisconnect(true);
}

bool provisionActive() { return g_provActive; }

void provisionLoop() {
  if (!g_provActive) return;
  localWebHandle();
  // Safety: stop the hotspot after 10 minutes without actions to save power.
  if (millis() - g_provStart > 10u * 60u * 1000u) {
    Serial.println("[prov] timeout, stopping AP");
    provisionStop();
  }
}

void factoryResetNow() {
  Serial.println("[reset] long press detected, factory reset");
#if PIN_STATUS_LED != 255
  for (int i = 0; i < 6; i++) { digitalWrite(PIN_STATUS_LED, HIGH); delay(80); digitalWrite(PIN_STATUS_LED, LOW); delay(80); }
#endif
  configFactoryReset();
  delay(200);
  ESP.restart();
}
