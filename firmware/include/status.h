#pragma once
#include <Arduino.h>

// Push the current state to the backend over MQTT (retained).
void notifyState(const char *source = "device");
void onMqttConnected();
bool mqttConnected();
void mqttBegin();
void mqttLoop();
void mqttReconnect();
String deviceIdString();
String deviceTokenString();
