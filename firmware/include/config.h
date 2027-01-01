#pragma once
#include <stdint.h>

// ============================================================================
// KerneQ/AuroraRelay ESP32 firmware configuration
// Target board: generic ESP32 DevKit (ESP32-WROOM-32, 4 MB flash)
// ============================================================================

// ---------------------------------------------------------------------------
// Hardware mapping (multi-channel relay board, active-low by default)
// ---------------------------------------------------------------------------
// Relay module IN pins, indexed by channel-1 (ch 1..N). Default 4 channels.
// Step D: default active-HIGH trigger (RELAY_ACTIVE_LOW = false):
//   HIGH = relay energised (ON)   LOW = relay released (OFF)
// All channels use the same RELAY_ACTIVE_LOW polarity.
static constexpr uint8_t CHANNEL_COUNT = 4;
static constexpr uint8_t PIN_RELAYS[CHANNEL_COUNT] = {26, 27, 25, 33};

// Single push button between PIN_BUTTON and GND (internal pull-up enabled).
// Short press  : toggle channel 1 (or jog pulse in momentary mode)
// Long press 5s: factory reset Wi-Fi / pairing / owner binding / home config, then reboot
static constexpr uint8_t PIN_BUTTON = 14;
// Optional status LED (active-high). Set to 255 to disable.
static constexpr uint8_t PIN_STATUS_LED = 2;

// Master polarity for all relay outputs. Keep as-is for the existing active-low modules.
static constexpr bool RELAY_ACTIVE_LOW = false;

static constexpr uint32_t BUTTON_LONG_PRESS_MS = 5000;
static constexpr uint32_t BUTTON_DEBOUNCE_MS = 40;
// Default pulse length used by momentary (jog) mode.
static constexpr uint32_t MOMENTARY_PULSE_MS = 1000;
static constexpr uint8_t SCHED_MAX_PER_CHANNEL = 8;      // Step E: max schedules per channel
static constexpr const char *SCHED_DEFAULT_TZ = "CST-8";   // POSIX TZ for Asia/Shanghai (UTC+8)
static constexpr const char *SCHED_DEFAULT_NTP = "ntp.aliyun.com";
static constexpr uint32_t PULSE_MS_MIN = 100;
static constexpr uint32_t PULSE_MS_MAX = 600000;
static constexpr uint16_t MQTT_PORT = 1883;

// ---------------------------------------------------------------------------
// Access Point used for provisioning (fixed SSID/password, Step D)
// ---------------------------------------------------------------------------
static constexpr const char *AP_SSID = "KernoQ-RELAY";
static constexpr const char *AP_PASSWORD = "kernoq1234"; // >= 8 chars (WPA2)

// ---------------------------------------------------------------------------
// MQTT topics. {id} is "esp32-xxxxxxxx" (low 32 bits of eFuse MAC as 8 hex).
// Topics are unchanged from the single-channel firmware for compatibility.
// ---------------------------------------------------------------------------
static constexpr const char *TOPIC_PAIR = "aurora/pair/{id}";
static constexpr const char *TOPIC_PAIR_ACK = "aurora/pair-ack/{id}";

// Product-level MQTT broker provisioned at build time (set via build_flags in
// platformio.ini, e.g. -DAURORA_DEFAULT_MQTT_HOST=\"10.0.1.70\").
#ifndef AURORA_DEFAULT_MQTT_HOST
#define AURORA_DEFAULT_MQTT_HOST ""
#endif
#ifndef AURORA_DEFAULT_MQTT_PORT
#define AURORA_DEFAULT_MQTT_PORT 1883
#endif

// ---------------------------------------------------------------------------
// MQTT provisioning (pairing) account — Step B. Broker requires authentication
// (allow_anonymous false). This is a dedicated, low-privilege broker account
// that can only publish aurora/pair/# and read aurora/pair-ack/#.
// Override at build time with -DAURORA_PROV_USER / -DAURORA_PROV_PASS
// (legacy names KERNOQ_PROV_USER / KERNOQ_PROV_PASS also accepted).
// ---------------------------------------------------------------------------
#ifndef AURORA_PROV_USER
#define AURORA_PROV_USER "provision"
#endif
#ifndef AURORA_PROV_PASS
#define AURORA_PROV_PASS ""
#endif
#ifndef AURORA_DEFAULT_MQTT_TLS
#define AURORA_DEFAULT_MQTT_TLS 0
#endif
static constexpr uint16_t MQTT_PORT_TLS = 8883;

// Binding defaults (Step B): the account owner the device should bind to.
// The binding token has NO default and must be entered during provisioning.
static constexpr const char *BIND_OWNER_DEFAULT = "kernoq";