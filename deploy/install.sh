#!/usr/bin/env bash
# AuroraRelay 一键安装脚本（Ubuntu 22.04/24.04，systemd 宿主）
# 作者/仓库：<YOUR_GITHUB_USER>/aurora-relay
#
# 用法：
#   sudo bash deploy/install.sh
#   sudo bash deploy/install.sh --mqtt-host 192.168.1.20 --host 192.168.1.20
#   sudo bash deploy/install.sh --uninstall
#
# 会做什么：
#   1) 安装依赖（python3-venv/pip、mosquitto、mosquitto-clients）
#   2) 复制 backend / web 到 /opt/aurora，创建 venv 并安装 requirements.txt
#   3) 生成 /opt/aurora/backend.env（随机 JWT 密钥、随机 MQTT 管理密码）
#   4) 安装 Mosquitto 配置、生成 /etc/aurora 密码文件与 ACL（由后端自动维护）
#   5) 安装 systemd 服务 aurora-backend 并启动（开机自启）
#   6) 可选：配置 Home Assistant（若检测到本机 HA + docker）与自动刷新 token
#
# 说明：以下 <...> 为占位示例，不代表真实凭据；安装时脚本会即时生成随机值。
#   AURORA_MQTT_ADMIN_USER=backend
#   AURORA_MQTT_ADMIN_PASS=*****************        # 随机生成，勿提交到仓库
#   AURORA_JWT_SECRET=********************************  # 随机生成
#   AURORA_HA_TOKEN=*                                # 可选：HA 长期令牌

set -euo pipefail

# ---------------------------------------------------------------------------
# 默认参数（可通过命令行覆盖）
# ---------------------------------------------------------------------------
INSTALL_DIR="/opt/aurora"
WEB_PORT="8000"
MQTT_PORT="1883"
MQTT_HOST=""            # 设备侧连的 MQTT 地址，默认取宿主 IPv4（非 127.0.0.1）
HTTP_HOST="0.0.0.0"
HA_URL="http://127.0.0.1:8123"
MQTT_ADMIN_USER="backend"
DO_HA="auto"
UNINSTALL=0
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() {
  sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
  echo
  echo "选项："
  echo "  --dir DIR          安装目录（默认 /opt/aurora）"
  echo "  --port PORT        Web/API 端口（默认 8000）"
  echo "  --mqtt-port PORT   MQTT 端口（默认 1883）"
  echo "  --mqtt-host HOST   设备连接的 MQTT 地址（默认自动取本机内网 IPv4）"
  echo "  --host HOST        对外访问地址（用于生成 public_url，默认取本机内网 IPv4）"
  echo "  --ha-url URL       Home Assistant 地址（默认 http://127.0.0.1:8123）"
  echo "  --ha-token TOKEN   可选：HA 长期访问令牌；不传则自动尝试读取本机 HA 配置"
  echo "  --no-ha            不自动配置 HA（仅安装平台）"
  echo "  --uninstall        卸载本平台（保留 /opt/aurora/data 数据目录）"
  echo "  -h, --help         显示本帮助"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir) INSTALL_DIR="$2"; shift 2;;
    --port) WEB_PORT="$2"; shift 2;;
    --mqtt-port) MQTT_PORT="$2"; shift 2;;
    --mqtt-host) MQTT_HOST="$2"; shift 2;;
    --host) HTTP_HOST_ARG="$2"; shift 2;;
    --ha-url) HA_URL="$2"; shift 2;;
    --ha-token) HA_TOKEN="$2"; shift 2;;
    --no-ha) DO_HA="no"; shift;;
    --uninstall) UNINSTALL=1; shift;;
    -h|--help) usage; exit 0;;
    *) echo "未知参数：$1" >&2; usage >&2; exit 2;;
  esac
done

# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
C_RESET='\033[0m'; C_OK='\033[32m'; C_INFO='\033[36m'; C_WARN='\033[33m'; C_ERR='\033[31m'
log()  { echo -e "${C_INFO}[INFO]${C_RESET} $*"; }
ok()   { echo -e "${C_OK}[OK]${C_RESET}   $*"; }
warn() { echo -e "${C_WARN}[WARN]${C_RESET} $*"; }
die()  { echo -e "${C_ERR}[ERR]${C_RESET}  $*" >&2; exit 1; }

require_root() { [[ "$(id -u)" -eq 0 ]] || die "请用 root 运行（sudo bash deploy/install.sh）"; }

detect_ipv4() {
  # 优先取默认路由网卡上的 IPv4
  local ip=""
  ip=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}') || true
  if [[ -z "$ip" ]]; then
    ip=$(hostname -I 2>/dev/null | awk '{print $1}')
  fi
  echo "$ip"
}

rand_hex() { python3 -c "import secrets;print(secrets.token_hex($1))"; }

wait_http() { # url timeout_s
  local url="$1" n="${2:-30}"
  for _ in $(seq 1 "$n"); do
    if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  return 1
}

# ---------------------------------------------------------------------------
# 卸载
# ---------------------------------------------------------------------------
if [[ "$UNINSTALL" -eq 1 ]]; then
  require_root
  log "停止并移除 systemd 服务 ..."
  systemctl disable --now aurora-backend 2>/dev/null || true
  systemctl disable --now aurora-ha-token.timer 2>/dev/null || true
  rm -f /etc/systemd/system/aurora-backend.service /etc/systemd/system/aurora-ha-token.service /etc/systemd/system/aurora-ha-token.timer
  systemctl daemon-reload 2>/dev/null || true
  log "移除 Mosquitto 配置（保留 broker 本身）..."
  rm -f /etc/mosquitto/conf.d/aurora.conf
  systemctl try-reload-or-restart mosquitto 2>/dev/null || true
  log "清理程序文件（保留 ${INSTALL_DIR}/data 与 /etc/aurora 如需手动备份）..."
  rm -rf "${INSTALL_DIR}/backend" "${INSTALL_DIR}/web" "${INSTALL_DIR}/.venv" "${INSTALL_DIR}/ha_token_refresh.py" "${INSTALL_DIR}/backend.env"
  ok "已卸载。数据目录 ${INSTALL_DIR}/data 已保留，如需彻底删除请手动 rm -rf ${INSTALL_DIR}"
  exit 0
fi

require_root

# 自动探测地址
AUTO_IP="$(detect_ipv4 || true)"
[[ -n "$AUTO_IP" ]] || AUTO_IP="127.0.0.1"
MQTT_HOST="${MQTT_HOST:-$AUTO_IP}"
LOCAL_HOST="${HTTP_HOST_ARG:-$AUTO_IP}"
if [[ "$HTTP_HOST" == "0.0.0.0" ]]; then HTTP_LISTEN="0.0.0.0"; else HTTP_LISTEN="$HTTP_HOST"; fi

log "仓库目录：${REPO_DIR}"
log "目标地址：HTTP=${LOCAL_HOST}:${WEB_PORT}  MQTT=${MQTT_HOST}:${MQTT_PORT}  HA=${HA_URL}"

# ---------------------------------------------------------------------------
# 1) 系统依赖
# ---------------------------------------------------------------------------
if command -v apt-get >/dev/null 2>&1; then
  log "安装系统依赖（python3-venv/pip、mosquitto、mosquitto-clients、curl）..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq python3 python3-venv python3-pip mosquitto mosquitto-clients curl >/dev/null
  ok "系统依赖就绪"
else
  warn "未检测到 apt-get，跳过系统依赖安装（请确保已有 python3-venv、mosquitto、curl）"
fi

command -v mosquitto >/dev/null 2>&1 || die "mosquitto 未安装"
command -v python3 >/dev/null 2>&1 || die "python3 未安装"
systemctl enable --now mosquitto >/dev/null 2>&1 || systemctl start mosquitto >/dev/null 2>&1 || true

# ---------------------------------------------------------------------------
# 2) 复制程序 & 创建 venv
# ---------------------------------------------------------------------------
log "复制程序文件到 ${INSTALL_DIR} ..."
mkdir -p "${INSTALL_DIR}/data" "${INSTALL_DIR}/backup"
rm -rf "${INSTALL_DIR}/backend" "${INSTALL_DIR}/web"
cp -r "${REPO_DIR}/backend" "${INSTALL_DIR}/backend"
cp -r "${REPO_DIR}/web" "${INSTALL_DIR}/web"
rm -rf "${INSTALL_DIR}/backend/data" "${INSTALL_DIR}/backend/__pycache__" 2>/dev/null || true
# 卸载归档里可能带上的运行数据
rm -rf "${INSTALL_DIR}/backend/data" 2>/dev/null || true
mkdir -p "${INSTALL_DIR}/data"

if [[ ! -x "${INSTALL_DIR}/.venv/bin/python" ]]; then
  log "创建 Python 虚拟环境 ..."
  python3 -m venv "${INSTALL_DIR}/.venv"
fi
log "安装 Python 依赖 ..."
"${INSTALL_DIR}/.venv/bin/pip" install --quiet --upgrade pip >/dev/null 2>&1 || true
if ! "${INSTALL_DIR}/.venv/bin/pip" install --quiet -r "${INSTALL_DIR}/backend/requirements.txt" >/dev/null 2>&1; then
  # 回退到国内镜像（可选）
  log "默认源安装失败，尝试使用镜像 ..."
  "${INSTALL_DIR}/.venv/bin/pip" install --quiet -r "${INSTALL_DIR}/backend/requirements.txt" \
      -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
fi
ok "Python 依赖就绪"

# ---------------------------------------------------------------------------
# 3) 环境文件（随机密钥，*凭据不写入仓库*）
# ---------------------------------------------------------------------------
ENV_FILE="${INSTALL_DIR}/backend.env"
MQTT_ADMIN_PASS=""
JWT_SECRET=""
if [[ -f "$ENV_FILE" ]]; then
  # 升级重装时保留已有密钥，避免破坏现有会话/HA 记录
  MQTT_ADMIN_PASS="$(grep -E '^AURORA_MQTT_ADMIN_PASS=' "$ENV_FILE" | cut -d= -f2- || true)"
  JWT_SECRET="$(grep -E '^AURORA_JWT_SECRET=' "$ENV_FILE" | cut -d= -f2- || true)"
fi
[[ -n "$MQTT_ADMIN_PASS" ]] || MQTT_ADMIN_PASS="$(rand_hex 12)"
[[ -n "$JWT_SECRET" ]] || JWT_SECRET="$(rand_hex 32)"

umask 077
cat > "$ENV_FILE" <<EOF
# 由 deploy/install.sh 生成；含密钥，请勿提交到 Git
AURORA_DATA_DIR=${INSTALL_DIR}/data
AURORA_JWT_SECRET=${JWT_SECRET}
AURORA_PUBLIC_URL=http://${LOCAL_HOST}:${WEB_PORT}
AURORA_MQTT_HOST=${MQTT_HOST}
AURORA_MQTT_PORT=${MQTT_PORT}
AURORA_MQTT_ADMIN_USER=${MQTT_ADMIN_USER}
AURORA_MQTT_ADMIN_PASS=${MQTT_ADMIN_PASS}
AURORA_BROKER_PASSWD_FILE=/etc/aurora/passwd
AURORA_BROKER_ACL_FILE=/etc/aurora/acl
AURORA_HA_URL=${HA_URL}
AURORA_HA_DISCOVERY_PREFIX=homeassistant
AURORA_HA_TOKEN=${HA_TOKEN:-}
EOF
umask 022
chmod 600 "$ENV_FILE"
ok "环境文件已生成：${ENV_FILE}（密钥随机生成，已 chmod 600）"

# ---------------------------------------------------------------------------
# 4) Mosquitto：配置 + 管理账号 + 初始密码/ACL
# ---------------------------------------------------------------------------
log "配置 Mosquitto ..."
MOSQ_UID=$(id -u mosquitto 2>/dev/null || echo 105)
MOSQ_GID=$(id -g mosquitto 2>/dev/null || echo 106)
mkdir -p /etc/aurora /etc/mosquitto/conf.d
chown -R mosquitto:mosquitto /etc/aurora
chmod 750 /etc/aurora

cat > /etc/mosquitto/conf.d/aurora.conf <<EOF
# AuroraRelay MQTT listener (managed by deploy/install.sh)
listener ${MQTT_PORT} 0.0.0.0
allow_anonymous true
password_file /etc/aurora/passwd
acl_file /etc/aurora/acl
EOF

# 初始 ACL：匿名仅配对，backend 管理员
cat > /etc/aurora/acl <<'EOF'
# Managed by AuroraRelay backend - do not edit by hand
# Anonymous clients: bootstrap pairing only.
topic readwrite aurora/pair-request
topic readwrite aurora/pair/#
topic readwrite aurora/pair-ack/#

user backend
topic readwrite aurora/#
topic readwrite homeassistant/#
EOF

# 初始密码文件：仅 backend（用 mosquitto_passwd 生成，密码不落盘）
: > /etc/aurora/passwd
# mosquitto_passwd 要求文件属主为 root（之后 broker 需要 mosquitto 可读）
chown root:root /etc/aurora/passwd
chmod 600 /etc/aurora/passwd
mosquitto_passwd -b /etc/aurora/passwd "${MQTT_ADMIN_USER}" "${MQTT_ADMIN_PASS}" >/dev/null 2>&1
chown -R mosquitto:mosquitto /etc/aurora
chmod 640 /etc/aurora/passwd /etc/aurora/acl
systemctl restart mosquitto 2>/dev/null || systemctl start mosquitto || true
sleep 1
systemctl is-active --quiet mosquitto || die "mosquitto 启动失败（检查 /etc/mosquitto 与日志）"
ok "Mosquitto 已启动并加载 /etc/aurora/{passwd,acl}"

# ---------------------------------------------------------------------------
# 5) systemd 服务
# ---------------------------------------------------------------------------
log "安装 systemd 服务 aurora-backend ..."
cat > /etc/systemd/system/aurora-backend.service <<EOF
[Unit]
Description=AuroraRelay Cloud backend (FastAPI + MQTT bridge)
After=network-online.target mosquitto.service docker.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${INSTALL_DIR}/backend
EnvironmentFile=${ENV_FILE}
ExecStart=${INSTALL_DIR}/.venv/bin/uvicorn app.main:app --host ${HTTP_LISTEN} --port ${WEB_PORT} --workers 1 --proxy-headers
Restart=always
RestartSec=3
KillSignal=SIGTERM
TimeoutStopSec=10

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable aurora-backend >/dev/null 2>&1 || true
systemctl restart aurora-backend
log "等待后端就绪 ..."
if wait_http "http://127.0.0.1:${WEB_PORT}/api/health" 40; then
  ok "后端已启动：$(curl -fsS http://127.0.0.1:${WEB_PORT}/api/health)"
else
  journalctl -u aurora-backend -n 30 --no-pager || true
  die "后端健康检查失败"
fi

# ---------------------------------------------------------------------------
# 6) 可选：Home Assistant 集成
# ---------------------------------------------------------------------------
if [[ "$DO_HA" != "no" ]]; then
  log "检测 Home Assistant ..."
  HA_OK=0
  if wait_http "${HA_URL}/api/" 5; then HA_OK=1; fi
  if [[ "$HA_OK" -eq 1 ]]; then
    # 若没有显式给 token，尝试从本机 HA 存储取一个 access token
    if [[ -z "${HA_TOKEN:-}" ]]; then
      HA_TOKEN="$(python3 - <<'PY' 2>/dev/null || true
import json, urllib.parse, urllib.request, glob
paths = glob.glob('/mnt/data1/docker/homeassistant/config/.storage/auth') + \
        glob.glob('/usr/share/hassio/homeassistant/.storage/auth') + \
        glob.glob('/config/.storage/auth') + glob.glob('/root/.homeassistant/.storage/auth')
for p in paths:
    try:
        d = json.load(open(p))
        rts = [x for x in d['data']['refresh_tokens'] if x.get('token_type') == 'normal' and x.get('expire_at') is None]
        if not rts: continue
        rt = rts[-1]['token']
        data = urllib.parse.urlencode({'grant_type': 'refresh_token', 'refresh_token': rt, 'client_id': 'http://127.0.0.1:8123/'}).encode()
        r = urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8123/auth/token', data=data, headers={'Content-Type': 'application/x-www-form-urlencoded'}), timeout=8)
        tok = json.loads(r.read())['access_token']
        print(tok)
        break
    except Exception:
        continue
PY
)"
    fi
    if [[ -n "${HA_TOKEN:-}" ]]; then
      sed -i "s|^AURORA_HA_TOKEN=.*|AURORA_HA_TOKEN=${HA_TOKEN}|" "$ENV_FILE"
      systemctl restart aurora-backend
      wait_http "http://127.0.0.1:${WEB_PORT}/api/health" 20 || true
      ok "已配置 HA 访问令牌（用于设备删除时清理 HA 注册表）"

      # 安装 token 自动刷新（若本机存在 HA 存储）
      HA_STORAGE=""
      for p in /mnt/data1/docker/homeassistant/config/.storage/auth /usr/share/hassio/homeassistant/.storage/auth /config/.storage/auth; do
        [[ -f "$p" ]] && HA_STORAGE="$p" && break
      done
      if [[ -n "$HA_STORAGE" ]]; then
        cat > "${INSTALL_DIR}/ha_token_refresh.py" <<PYEOF
#!/usr/bin/env python3
"""刷新 backend.env 中的 AURORA_HA_TOKEN（每 20 分钟由 systemd timer 调用）。"""
import json, os, time, urllib.parse, urllib.request
STORAGE = "${HA_STORAGE}"
ENV = "${ENV_FILE}"
URL = "http://127.0.0.1:8123/auth/token"
CLIENT_ID = "http://10.0.1.70:8123/"

def main():
    d = json.load(open(STORAGE, encoding="utf-8"))
    rts = [x for x in d["data"]["refresh_tokens"] if x.get("token_type") == "normal" and x.get("expire_at") is None]
    if not rts:
        return
    rt = rts[-1]["token"]
    data = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt, "client_id": CLIENT_ID}).encode()
    req = urllib.request.Request(URL, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        token = json.loads(r.read().decode())["access_token"]
    lines = [l for l in open(ENV, encoding="utf-8").read().splitlines() if not l.startswith("AURORA_HA_TOKEN=")]
    lines.append("AURORA_HA_TOKEN=" + token)
    with open(ENV, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(ENV, 0o600)

if __name__ == "__main__":
    main()
PYEOF
        chmod +x "${INSTALL_DIR}/ha_token_refresh.py"
        cat > /etc/systemd/system/aurora-ha-token.service <<EOF
[Unit]
Description=AuroraRelay Home Assistant token refresher
After=network-online.target docker.service

[Service]
Type=oneshot
ExecStart=${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/ha_token_refresh.py
EOF
        cat > /etc/systemd/system/aurora-ha-token.timer <<EOF
[Unit]
Description=Refresh AuroraRelay Home Assistant token

[Timer]
OnBootSec=5min
OnUnitActiveSec=20min
Persistent=true

[Install]
WantedBy=timers.target
EOF
        systemctl daemon-reload
        systemctl enable --now aurora-ha-token.timer >/dev/null 2>&1 || true
        ok "已安装 HA token 自动刷新定时器"
      else
        warn "未在本机发现 HA 存储文件；跳过 token 自动刷新（可手动在 HA 创建长期令牌后写入 AURORA_HA_TOKEN）"
      fi
    else
      warn "未获取到 HA 访问令牌；MQTT 发现仍可工作，但删除设备时不会清理 HA 注册表（可在 ${ENV_FILE} 中设置 AURORA_HA_TOKEN）"
    fi

    # 若 HA 尚未配置 MQTT 集成，给出提示（自动添加需要 HA 管理员令牌，此处不强行修改 HA 配置）
    if ! curl -fsS -H "Authorization: Bearer ${HA_TOKEN:-none}" "${HA_URL}/api/config" 2>/dev/null | grep -q '"mqtt"'; then
      warn "HA 尚未启用 MQTT 集成：请在 HA 界面 设置→设备与服务→添加集成→MQTT，"
      warn "服务器填 ${MQTT_HOST} 端口 ${MQTT_PORT}，用户名 ${MQTT_ADMIN_USER}，密码见 ${ENV_FILE} 的 AURORA_MQTT_ADMIN_PASS。"
    fi
  else
    warn "未检测到可访问的 Home Assistant（${HA_URL}），跳过 HA 集成配置。"
  fi
fi

# ---------------------------------------------------------------------------
# 7) 完成信息
# ---------------------------------------------------------------------------
echo
ok "AuroraRelay 安装完成"
cat <<EOF

  控制台        : http://${LOCAL_HOST}:${WEB_PORT}/app
  API 文档      : http://${LOCAL_HOST}:${WEB_PORT}/docs
  MQTT Broker   : ${MQTT_HOST}:${MQTT_PORT}  （用户名 ${MQTT_ADMIN_USER}，密码见 ${ENV_FILE}）
  数据目录      : ${INSTALL_DIR}/data （SQLite）
  环境文件      : ${ENV_FILE}（root only，含随机密钥，请勿提交 Git）
  ESP32 默认 MQTT 地址: 已写入固件 platformio.ini 的 AURORA_DEFAULT_MQTT_HOST，如服务器 IP 不同请改固件或设备配网页

常用命令：
  systemctl status aurora-backend mosquitto
  journalctl -u aurora-backend -f
  tail -f /var/log/mosquitto/mosquitto.log
  sudo bash deploy/install.sh --uninstall        # 卸载

下一步：
  1) 打开控制台注册账号并登录
  2) ESP32 上电首次配网（热点 AuroraRelay-XXXX，密码 aurora1234，浏览器 192.168.4.1），MQTT 服务器填 ${MQTT_HOST}
  3) 在控制台「添加设备」认领设备；Home Assistant 会自动出现开关/模式/脉宽实体
EOF
