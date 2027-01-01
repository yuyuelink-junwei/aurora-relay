# AuroraRelay 固件（PlatformIO 工程）

通用 ESP32 DevKit（ESP32-WROOM-32，4MB Flash）+ Arduino 框架。

## 构建与烧录

```bash
pip install platformio
pio run -e esp32dev                                  # 编译
pio run -e esp32dev -t upload --upload-port COM3     # 烧录
pio device monitor -b 115200                         # 串口监视（115200）
```

Arduino IDE 用户请使用同仓库 `dist/aurora-relay-arduino-ide.zip` 中的单文件草图。

## 引脚（`include/config.h`）

| 引脚 | 用途 | 说明 |
|---|---|---|
| GPIO26 | 继电器 IN | **低电平触发**：输出 LOW 吸合，HIGH 释放（`RELAY_ACTIVE_LOW=true`） |
| GPIO27 | 按键 → GND | 内部上拉。短按切换/点动；**长按 5 秒恢复出厂** |
| GPIO2 | 状态 LED（可选） | 设 `PIN_STATUS_LED=255` 关闭 |

`platformio.ini` 中可改：

- `-D AURORA_DEFAULT_MQTT_HOST=\"YOUR_SERVER_IP\"`（默认 `10.0.1.70`，按部署地址修改）
- `-D AURORA_DEFAULT_MQTT_PORT=1883`
- `board_build.partitions = partitions.csv`：4MB 分区（2MB factory app + 1MB SPIFFS），固件约 1.76MB

## 功能

- **首次启动配网**：NVS 无 Wi‑Fi 时启动 SoftAP 热点 `AuroraRelay-XXXX`（密码 `aurora1234`，门户 `192.168.4.1`）与同名 BLE 广播（Nordic UART 服务）
- **BLE 命令**：`PING`、`INFO`、`WIFI:ssid|pass|mqtt_host|port`、`RELAY:ON/OFF/TOGGLE`、`FACTORY_RESET`
- **本地网页**：设备 ID、认领令牌、联网/配对状态、继电器切换/吸合/释放、模式（toggle/momentary）、脉冲宽度、恢复出厂
- **掉电记忆**：期望状态存 NVS 命名空间 `relay`，上电恢复；点动模式每次脉冲 100–600000ms（默认 1000ms）
- **长按按键 5 秒**：清除 Wi‑Fi、MQTT 凭证、配对信息、继电器记忆并重启
- **MQTT 配对**：未配对设备连上 broker 后向 `aurora/pair/{id}`（后端亦兼容 `aurora/pair-request`）发布认领（含认领令牌 token）；收到 `aurora/pair-ack/{id}` 的专属凭证后保存并重连，此后只订阅自己的命令主题 `aurora/d/{id}/cmd` 并发布 `aurora/d/{id}/state`
- **离线遗嘱 LWT**：掉线时发布 `aurora/d/{id}/availability` = `offline`

## 认领令牌

`token = SHA256("AuroraRelay-Device-Claim-v1" + eFuse MAC)` 的前 12 字节十六进制（24 位），由 `include/AuroraSha256.h` 纯 C++ 实现，不依赖 mbedtls 头文件（兼容 ESP32 Arduino core 2.x/3.x/4.x）。

## 版本兼容

- Arduino ESP32 core 3.x 与 4.0.0 均可编译（BLE 库在 4.x 换了新 API，`main.cpp` 中用 `ESP_ARDUINO_VERSION_MAJOR` 做条件分支）
- PlatformIO 使用 `espressif32@6.9.0`（Arduino core 2.0.17），库：`PubSubClient@^2.8`、`ArduinoJson@^7.3.0`


## 定时与倒计时（v1.3.0）

- 每路最多 8 条定时（`SCHED_MAX_PER_CHANNEL`），NVS 命名空间 `sched` 持久化（`c1..c4` JSON 字符串）
- NTP：`ntp.aliyun.com`，时区默认 `CST-8`（Asia/Shanghai），可通过 `config` 命令或本地配网页 `/api/config` 修改（存 NVS 的 `tz`/`ntp`）
- 未对时成功前 `scheduleTimeSynced()` 返回 false，状态上报 `time_synced=false`，不执行任何定时；每分钟对时成功后匹配 `HH:MM` + 星期位（bit0=周日…bit6=周六，0=仅一次）触发，并用 minuteKey 保证同一分钟只触发一次；一次性的执行后自动停用
- 断电期间错过的分钟不补执行；倒计时在 RAM 中（`millis()`），重启后取消；手动开关不取消定时
- MQTT 命令：`{"action":"schedule_set","ch":1,"sched_id":"1","enabled":true,"time":"08:30","state":true,"days":[1,2]}`（无 `sched_id` 自动分配，只带 `enabled` 时局部启停）；`{"action":"schedule_delete","ch":1,"sched_id":"1"}`；`{"action":"countdown","ch":1,"minutes":5,"state":true}`；`{"action":"config","tz":"CST-8","ntp":"ntp.aliyun.com"}`
- 状态 JSON 增加 `time_synced/time/tz/ntp/schedules[]/countdowns[]`，并另发 retain 主题 `aurora/d/{id}/schedules`（设备为权威来源）；PubSubClient 缓冲调至 4096
- 本地配网页「时间与定时」可查看当前时间/对时状态，并修改时区与 NTP
