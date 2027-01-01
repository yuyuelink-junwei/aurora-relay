#include "local_web.h"
#include "app_config.h"
#include "config.h"
#include "relay_ctrl.h"
#include "status.h"
#include "schedule.h"
#include <ArduinoJson.h>
#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include "provisioning.h"

// Embedded management portal (stored in flash, no filesystem upload needed).
static const char PORTAL_HTML[] PROGMEM = R"HTML(<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>KernoQ网络继电器控制台 · 设备配网</title><style>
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
button.sec{background:#243149;color:#cfe0ff}button.sm{padding:7px;font-size:13px;margin-top:8px}button:active{transform:translateY(1px)}
.kv{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px dashed #223050;font-size:13.5px}.kv:last-child{border:0}.kv b{color:#fff;font-weight:600}
.pill{display:inline-block;padding:2px 9px;border-radius:99px;font-size:12px;background:#1d3556;color:#8cc4ff}.pill.on{background:#0f3a29;color:#4fe0a6}.pill.off{background:#3a2a12;color:#ffc266}
.code{font:600 26px/1.2 ui-monospace,Consolas,monospace;letter-spacing:5px;color:#fff;background:#0e1727;border:1px dashed #31486b;border-radius:10px;padding:12px;text-align:center;margin-top:6px}
.msg{margin-top:10px;font-size:13px;color:var(--ok);min-height:20px}.msg.err{color:#ff7a7a}
.small{font-size:12px;color:var(--mut)}.dev{font:12px ui-monospace,Consolas,monospace;color:#9fc6ff;word-break:break-all}
.ch{border:1px solid #263a58;border-radius:11px;padding:10px 12px;margin-top:10px;background:#101a2c}
.chhead{display:flex;align-items:center;justify-content:space-between;font-weight:600;font-size:14px}.dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#54657f;margin-right:7px}.dot.on{background:#25c281;box-shadow:0 0 8px #25c281}
</style></head><body><div class="wrap">
<h1>KernoQ网络继电器控制台</h1><div class="sub">ESP32 多路继电器 Wi-Fi 配网 / 蓝牙热点 / 设备管理</div>

<div class="card"><h2>设备信息</h2>
<div class="kv"><span>设备 ID</span><b id="devid" class="dev">-</b></div>
<div class="kv"><span>固件版本</span><b id="fw">-</b></div>
<div class="kv"><span>状态</span><b id="status" class="pill">读取中</b></div>
<div class="kv"><span>通道数</span><b id="chcnt">-</b></div>
</div>

<div class="card"><h2>账号绑定（配网时设置）</h2>
<div class="small">绑定令牌在 KernoQ网络继电器控制台登录后“账号 → 绑定令牌”处查看/复制，<b>不要发给别人</b>；令牌只保存在设备本地，不经过 MQTT 传输。恢复出厂会清除。</div>
<label>绑定账号</label><input id="owner" value="kernoq" placeholder="kernoq" autocomplete="off">
<label>绑定令牌（必填，无默认值）</label><input id="bindtok" type="password" placeholder="粘贴控制台里的绑定令牌" autocomplete="off">
<button onclick="saveBind()">保存绑定</button>
<div class="msg" id="bmsg"></div>
<div class="kv"><span>当前绑定状态</span><b id="bstate">-</b></div>
</div>

<div class="card"><h2>首次启动：蓝牙热点 / 配网</h2>
<div class="small">打开手机蓝牙，搜索并连接 <b>KernoQ-RELAY</b>（BLE 配网，命令 <code>BIND:账号|令牌</code>），或直接在浏览器访问热点 <b id="ap">-</b>（密码 kernoq1234）打开本页面。</div>
<div class="row"><div><div class="kv"><span>BLE 广播名</span><b id="ble">-</b></div>
<div class="kv"><span>热点 SSID</span><b id="ap2">-</b></div></div></div>
</div>

<div class="card"><h2>Wi-Fi 联网</h2>
<label>Wi-Fi 名称 (2.4GHz)</label><input id="ssid" placeholder="例如 HomeWiFi" autocomplete="off">
<label>Wi-Fi 密码</label><input id="pass" type="password" placeholder="留空表示开放网络">
<div class="row"><div><label>MQTT 服务器</label><input id="mqtt" placeholder="10.0.1.70"></div><div><label>端口</label><input id="port" value="1883"></div></div>
<button onclick="saveWifi()">保存并连接</button>
<div class="msg" id="wmsg"></div>
<div class="small">联网成功后设备会自动在平台出现，登录账号后在“添加设备”中认领。</div>
</div>

<div class="card"><h2>时间与定时（时区 / NTP）</h2>
<div class="kv"><span>当前时间</span><b id="nowtime">-</b></div>
<div class="kv"><span>NTP 对时</span><b id="timesync">-</b></div>
<label>时区（POSIX TZ，默认 CST-8 即 Asia/Shanghai）</label><input id="tz" value="CST-8" autocomplete="off">
<label>NTP 服务器</label><input id="ntp" value="ntp.aliyun.com" autocomplete="off">
<button onclick="saveTime()">保存时间设置</button><div class="msg" id="tmsg"></div>
</div>

<div class="card"><h2>多路继电器本地控制</h2>
<div id="channels"><div class="small">读取中…</div></div>
<div class="msg" id="cmsg"></div>
</div>

<div class="card"><h2>重置</h2>
<div class="small">设备上电后长按按键 (GPIO14) 5 秒：清除 Wi-Fi、MQTT 凭证、配对信息、继电器记忆并重启（恢复出厂）。</div>
<button class="sec" onclick="resetDev()">远程恢复出厂设置</button>
<div class="msg" id="rmsg"></div>
</div>
<div class="small" style="text-align:center">KernoQ网络继电器控制台 · ESP32 · 低电平触发多路继电器</div>
</div>
<script>
async function api(path,opt){const r=await fetch(path,opt);if(!r.ok)throw new Error((await r.text()).slice(0,120));return r.json()}
let rendered=0;
function buildChannels(s){
  const n=s.channel_count||1; if(rendered===n)return; rendered=n;
  let h=''; for(let ch=1;ch<=n;ch++){h+=`<div class="ch" data-ch="${ch}"><div class="chhead"><span><span class="dot" id="dot${ch}"></span>通道 ${ch} <span class="pill" id="st${ch}">-</span></span><span class="small" id="gp${ch}"></span></div><div class="row"><button class="sec sm" onclick="ctl('toggle',${ch})">切换</button><button class="sm" onclick="ctl('on',${ch})">吸合</button><button class="sec sm" onclick="ctl('off',${ch})">释放</button><button class="sm" onclick="ctl('pulse',${ch})">点动</button></div><div class="row"><div><label>模式</label><select id="mode${ch}" onchange="setMode(${ch},this.value)"><option value="toggle">切换 (自锁)</option><option value="momentary">点动 (脉冲)</option></select></div><div><label>脉宽 (ms)</label><input id="pulse${ch}" type="number" min="100" max="600000" value="1000" onchange="setPulse(${ch},this.value)"></div></div></div>`;}
  document.getElementById('channels').innerHTML=h;
}
async function refresh(){try{const s=await api('/api/status');const $=id=>document.getElementById(id);
$('devid').textContent=s.device_id;$('fw').textContent=s.fw;$('status').textContent=s.online?'已联网':'未联网';$('status').className='pill '+(s.online?'on':'off');
$('chcnt').textContent=(s.channel_count||1)+' 路';$('bstate').textContent=s.bound?('已绑定: '+s.owner):('未绑定（默认账号 '+s.owner+'）');if($('nowtime'))$('nowtime').textContent=s.time||'--';if($('timesync'))$('timesync').textContent=s.time_synced?'已对时':'未对时（定时不执行）';if($('tz')&&document.activeElement!==$('tz'))$('tz').value=s.tz||'CST-8';if($('ntp')&&document.activeElement!==$('ntp'))$('ntp').value=s.ntp||'ntp.aliyun.com';
$('ble').textContent='KernoQ-RELAY';$('ap').textContent='KernoQ-RELAY';$('ap2').textContent='KernoQ-RELAY';
if(document.activeElement!==$('ssid'))$('ssid').value=s.wifi_ssid||'';if(document.activeElement!==$('owner'))$('owner').value=s.owner||'kernoq';if(document.activeElement!==$('mqtt'))$('mqtt').value=s.mqtt_host||'';$('port').value=s.mqtt_port||1883;
buildChannels(s);
(s.channels||[]).forEach(c=>{const p=''+c.ch;const on=!!c.relay;const d=$('dot'+p),t=$('st'+p);if(d){d.className='dot'+(on?' on':'');}if(t){t.textContent=on?'吸合':'释放';t.className='pill '+(on?'on':'off');}if($('mode'+p))$('mode'+p).value=c.mode;if($('pulse'+p)&&document.activeElement!==$('pulse'+p))$('pulse'+p).value=c.pulse_ms;});
}catch(e){}}
async function saveWifi(){const m=document.getElementById('wmsg');m.className='msg';m.textContent='连接中…';
try{await api('/api/wifi',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ssid:ssid.value,pass:pass.value,mqtt:mqtt.value,port:+port.value||1883})});m.textContent='已保存，设备正在连接 Wi-Fi…（热点将在联网后关闭）';setTimeout(refresh,1500)}catch(e){m.className='msg err';m.textContent='保存失败: '+e.message}}
async function ctl(a,ch){const m=document.getElementById('cmsg');try{await api('/api/relay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:a,ch:ch})});m.className='msg';m.textContent='通道'+ch+' 已发送: '+a;setTimeout(refresh,300)}catch(e){m.className='msg err';m.textContent='失败: '+e.message}}
async function setMode(ch,v){try{await api('/api/relay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'mode',ch:ch,mode:v})});refresh()}catch(e){}}
async function setPulse(ch,v){try{await api('/api/relay',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'pulse_ms',ch:ch,ms:+v})})}catch(e){}}
async function saveBind(){const m=document.getElementById('bmsg');m.className='msg';const o=document.getElementById('owner').value.trim()||'kernoq';const t=document.getElementById('bindtok').value.trim();
if(t.length<32){m.className='msg err';m.textContent='请输入账号绑定令牌（至少 32 个字符）';return;}
try{await api('/api/bind',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({owner:o,token:t})});m.textContent='绑定已保存（令牌不回显）';document.getElementById('bindtok').value='';refresh();}catch(e){m.className='msg err';m.textContent='失败: '+e.message}}
async function saveTime(){const m=document.getElementById('tmsg');try{await api('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tz:document.getElementById('tz').value.trim(),ntp:document.getElementById('ntp').value.trim()})});m.className='msg';m.textContent='已保存';refresh()}catch(e){m.className='msg err';m.textContent='失败: '+e.message}}
async function resetDev(){if(!confirm('确定恢复出厂设置？将清除 Wi-Fi/配对/绑定信息并重启。'))return;const m=document.getElementById('rmsg');try{await api('/api/reset',{method:'POST'});m.className='msg';m.textContent='设备正在重启…'}catch(e){m.className='msg err';m.textContent='失败: '+e.message}}
(function(){
  try {
    var h = location.hash || '';
    if (h.length > 1) {
      var p = new URLSearchParams(h.slice(1));
      var o = p.get('owner'), b = p.get('bind');
      if (o) { var eo = document.getElementById('owner'); if (eo) eo.value = o; }
      if (b) { var eb = document.getElementById('bindtok'); if (eb) eb.value = b; }
      if (o || b) { var em = document.getElementById('bmsg'); if (em) em.textContent = '已从二维码自动填入账号与绑定令牌，请点击“保存绑定”。'; }
      try { history.replaceState(null, '', location.pathname + location.search); } catch (e1) { location.hash = ''; }
    }
  } catch (e2) {}
})();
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

static void sendErr(WebServer &s, int code, const char *msg) {
  StaticJsonDocument<128> d;
  d["ok"] = false;
  d["error"] = msg;
  sendJson(s, d, code);
}

// Parse channel number from JSON value (accept int or numeric string); returns -1 on invalid.
static int jsonCh(JsonDocument &in, int def = 1) {
  if (in["ch"].isNull() || !in.containsKey("ch")) return def;
  if (in["ch"].is<int>()) return in["ch"].as<int>();
  if (in["ch"].is<const char *>()) {
    const char *cs = in["ch"] | "";
    char *endp = nullptr;
    long v = strtol(cs, &endp, 10);
    if (endp == cs || *endp != 0) return -1;
    return (int)v;
  }
  return -1;
}

static void handleStatus(WebServer &s) {
  JsonDocument d;
  d["device_id"] = deviceIdString();
  d["device_token"] = deviceTokenString();
  d["ap_suffix"] = apSuffix();
  d["ap_ssid"] = AP_SSID;
  d["fw"] = AURORA_FW_VERSION;
  d["online"] = WiFi.status() == WL_CONNECTED;
  d["ip"] = WiFi.localIP().toString();
  d["rssi"] = WiFi.RSSI();
  d["mac"] = WiFi.macAddress();
  d["channel_count"] = relayChannelCount();
  JsonArray arr = d["channels"].to<JsonArray>();
  for (int ch = 1; ch <= (int)relayChannelCount(); ch++) {
    JsonObject c = arr.add<JsonObject>();
    c["ch"] = ch;
    c["relay"] = relayState(ch);
    c["desired"] = relayDesired(ch);
    c["mode"] = relayMode(ch) == 1 ? "momentary" : "toggle";
    c["pulse_ms"] = relayPulseMs(ch);
    c["gpio"] = relayPin(ch);
  }
  d["relay"] = relayState(1);
  d["desired"] = relayDesired(1);
  d["mode"] = relayMode(1) == 1 ? "momentary" : "toggle";
  d["pulse_ms"] = relayPulseMs(1);
  d["wifi_ssid"] = g_cfg.wifiSsid;
  d["mqtt_host"] = g_cfg.mqttHost;
  d["mqtt_port"] = g_cfg.mqttPort;
  d["paired"] = g_cfg.paired;
  d["bound"] = g_cfg.bound;
  d["owner"] = g_cfg.owner;
  d["time_synced"] = scheduleTimeSynced();
  { char tb[24]; scheduleFormatNow(tb, sizeof(tb)); d["time"] = tb; }
  d["tz"] = scheduleTz();
  d["ntp"] = scheduleNtp();
  d["mqtt_connected"] = mqttConnected();
  d["ap_mode"] = g_apMode;
  d["factory_reset_sec"] = BUTTON_LONG_PRESS_MS / 1000;
  d["active_low"] = RELAY_ACTIVE_LOW;
  sendJson(s, d);
}

static void handleWifi(WebServer &s) {
  String body = s.arg("plain");
  StaticJsonDocument<512> in;
  if (deserializeJson(in, body)) { sendErr(s, 400, "bad json"); return; }
  const char *ssid = in["ssid"] | "";
  const char *pass = in["pass"] | "";
  const char *mqtt = in["mqtt"] | "";
  uint16_t port = in["port"] | 1883;
  if (!ssid[0]) { sendErr(s, 400, "ssid required"); return; }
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
  JsonDocument in;
  if (deserializeJson(in, s.arg("plain"))) { sendErr(s, 400, "bad json"); return; }
  const char *action = in["action"] | "";
  int ch = jsonCh(in, 1);
  if (!relayValidChannel(ch)) { sendErr(s, 400, "invalid ch"); return; }
  if (!strcmp(action, "on")) { if (relayMode(ch) == 1) relayPulse(ch); else relaySet(ch, true); }
  else if (!strcmp(action, "off")) relaySet(ch, false);
  else if (!strcmp(action, "toggle")) { if (relayMode(ch) == 1) relayPulse(ch); else relayToggle(ch); }
  else if (!strcmp(action, "pulse")) relayPulse(ch);
  else if (!strcmp(action, "mode")) relaySetMode(ch, !strcmp(in["mode"] | "toggle", "momentary") ? 1 : 0);
  else if (!strcmp(action, "pulse_ms")) relaySetPulseMs(ch, in["ms"] | (uint32_t)MOMENTARY_PULSE_MS);
  else { sendErr(s, 400, "unknown action"); return; }
  StaticJsonDocument<256> out;
  out["ok"] = true;
  out["ch"] = ch;
  out["relay"] = relayState(ch);
  out["desired"] = relayDesired(ch);
  out["mode"] = relayMode(ch) == 1 ? "momentary" : "toggle";
  out["pulse_ms"] = relayPulseMs(ch);
  sendJson(s, out);
  notifyState("local");
}

static void handleBind(WebServer &s) {
  JsonDocument in;
  if (deserializeJson(in, s.arg("plain"))) { sendErr(s, 400, "bad json"); return; }
  const char *owner = in["owner"] | "";
  const char *tok = in["token"] | "";
  if (!owner[0]) owner = BIND_OWNER_DEFAULT;
  if (strlen(tok) < 32) { sendErr(s, 400, "binding token required (min 32 chars)"); return; }
  configSetBinding(owner, tok);
  configSave();
  Serial.printf("[web] binding stored owner=%s\n", owner);   // never log token
  StaticJsonDocument<128> out;
  out["ok"] = true;
  out["owner"] = g_cfg.owner;
  out["bound"] = g_cfg.bound;
  sendJson(s, out);
  notifyState("config");
  statusReconnectClaim();
}

static void handleConfig(WebServer &s) {
  JsonDocument in;
  if (deserializeJson(in, s.arg("plain"))) { sendErr(s, 400, "bad json"); return; }
  if (in["tz"].is<const char *>() && strlen(in["tz"] | "") > 0) scheduleSetTz(in["tz"] | "");
  if (in["ntp"].is<const char *>() && strlen(in["ntp"] | "") > 0) scheduleSetNtp(in["ntp"] | "");
  StaticJsonDocument<128> out;
  out["ok"] = true; out["tz"] = scheduleTz(); out["ntp"] = scheduleNtp();
  sendJson(s, out);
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
  g_srv->on("/api/bind", HTTP_POST, [&]() { handleBind(*g_srv); });
  g_srv->on("/api/config", HTTP_POST, [&]() { handleConfig(*g_srv); });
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

// Pairing-assist portal: device already has Wi-Fi but is not paired (e.g. its
// console record was deleted). Keeps STA + starts SoftAP + HTTP portal so the
// user can enter/update the account binding token, then reboot or bind live.
bool localWebAssistStart() {
  if (g_running) return true;
  WiFi.mode(WIFI_AP_STA);
  String ssid = String(AP_SSID);
  WiFi.softAP(ssid.c_str(), AP_PASSWORD, 1, false, 4);
  Serial.printf("[prov] pairing-assist AP '%s' ip=%s\n", ssid.c_str(), WiFi.softAPIP().toString().c_str());
  localWebBegin();
  g_apMode = false;        // no forced reboot after joining Wi-Fi
  g_lastApCheck = 0;
  return true;
}

void localWebAssistStop() {
  if (!g_running) return;
  localWebStop();
  WiFi.softAPdisconnect(true);
  WiFi.mode(WIFI_STA);
}

void localWebStop() {
  if (!g_running) return;
  if (g_srv) g_srv->stop();
  if (g_dns) g_dns->stop();
  g_running = false;
  g_apMode = false;
  g_lastApCheck = 0;
}
