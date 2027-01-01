#pragma once

// ============================================================================
// AuroraRelay ESP32 firmware configuration
// Target board: generic ESP32 DevKit (ESP32-WROOM-32, 4 MB flash)
// ============================================================================

// ---------------------------------------------------------------------------
// Hardware mapping (active-low relay module)
// ---------------------------------------------------------------------------
// Relay module IN pin (active LOW: 0 V switches the relay ON).
static constexpr uint8_t PIN_RELAY = 26;
// Push button wired between PIN_BUTTON and GND (internal pull-up enabled).
// Short press  : toggle the relay (as long as setup mode is not active)
// Long press 5s: factory reset Wi-Fi / pairing / home config, then reboot
static constexpr uint8_t PIN_BUTTON = 27;
// Optional status LED (active-high). Set to 255 to disable.
static constexpr uint8_t PIN_STATUS_LED = 2;
// Optional active-low reset input for external watchdog / supervisor.
// Set to 255 to disable.
static constexpr uint8_t PIN_EXTERNAL_RESET = 255;

static constexpr bool RELAY_ACTIVE_LOW = true;
static constexpr uint32_t BUTTON_LONG_PRESS_MS = 5000;
static constexpr uint32_t BUTTON_DEBOUNCE_MS = 40;
// Pulse length used by momentary (jog) mode.
static constexpr uint32_t MOMENTARY_PULSE_MS = 1000;
static constexpr uint16_t MQTT_PORT = 1883;

// ---------------------------------------------------------------------------
// Access Point used for first-time provisioning
// ---------------------------------------------------------------------------
static constexpr const char *AP_PASSWORD = "aurora1234"; // >= 8 chars (WPA2)

// ---------------------------------------------------------------------------
// MQTT topics. {id} is the 12-hex-char device id (Ethernet MAC without colons).
// The backend pairs the device by its id + pairing code, then publishes the
// per-device credentials (MQTT user/pass and topic prefix) to the device.
// ---------------------------------------------------------------------------
static constexpr const char *TOPIC_PREFIX_CTRL = "aurora/d/{id}/cmd";
static constexpr const char *TOPIC_PREFIX_STATE = "aurora/d/{id}/state";
static constexpr const char *TOPIC_PREFIX_CONFIG = "aurora/d/{id}/config";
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
