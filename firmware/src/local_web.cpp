#include "local_web.h"
#include "app_config.h"
#include "config.h"
#include "relay_ctrl.h"
#include "status.h"
#include <ArduinoJson.h>
#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include "provisioning.h"

// Embedded management portal (stored in flash, no filesystem upload needed).
static const char PORTAL_HTML[] PROGMEM = R"HTML(<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AuroraRelay 设备配网</title><style>
:root{--bg:#0f1420;--card:#182132;--line:#2a3852;--txt:#e8eefc;--mut:#8fa2c4;--acc:#3da1ff;--ok:#25c281;--warn:#ffb020}
*{box-sizing:border-box}body{margin:0;background:linear-gradient(160deg,#0b1020,#0f1a2e 55%,#0c1526);color:var(--txt);font:15px/1.55 system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;min-height:100vh}
.wrap{max-width:520px;margin:0 auto;padding:22px 14px 40px}
h1{font-size:20px;margin:0 0 2px;letter-spacing:.5px}.sub{color:var(--mut);font-size:13px;margin-bottom:16px}
.card{background:rgba(24,33,50,.92);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:14px;box-shadow:0 10px 30px rgba(0,0,0,.25)}
.card h2{font-size:14px;margin:0 0 10px;color:#bcd0f2;font-weight:600;letter-spacing:.5px}
label{display:block;font-size:12.5px;color:var(--mut);margin:10px 0 4px}
input,select{width:100%;padding:10px 12px;border-radius:9px;border:1px solid var(--line);background:#101827;color:var(--txt);font-size:14px;outline:none}
input:focus{border-color:var(--acc)}input[readonly]{color:#9fb3d6}
.row{display:flex;gap:10px}.row>*{flex:1}
button{width:100%;padding:11px;border:0;border-radius:9px;background:linear-gradient(180deg,#3da1ff,#1f7ee0);color:#fff;font-size:14.5px;font-weight:600;cursor:pointer;margin-top:12px}
button.sec{background:#243149;color:#cfe0ff}button:active{transform:translateY(1px)}
.kv{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px dashed #223050;font-size:13.5px}.kv:last-child{border:0}.kv b{color:#fff;font-weight:600}
.pill{display:inline-block;padding:2px 9px;border-radius:99px;font-size:12px;background:#1d3556;color:#8cc4ff}.pill.on{background:#0f3a29;color:#4fe0a6}.pill.off{background:#3a2a12;color:#ffc266}
.code{font:600 26px/1.2 ui-monospace,Consolas,monospace;letter-spacing:5px;color:#fff;background:#0e1727;border:1px dashed #31486b;border-radius:10px;padding:12px;text-align:center;margin-top:6px}
.msg{margin-top:10px;font-size:13px;color:var(--ok);min-height:20px}.msg.err{color:#ff7a7a}
.small{font-size:12px;color:var(--mut)}.dev{font:12px ui-monospace,Consolas,monospace;color:#9fc6ff;word-break:break-all}
</style></head><body><div class="wrap">
<h1>AuroraRelay 设备管理</h1><div class="sub">ESP32 继电器 Wi-Fi 配网 / 蓝牙热点 / 配对码</div>

<div class="card"><h2>设备信息</h2>
<div class="kv"><span>设备 ID</span><b id="devid" class="dev">-</b></div>
<div class="kv"><span>固件版本</span><b id="fw">-</b></div>
<div class="kv"><span>状态</span><b id="status" class="pill">读取中</b></div>
<div class="kv"><span>继电器 (低电平触发)</span><b id="relay" class="pill">-</b></div>
</div>

<div class="card"><h2>首次启动：蓝牙热点 / 配网</h2>
<div class="small">打开手机蓝牙，搜索并连接 <b>AuroraRelay-XXXX</b>（BLE 配网），或直接在浏览器访问热点 <b>AuroraRelay-XXXX</b>（密码 aurora1234）打开本页面。</div>
<div class="row"><div><div class="kv"><span>BLE 广播名</span><b id="ble">-</b></div>
<div class="kv"><span>热点 SSID</span><b id="ap">-</b></div></div></div>
<label>认领令牌 (Claim Token，添加设备时出示)</label><div class="code" id="claimtoken" style="font-size:13px;letter-spacing:1px">----------------</div>
<div class="small">令牌由芯片 eFuse MAC 派生，恢复出厂后不变。商业平台添加设备时输入此令牌即可完成绑定。</div>
</div>

<div class="card"><h2>Wi-Fi 联网</h2>
<label>Wi-Fi 名称 (2.4GHz)</label><input id="ssid" placeholder="例如 HomeWiFi" autocomplete="off">
<label>Wi-Fi 密码</label><input id="pass" type="password" placeholder="留空表示开放网络">
<div class="row"><div><label>MQTT 服务器</label><input id="mqtt" placeholder="10.0.1.70"></div><div><label>端口</label><input id="port" value="1883"></div></div>
<button onclick="saveWifi()">保存并连接</button>
<div class="msg" id="wmsg"></div>
<div class="small">联网成功后设备会自动出现在商业平台的“未配对设备”里，或用上面的配对码在平台添加。</div>
</div>

<div class="card"><h2>继电器本地控制</h2>
<div class="row"><button class="sec" onclick="ctl('toggle')">切换</button><button onclick="ctl('on')">吸合</button><button class="sec" onclick="ctl('off')">释放</button></div>
<div class="row"><div><label>工作模式</label><select id="mode" onchange="setMode(this.value)"><option value="toggle">切换 (自锁)</option><option value="momentary">点动 (脉冲)</option></select></div><div><label>点动脉冲 (ms)</label><input id="pulse" type="number" min="100" max="600000" value="1000" onchange="setPulse(this.value)"></div></div>
<div class="msg" id="cmsg"></div>
</div>

<div class="card"><h2>重置</h2>
<div class="small">设备上电后长按按键 5 秒：清除 Wi-Fi、MQTT 和配对信息并重启（恢复出厂）。</div>
<button class="sec" onclick="resetDev()">远程恢复出厂设置</button>
<div class="msg" id="rmsg"></div>
</div>
<div class="small" style="text-align:center">AuroraRelay · ESP32 · 低电平触发继电器</div>
</div>
<script>
async function api(path,opt){const r=await fetch(path,opt);return r.ok?r.json():Promise.reject(new Error(await r.text()))}
async function refresh(){try{const s=await api('/api/status');const $=id=>document.getElementById(id);
$('devid').textContent=s.device_id;$('fw').textContent=s.fw;$('status').textContent=s.online?'已联网':'未联网';$('status').className='pill '+(s.online?'on':'off');
$('relay').textContent=s.relay?'吸合 (ON)':'释放 (OFF)';$('relay').className='pill '+(s.relay?'on':'off');
$('ble').textContent='AuroraRelay-'+s.ap_suffix;$('ap').textContent='AuroraRelay-'+s.ap_suffix;$('claimtoken').textContent=s.device_token||'----------------';
if(document.activeElement!==$('ssid'))$('ssid').value=s.wifi_ssid||'';if(document.activeElement!==$('mqtt'))$('mqtt').value=s.mqtt_host||'';
$('port').value=s.mqtt_port||1883;$('mode').value=s.mode;$('pulse').value=s.pulse_ms;}catch(e){}}
async function saveWifi(){const m=document.getElementById('wmsg');m.className='msg';m.textContent='连接中…';
try{await api('/api/wifi',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ssid:ssid.value,pass:pass.value,mqtt:mqtt.value,port:+port.value||1883})});m.textContent='已保存，设备正在连接 Wi-Fi…（热点将在联网后关闭）';setTimeout(refresh,1500)}catch(e){m.className='msg err';m.textContent='保存失败: '+e.message}}
async function ctl(a){const m=document.getElementById('cmsg');try{await api('/api/relay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:a})});m.className='msg';m.textContent='已发送: '+a;setTimeout(refresh,300)}catch(e){m.className='msg err';m.textContent='失败: '+e.message}}
async function setMode(v){try{await api('/api/relay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'mode',mode:v})});refresh()}catch(e){}}
async function setPulse(v){try{await api('/api/relay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'pulse_ms',ms:+v})})}catch(e){}}
async function resetDev(){if(!confirm('确定恢复出厂设置？将清除 Wi-Fi/配对信息并重启。'))return;const m=document.getElementById('rmsg');try{await api('/api/reset',{method:'POST'});m.className='msg';m.textContent='设备正在重启…'}catch(e){m.className='msg err';m.textContent='失败: '+e.message}}
refresh();setInterval(refresh,3000);
</script></body></html>)HTML";

static WebServer *g_srv = nullptr;
static DNSServer *g_dns = nullptr;
static bool g_running = false;
static bool g_apMode = false;
static bool g_pendingReset = false;
static uint32_t g_lastApCheck = 0;

static String apSuffix() {
  char buf[8];
  snprintf(buf, sizeof(buf), "%04X", (unsigned)(ESP.getEfuseMac() & 0xFFFF));
  return String(buf);
}

static void sendJson(WebServer &s, const JsonDocument &doc, int code = 200) {
  String out;
  serializeJson(doc, out);
  s.sendHeader("Cache-Control", "no-store");
  s.send(code, "application/json", out);
}

static String arg(WebServer &s, const char *name, const String &def = "") {
  if (s.hasArg(name)) return s.arg(name);
  return def;
}

static void handleStatus(WebServer &s) {
  StaticJsonDocument<512> d;
  d["device_id"] = deviceIdString();
  d["device_token"] = deviceTokenString();
  d["ap_suffix"] = apSuffix();
  d["fw"] = AURORA_FW_VERSION;
  d["online"] = WiFi.status() == WL_CONNECTED;
  d["ip"] = WiFi.localIP().toString();
  d["rssi"] = WiFi.RSSI();
  d["mac"] = WiFi.macAddress();
  d["relay"] = relayState();
  d["desired"] = relayDesired();
  d["mode"] = relayMode() == 1 ? "momentary" : "toggle";
  d["pulse_ms"] = relayPulseMs();
  d["wifi_ssid"] = g_cfg.wifiSsid;
  d["mqtt_host"] = g_cfg.mqttHost;
  d["mqtt_port"] = g_cfg.mqttPort;
  d["paired"] = g_cfg.paired;
  d["mqtt_connected"] = mqttConnected();
  d["ap_mode"] = g_apMode;
  d["factory_reset_sec"] = BUTTON_LONG_PRESS_MS / 1000;
  d["gpio_relay"] = PIN_RELAY;
  d["active_low"] = RELAY_ACTIVE_LOW;
  sendJson(s, d);
}

static void handleWifi(WebServer &s) {
  String body = s.arg("plain");
  StaticJsonDocument<512> in;
  if (deserializeJson(in, body)) { s.send(400, "application/json", "{\"error\":\"bad json\"}"); return; }
  const char *ssid = in["ssid"] | "";
  const char *pass = in["pass"] | "";
  const char *mqtt = in["mqtt"] | "";
  uint16_t port = in["port"] | 1883;
  if (!ssid[0]) { s.send(400, "application/json", "{\"error\":\"ssid required\"}"); return; }
  strlcpy(g_cfg.wifiSsid, ssid, sizeof(g_cfg.wifiSsid));
  strlcpy(g_cfg.wifiPass, pass, sizeof(g_cfg.wifiPass));
  if (mqtt[0]) strlcpy(g_cfg.mqttHost, mqtt, sizeof(g_cfg.mqttHost));
  if (port) g_cfg.mqttPort = port;
  configSave();
  s.send(200, "application/json", "{\"ok\":true}");
  // Try to join the new Wi-Fi; keep the AP for the confirmation window.
  WiFi.mode(WIFI_AP_STA);
  WiFi.begin(g_cfg.wifiSsid, g_cfg.wifiPass);
  g_lastApCheck = millis();
}

static void handleRelay(WebServer &s) {
  StaticJsonDocument<256> in;
  if (deserializeJson(in, s.arg("plain"))) { s.send(400, "application/json", "{\"error\":\"bad json\"}"); return; }
  const char *action = in["action"] | "";
  if (!strcmp(action, "on")) { if (relayMode() == 1) relayPulse(); else relaySet(true); }
  else if (!strcmp(action, "off")) relaySet(false);
  else if (!strcmp(action, "toggle")) { if (relayMode() == 1) relayPulse(); else relayToggle(); }
  else if (!strcmp(action, "pulse")) relayPulse();
  else if (!strcmp(action, "mode")) relaySetMode(!strcmp(in["mode"] | "toggle", "momentary") ? 1 : 0);
  else if (!strcmp(action, "pulse_ms")) relaySetPulseMs(in["ms"] | (uint32_t)MOMENTARY_PULSE_MS);
  StaticJsonDocument<256> out;
  out["ok"] = true;
  out["relay"] = relayState();
  out["desired"] = relayDesired();
  out["mode"] = relayMode() == 1 ? "momentary" : "toggle";
  out["pulse_ms"] = relayPulseMs();
  sendJson(s, out);
  notifyState("local");
}

static void handleReset(WebServer &s) {
  s.send(200, "application/json", "{\"ok\":true}");
  delay(150);
  g_pendingReset = true;
}

static void handleNotFound(WebServer &s) {
  if (g_apMode) {
    // Captive portal: redirect any unknown host to the portal.
    s.sendHeader("Location", String("http://") + WiFi.softAPIP().toString() + "/");
    s.send(302, "text/plain", "");
  } else {
    s.send(404, "application/json", "{\"error\":\"not found\"}");
  }
}

void localWebBegin() {
  if (!g_srv) g_srv = new WebServer(80);
  if (!g_dns) g_dns = new DNSServer();
  g_srv->on("/", HTTP_GET, [&]() { g_srv->send_P(200, "text/html", PORTAL_HTML); });
  g_srv->on("/api/status", HTTP_GET, [&]() { handleStatus(*g_srv); });
  g_srv->on("/api/wifi", HTTP_POST, [&]() { handleWifi(*g_srv); });
  g_srv->on("/api/relay", HTTP_POST, [&]() { handleRelay(*g_srv); });
  g_srv->on("/api/reset", HTTP_POST, [&]() { handleReset(*g_srv); });
  g_srv->onNotFound([&]() { handleNotFound(*g_srv); });
  g_srv->begin();
  g_running = true;
}

void localWebSetApMode(bool apOnly) {
  g_apMode = apOnly;
  if (apOnly && g_dns) {
    g_dns->setErrorReplyCode(DNSReplyCode::NoError);
    g_dns->start(53, "*", WiFi.softAPIP());
  }
}

bool localWebIsRunning() { return g_running; }

void localWebHandle() {
  if (!g_running) return;
  g_srv->handleClient();
  if (g_dns) g_dns->processNextRequest();
  if (g_pendingReset) { g_pendingReset = false; factoryResetNow(); }
  // After credentials were saved, once the station is connected, drop the AP
  // and reboot into normal operation so the MQTT client picks up new settings.
  if (g_lastApCheck && millis() - g_lastApCheck > 4000 && WiFi.status() == WL_CONNECTED && g_apMode) {
    Serial.printf("[prov] joined %s, ip=%s -> reboot\n", g_cfg.wifiSsid, WiFi.localIP().toString().c_str());
    delay(1500);
    ESP.restart();
  }
}

void localWebStop() {
  if (!g_running) return;
  if (g_srv) g_srv->stop();
  if (g_dns) g_dns->stop();
  g_running = false;
  g_apMode = false;
  g_lastApCheck = 0;
}
