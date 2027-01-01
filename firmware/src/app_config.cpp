#include "app_config.h"
#include <Preferences.h>
#include <esp_random.h>
#include <AuroraSha256.h>

DeviceConfig g_cfg;

static const char *NVS_NS = "aurora";
static Preferences prefs;

void configApplyDefaults() {
  memset(&g_cfg, 0, sizeof(g_cfg));
  g_cfg.mqttPort = AURORA_DEFAULT_MQTT_PORT;
  strlcpy(g_cfg.mqttHost, AURORA_DEFAULT_MQTT_HOST, sizeof(g_cfg.mqttHost));
  strlcpy(g_cfg.owner, "kernoq", sizeof(g_cfg.owner));   // default bound account; token has no default
}

bool configBound() { return g_cfg.owner[0] && g_cfg.bindToken[0]; }

void configSetBinding(const char *owner, const char *token) {
  if (owner && owner[0]) strlcpy(g_cfg.owner, owner, sizeof(g_cfg.owner));
  if (token && token[0]) strlcpy(g_cfg.bindToken, token, sizeof(g_cfg.bindToken));
  g_cfg.bound = configBound();
}

static void ensureDeviceToken() {
  if (strlen(g_cfg.deviceToken) == 24) return;
  // Deterministic per-chip claim secret (so it survives factory_reset via NVS
  // clear only if we re-derive it from the eFuse MAC). 24 hex chars.
  uint8_t out[32];
  uint64_t mac = ESP.getEfuseMac();
  static const char salt[] = "AuroraRelay-Device-Claim-v1";
  AuroraSha256 sha;
  sha.update((const uint8_t *)salt, sizeof(salt) - 1);
  sha.update((const uint8_t *)&mac, sizeof(mac));
  sha.finalize(out);
  static const char hex[] = "0123456789abcdef";
  for (int i = 0; i < 12; i++) {
    g_cfg.deviceToken[i * 2] = hex[out[i] >> 4];
    g_cfg.deviceToken[i * 2 + 1] = hex[out[i] & 0x0F];
  }
  g_cfg.deviceToken[24] = 0;
}

void configLoad() {
  configApplyDefaults();
  if (!prefs.begin(NVS_NS, true)) {
    Serial.println("[cfg] nvs open (read) failed");
  } else {
    g_cfg.mqttPort = prefs.getUShort("mqttPort", AURORA_DEFAULT_MQTT_PORT);
    if (g_cfg.mqttPort == 0) g_cfg.mqttPort = AURORA_DEFAULT_MQTT_PORT;
    String v;
    v = prefs.getString("wifiSsid", ""); strlcpy(g_cfg.wifiSsid, v.c_str(), sizeof(g_cfg.wifiSsid));
    v = prefs.getString("wifiPass", ""); strlcpy(g_cfg.wifiPass, v.c_str(), sizeof(g_cfg.wifiPass));
    v = prefs.getString("mqttHost", ""); strlcpy(g_cfg.mqttHost, v.c_str(), sizeof(g_cfg.mqttHost));
    v = prefs.getString("mqttUser", ""); strlcpy(g_cfg.mqttUser, v.c_str(), sizeof(g_cfg.mqttUser));
    v = prefs.getString("mqttPass", ""); strlcpy(g_cfg.mqttPass, v.c_str(), sizeof(g_cfg.mqttPass));
    v = prefs.getString("topicPrefix", ""); strlcpy(g_cfg.topicPrefix, v.c_str(), sizeof(g_cfg.topicPrefix));
    v = prefs.getString("stateTopic", ""); strlcpy(g_cfg.stateTopic, v.c_str(), sizeof(g_cfg.stateTopic));
    v = prefs.getString("configTopic", ""); strlcpy(g_cfg.configTopic, v.c_str(), sizeof(g_cfg.configTopic));
    v = prefs.getString("deviceToken", ""); strlcpy(g_cfg.deviceToken, v.c_str(), sizeof(g_cfg.deviceToken));
    g_cfg.paired = prefs.getBool("paired", false);
    v = prefs.getString("owner", "kernoq"); strlcpy(g_cfg.owner, v.c_str(), sizeof(g_cfg.owner));
    v = prefs.getString("bindToken", ""); strlcpy(g_cfg.bindToken, v.c_str(), sizeof(g_cfg.bindToken));
    prefs.end();
  }
  g_cfg.bound = configBound();
  if (!g_cfg.owner[0]) strlcpy(g_cfg.owner, "kernoq", sizeof(g_cfg.owner));
  if (!g_cfg.mqttHost[0]) strlcpy(g_cfg.mqttHost, AURORA_DEFAULT_MQTT_HOST, sizeof(g_cfg.mqttHost));
  ensureDeviceToken();
  Serial.printf("[cfg] loaded wifi=%s mqtt=%s:%u paired=%d bound=%d\n", g_cfg.wifiSsid, g_cfg.mqttHost, g_cfg.mqttPort, g_cfg.paired ? 1 : 0, g_cfg.bound ? 1 : 0);
}

void configSave() {
  if (!prefs.begin(NVS_NS, false)) {
    Serial.println("[cfg] nvs open (write) failed");
    return;
  }
  prefs.putString("wifiSsid", g_cfg.wifiSsid);
  prefs.putString("wifiPass", g_cfg.wifiPass);
  prefs.putString("mqttHost", g_cfg.mqttHost);
  prefs.putUShort("mqttPort", g_cfg.mqttPort);
  prefs.putString("mqttUser", g_cfg.mqttUser);
  prefs.putString("mqttPass", g_cfg.mqttPass);
  prefs.putString("topicPrefix", g_cfg.topicPrefix);
  prefs.putString("stateTopic", g_cfg.stateTopic);
  prefs.putString("configTopic", g_cfg.configTopic);
  prefs.putString("deviceToken", g_cfg.deviceToken);
  prefs.putBool("paired", g_cfg.paired);
  prefs.putString("owner", g_cfg.owner);
  prefs.putString("bindToken", g_cfg.bindToken);
  prefs.end();
  Serial.println("[cfg] saved");
}

void configFactoryReset() {
  if (prefs.begin(NVS_NS, false)) { prefs.clear(); prefs.end(); }
  Preferences r;
  if (r.begin("relay", false)) { r.clear(); r.end(); }
}
