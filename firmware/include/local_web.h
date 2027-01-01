#pragma once
// Small local HTTP server used for Wi-Fi provisioning and management.
#include <Arduino.h>
#include <WiFi.h>

void localWebBegin();
void localWebHandle();
void localWebStop();
void localWebSetApMode(bool apOnly);
bool localWebIsRunning();
bool localWebAssistStart();
void localWebAssistStop();
