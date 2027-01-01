#pragma once
// BLE + SoftAP provisioning and long-press factory reset handling.
#include <Arduino.h>

void provisionBegin();
void provisionLoop();
void provisionStop();
bool provisionActive();
// Called from the button handler when the long press elapsed.
void factoryResetNow();
