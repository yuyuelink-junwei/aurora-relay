#pragma once
// Persistent configuration stored in NVS (preferences, namespace "aurora").
#include <Arduino.h>
#include <config.h>

struct DeviceConfig {
  char wifiSsid[33];
  char wifiPass[65];
  char mqttHost[64];
  uint16_t mqttPort;
  char mqttUser[33];
  char mqttPass[65];
  char topicPrefix[64];      // e.g. "aurora/d/esp32-ab12cd34/cmd" (may be empty before pairing)
  char stateTopic[96];
  char configTopic[96];
  char deviceToken[32];      // 24-hex-char claim secret printed in the provisioning portal
  bool paired;               // true once the backend confirmed the pairing
};

extern DeviceConfig g_cfg;

void configLoad();
void configSave();
void configApplyDefaults();
void configFactoryReset();
