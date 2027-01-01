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
  char topicPrefix[64];      // legacy field, kept for compatibility
  char stateTopic[96];
  char configTopic[96];
  // Legacy factory claim token (derived from MAC) - deprecated for pairing,
  // kept only so old provisioning pages/tests do not crash.
  char deviceToken[32];
  bool paired;               // true once the backend confirmed the pairing
  // ---- Account binding (Step B): written during provisioning, cleared on factory reset.
  char owner[33];            // bound account username, default "kernoq"
  char bindToken[97];        // account binding token (secret, never sent over MQTT)
  bool bound;                // owner + bindToken present
};

extern DeviceConfig g_cfg;

void configLoad();
void configSave();
void configApplyDefaults();
void configFactoryReset();
bool configBound();
void configSetBinding(const char *owner, const char *token);
