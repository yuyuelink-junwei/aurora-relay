# AuroraRelay

[![GitHub Release](https://img.shields.io/github/v/release/YOUR_GITHUB_USER/aurora-relay?label=release)](https://github.com/YOUR_GITHUB_USER/aurora-relay/releases)

> **中文** | [English](#english)

## 中文简介

**AuroraRelay** 是一套完整的 ESP32 低电平触发继电器物联网方案，包含固件、商业云平台、Web 控制台与 Home Assistant 自动集成。

### 功能特性

- **ESP32 固件**（Arduino 框架 / PlatformIO 或 Arduino IDE）
  - 低电平触发继电器（GPIO26），掉电记忆（NVS 持久化期望状态）
  - 点动 / 切换双模式，脉宽 100–600000 ms 可调
  - 首次启动自动开启 SoftAP 热点 + BLE 广播（`AuroraRelay-XXXX`，热点密码 `aurora1234`，门户 `192.168.4.1`）
  - BLE UART 配网命令：`PING` / `INFO` / `WIFI:ssid|pass|mqtt|port` / `RELAY:ON/OFF/TOGGLE` / `FACTORY_RESET`
  - 本地管理网页（设备 ID、认领令牌、联网状态、继电器控制、模式/脉宽、远程恢复出厂）
  - 长按按键 GPIO27 5 秒恢复出厂（清除 Wi‑Fi / MQTT 凭证 / 配对信息 / 继电器记忆）
  - MQTT 配对、专属凭证、离线遗嘱（LWT）
  - 兼容 ESP32 Arduino core 2.x / 3.x / 4.x
- **云端后端**（FastAPI + SQLite + Mosquitto 桥接）
  - 用户注册 / 登录（PBKDF2 密码哈希 + JWT）
  - 设备认领 / 改名 / 删除；每台设备独立 MQTT 账号与 ACL（设备之间、用户之间互相隔离）
  - 配对流程：匿名配对主题 → 校验认领令牌 → 下发专属凭证 → 设备上线
  - WebSocket 实时推送
  - Home Assistant MQTT 自动发现（开关 / 模式 / 脉宽）
  - 删除设备时同步吊销 MQTT 账号、清理 ACL 与 HA 注册表
- **Web 控制台**（单文件无构建）
  - 登录注册、设备卡片（在线/离线/吸合状态灯）、切换 / 强开 / 强关 / 点动、模式切换、脉宽设置、改名、删除、添加设备（自动发现待认领 + 手动输入 ID/令牌）
- **一键部署**
  - `deploy/install.sh`：Ubuntu 22.04/24.04 + systemd + Mosquitto 交互式安装（随机生成密钥、安装服务、可选 HA 集成、可选卸载）
  - 可选 Dockerfile / docker-compose.yml

### 快速开始

```bash
git clone https://github.com/YOUR_GITHUB_USER/aurora-relay.git
cd aurora-relay
sudo bash deploy/install.sh
```

安装完成：`http://<服务器IP>:8000/app`（控制台）、`http://<服务器IP>:8000/docs`（API 文档）、MQTT `<服务器IP>:1883`。

### 固件烧录

- **PlatformIO**：`pio run -d firmware -e esp32dev -t upload --upload-port COM3`
- **Arduino IDE**：使用 `dist/aurora-relay-arduino-ide.zip` 中的 `AuroraRelay.ino`（库：`PubSubClient`、`ArduinoJson 7.x`；开发板 ESP32 Dev Module + Huge APP 分区）
- 预编译固件：`dist/prebuilt/`（`firmware.bin` + `bootloader.bin` + `partitions.bin` + esptool 烧录脚本）
- 默认 MQTT 服务器在 `firmware/platformio.ini` 的 `AURORA_DEFAULT_MQTT_HOST` 中修改

### 仓库不含任何真实凭据

`AURORA_JWT_SECRET`、`AURORA_MQTT_ADMIN_PASS`、`AURORA_HA_TOKEN` 以及所有用户/设备密码均为安装时随机生成或由使用者自行设置；文档中的 `***`、`<YOUR_GITHUB_USER>`、`YOUR_SERVER_IP` 均为占位符。

---

<a name="english"></a>

### 定时与倒计时（v1.3.1）
- 每路最多 8 条定时：`HH:MM`、动作开/关、重复星期（不选=仅一次）；支持编辑/启用/停用/删除
- 倒计时：N 分钟后开或关（重启后取消）；定时任务存 NVS 断电不丢；NTP 对时（默认 `ntp.aliyun.com`、时区 `CST-8` 即可在网页修改），未对时前不执行定时并上报 `time_synced=false`
- 协议：`{"action":"schedule_set|schedule_delete|countdown","ch":1,...}`，状态 JSON 含 `schedules/countdowns/time/time_synced/tz/ntp`，并有独立 retain 主题 `aurora/d/{id}/schedules`
- 继电器默认高电平触发（`RELAY_ACTIVE_LOW=false`），上电先关闭按记忆恢复；热点固定 `KernoQ-RELAY` / `kernoq1234`

### 账号注册
- Web 登录页提供「注册」入口；后端开关 `AURORA_ALLOW_REGISTRATION`（默认 false），部署环境可设为 `true` 开启自助注册；新账号拥有独立绑定令牌，只能认领用其令牌签名的设备

## English

**AuroraRelay** is an end-to-end IoT relay solution for ESP32: firmware, a commercial cloud backend, a web console and automatic Home Assistant integration.

### Features

- **ESP32 firmware** (Arduino framework: PlatformIO or Arduino IDE)
  - Active-low relay driver (GPIO26) with power-loss memory (desired state persisted in NVS)
  - Toggle / momentary modes, pulse width 100–600000 ms
  - First-boot provisioning: SoftAP hotspot + BLE advertising (`AuroraRelay-XXXX`, hotspot password `aurora1234`, captive portal at `192.168.4.1`)
  - BLE UART commands: `PING`, `INFO`, `WIFI:ssid|pass|mqtt|port`, `RELAY:ON/OFF/TOGGLE`, `FACTORY_RESET`
  - Embedded local web UI (device ID, claim token, network state, relay control, mode/pulse, remote factory reset)
  - Hold the button (GPIO27) for 5 seconds to factory reset (clears Wi-Fi, MQTT credentials, pairing and relay memory)
  - MQTT pairing, per-device credentials, Last Will and Testament (LWT)
  - Compatible with ESP32 Arduino core 2.x / 3.x / 4.x
- **Cloud backend** (FastAPI + SQLite + Mosquitto bridge)
  - User registration / login (PBKDF2 password hashing + JWT)
  - Device claim / rename / delete; per-device MQTT accounts and ACLs (devices and users are isolated)
  - Pairing flow: anonymous claim topic → claim-token verification → per-device credentials delivered to the device
  - Real-time WebSocket updates
  - Home Assistant MQTT auto-discovery (switch / mode select / pulse number)
  - Deleting a device revokes its MQTT account, ACL and Home Assistant registry entries
- **Web console** (single HTML file, no build step)
  - Login/register, device cards with online/offline and relay indicators, toggle / on / off / pulse, mode switch, pulse width, rename, delete, add device (auto-discovery + manual ID/token)
- **One-step deployment**
  - `deploy/install.sh`: Ubuntu 22.04/24.04 + systemd + Mosquitto installer (generates random secrets, installs services, optional Home Assistant integration, optional uninstall)
  - Optional Dockerfile / docker-compose.yml

### Quick start

```bash
git clone https://github.com/YOUR_GITHUB_USER/aurora-relay.git
cd aurora-relay
sudo bash deploy/install.sh
```

After installation: `http://<SERVER_IP>:8000/app` (console), `http://<SERVER_IP>:8000/docs` (API docs), MQTT `<SERVER_IP>:1883`.

### Flashing the firmware

- **PlatformIO**: `pio run -d firmware -e esp32dev -t upload --upload-port COM3`
- **Arduino IDE**: open `AuroraRelay.ino` from `dist/aurora-relay-arduino-ide.zip` (libraries: `PubSubClient`, `ArduinoJson 7.x`; board ESP32 Dev Module + Huge APP partition scheme)
- Prebuilt binaries: `dist/prebuilt/` (`firmware.bin`, `bootloader.bin`, `partitions.bin` + esptool script)
- Change the default MQTT host in `firmware/platformio.ini` (`AURORA_DEFAULT_MQTT_HOST`)

### No real credentials in this repository

`AURORA_JWT_SECRET`, `AURORA_MQTT_ADMIN_PASS`, `AURORA_HA_TOKEN` and all user/device passwords are generated at install time or set by the operator. `***`, `<YOUR_GITHUB_USER>` and `YOUR_SERVER_IP` in the docs are placeholders.

## License

MIT
