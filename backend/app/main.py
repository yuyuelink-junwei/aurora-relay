"""FastAPI application: REST API, WebSocket hub, MQTT bridge lifecycle."""
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from . import __version__, binding, broker, ha
from .config import get_settings
from .db import Device, EventLog, PairNonce, SessionLocal, User, init_db
from .mqtt_bridge import bridge
from .schemas import (
    DeviceCreate, DeviceOut, DeviceUpdate, LoginRequest, RegisterRequest, TokenResponse,
    UserOut, ControlAction, PairClaimRequest, PasswordChangeRequest,
)
from .security import (
    create_access_token, decode_token, hash_password, verify_password,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("aurora.app")

WEB_DIR = os.environ.get("AURORA_WEB_DIR", os.path.join(os.path.dirname(__file__), "..", "..", "web"))


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # On backend restart no device has been confirmed online yet: persisted
    # online=True rows are stale. Mark all offline; devices republish "online"
    # on their next state/availability message (typically within seconds).
    try:
        with SessionLocal() as db:
            stale = db.scalars(select(Device).where(Device.online == True)).all()
            for d in stale:
                d.online = False
            db.commit()
    except Exception as e:
        log.warning("reset online flags failed: %s", e)
    loop = asyncio.get_running_loop()
    bridge.start(loop)
    # Make sure the broker ACL exists and the bridge user can connect.
    try:
        broker.sync_acl()
    except Exception as e:
        log.warning("initial ACL sync failed: %s", e)
    watchdog_task = asyncio.create_task(bridge.online_watchdog())
    yield
    watchdog_task.cancel()
    try:
        if bridge.client:
            bridge.client.disconnect()
    except Exception:
        pass


app = FastAPI(title="AuroraRelay Cloud", version=__version__, lifespan=lifespan)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
def _bearer(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def get_current_user(request: Request) -> User:
    token = _bearer(request)
    if not token:
        raise HTTPException(status_code=401, detail="未登录")
    payload = decode_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    with SessionLocal() as db:
        user = db.get(User, int(payload["sub"]))
        if not user:
            raise HTTPException(status_code=401, detail="用户不存在")
        return user


def _parse_channels(d: Device) -> list:
    """Current channel state list for a device, length == channel_count.

    The device-reported list is authoritative; legacy rows without channels_json
    fall back to a single channel built from the top-level columns.
    """
    count = max(1, int(d.channel_count or 1))
    try:
        stored = json.loads(d.channels_json or "[]")
    except Exception:
        stored = []
    by_ch = {}
    if isinstance(stored, list):
        for c in stored:
            try:
                by_ch[int(c.get("ch"))] = c
            except Exception:
                continue
    relay_default = bool(d.relay)
    mode_default = d.mode or "toggle"
    pulse_default = int(d.pulse_ms or 1000)
    desired_default = bool(d.desired)
    out = []
    for ch in range(1, count + 1):
        c = by_ch.get(ch)
        if c is None:
            c = {"ch": ch, "relay": relay_default if ch == 1 else False,
                 "desired": desired_default if ch == 1 else False,
                 "mode": mode_default if ch == 1 else "toggle",
                 "pulse_ms": pulse_default if ch == 1 else 1000}
        out.append({
            "ch": ch,
            "relay": bool(c.get("relay", False)),
            "desired": bool(c.get("desired", c.get("relay", False))),
            "mode": "momentary" if c.get("mode") == "momentary" else "toggle",
            "pulse_ms": int(c.get("pulse_ms", pulse_default)),
        })
    return out


def _parse_channel_names(d: Device) -> dict:
    try:
        names = json.loads(d.channel_names_json or "{}")
        if isinstance(names, dict):
            return {str(k): str(v)[:32] for k, v in names.items() if str(v).strip()}
    except Exception:
        pass
    return {}


def _device_out(d: Device) -> DeviceOut:
    channels = _parse_channels(d)
    names = _parse_channel_names(d)
    ch_out = []
    for c in channels:
        c2 = dict(c)
        c2["name"] = names.get(str(c["ch"]), "")
        ch_out.append(c2)
    first = ch_out[0] if ch_out else {"relay": bool(d.relay), "desired": bool(d.desired), "mode": d.mode or "toggle", "pulse_ms": d.pulse_ms or 1000}
    return DeviceOut(
        id=d.id, name=d.name, model=d.model, fw=d.fw, online=bool(d.online),
        relay=bool(first["relay"]), desired=bool(first["desired"]), mode=first["mode"],
        pulse_ms=first["pulse_ms"], created_at=d.created_at,
        state=json.loads(d.last_state_json or "{}"),
        mqtt_user=d.mqtt_user, ha_discovery_published=bool(d.ha_discovery_published),
        channel_count=max(1, int(d.channel_count or 1)), channels=ch_out, channel_names=names,
    )


def _get_owned_device(db, user: User, device_id: str) -> Device:
    dev = db.get(Device, device_id)
    if not dev:
        raise HTTPException(status_code=404, detail="设备不存在")
    if dev.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权访问该设备")
    return dev


def _log(db, device_id: str | None, user_id: int | None, action: str, detail: str = ""):
    db.add(EventLog(device_id=device_id, user_id=user_id, action=action, detail=detail))


# ---------------------------------------------------------------------------
# WebSocket hub
# ---------------------------------------------------------------------------
class WsHub:
    def __init__(self):
        self.clients: dict[int, set[WebSocket]] = {}

    async def connect(self, ws: WebSocket, user: User):
        await ws.accept()
        self.clients.setdefault(user.id, set()).add(ws)

    def disconnect(self, ws: WebSocket):
        for uid, conns in self.clients.items():
            conns.discard(ws)

    async def broadcast(self, message: dict):
        uid = message.get("user_id")
        targets = list(self.clients.get(uid, set())) if uid is not None else [
            ws for conns in self.clients.values() for ws in conns
        ]
        dead = []
        for ws in targets:
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


hub = WsHub()
bridge.register_ws(hub.broadcast)


@app.get("/api/health")
async def health():
    return {"status": "ok", "version": __version__, "mqtt": bridge.connected.is_set()}


@app.get("/api/status")
async def status():
    return {"ok": True, "version": __version__, "mqtt": bridge.connected.is_set()}


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
@app.post("/api/auth/register", response_model=TokenResponse)
async def register(req: RegisterRequest):
    if not get_settings().allow_registration:
        raise HTTPException(403, "开放注册已关闭，请联系管理员")
    username = req.username.strip()
    if len(username) < 3 or len(username) > 32:
        raise HTTPException(400, "用户名长度需为 3-32 个字符")
    if len(req.password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.username == username)):
            raise HTTPException(409, "用户名已存在")
        if req.email and db.scalar(select(User).where(User.email == req.email)):
            raise HTTPException(409, "邮箱已被注册")
        user = User(username=username, email=req.email or None, password_hash=hash_password(req.password))
        db.add(user)
        db.commit()
        db.refresh(user)
        _log(db, None, user.id, "register", username)
        db.commit()
        token = create_access_token(user.id, user.username)
        return TokenResponse(access_token=token, user=UserOut(id=user.id, username=user.username, email=user.email, is_admin=bool(user.is_admin), created_at=user.created_at))


@app.post("/api/auth/login", response_model=TokenResponse)
async def login(req: LoginRequest):
    username = req.username.strip()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == username))
        if not user or not verify_password(req.password, user.password_hash):
            raise HTTPException(401, "用户名或密码错误")
        _log(db, None, user.id, "login", username)
        db.commit()
        token = create_access_token(user.id, user.username)
        return TokenResponse(access_token=token, user=UserOut(id=user.id, username=user.username, email=user.email, is_admin=bool(user.is_admin), created_at=user.created_at))


@app.post("/api/account/password")
async def change_password(req: PasswordChangeRequest, user: User = Depends(get_current_user)):
    """Change the logged-in account's password (requires current password)."""
    if req.new_password == req.old_password:
        raise HTTPException(400, "新密码不能与旧密码相同")
    with SessionLocal() as db:
        u = db.get(User, user.id)
        if not u or not verify_password(req.old_password, u.password_hash):
            raise HTTPException(403, "当前密码不正确")
        u.password_hash = hash_password(req.new_password)
        _log(db, None, u.id, "password_change", "")
        db.commit()
    return {"ok": True}


@app.get("/api/auth/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)):
    return UserOut(id=user.id, username=user.username, email=user.email, is_admin=bool(user.is_admin), created_at=user.created_at)


# ---------------------------------------------------------------------------
# Account binding token (Step B). Shown/copyable only to the logged-in owner;
# reset invalidates the old token immediately (devices need the new token to claim).
# ---------------------------------------------------------------------------
def _bind_token_out(user: User) -> dict:
    tok = binding.decrypt_token(user.bind_token_enc or "")
    return {"exists": bool(tok), "owner": user.username, "token": tok,
            "created_at": user.bind_token_created_at}


def _issue_bind_token(db, user: User) -> dict:
    tok = binding.new_bind_token()
    user.bind_token_enc = binding.encrypt_token(tok)
    user.bind_token_created_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    db.commit()
    return _bind_token_out(user)


@app.get("/api/account/bind-token")
async def get_bind_token(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        u = db.get(User, user.id)
        # Lazily create a token on first view so every account has one.
        if not u.bind_token_enc:
            return _issue_bind_token(db, u)
        return _bind_token_out(u)


@app.post("/api/account/bind-token/reset")
async def reset_bind_token(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        u = db.get(User, user.id)
        out = _issue_bind_token(db, u)
        _log(db, None, u.id, "bind_token_reset", "")
        db.commit()
        return out


@app.get("/api/account/binding-info")
async def binding_info(user: User = Depends(get_current_user)):
    """Non-secret summary used by the console binding panel."""
    with SessionLocal() as db:
        u = db.get(User, user.id)
        tok = binding.decrypt_token(u.bind_token_enc or "")
        return {"owner": u.username, "exists": bool(tok), "token_hint": (tok[:4] + "…" + tok[-4:]) if tok else "",
                "created_at": u.bind_token_created_at, "default_owner": get_settings().bind_owner_default}


# ---------------------------------------------------------------------------
# Device routes
# ---------------------------------------------------------------------------
@app.get("/api/devices")
async def list_devices(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        devices = db.scalars(select(Device).where(Device.user_id == user.id).order_by(Device.created_at.desc())).all()
        return {"devices": [_device_out(d).model_dump() for d in devices]}


@app.post("/api/devices/add")
async def add_device(req: DeviceCreate, user: User = Depends(get_current_user)):
    """Claim a pending device that has proven ownership of THIS account's binding token.

    The device must have published a signed claim {id, owner, nonce, sig} where
    sig = HMAC-SHA256(bindToken, id|owner|nonce). The MQTT bridge has already
    verified the signature and rejected replayed nonces before the device shows
    up in pending_devices(owner). Here we enforce:
      * the pending entry belongs to the caller's username (owner == user.username)
      * the device is not already bound to any account
      * the caller actually holds the same binding token (re-verify signature)
    Then per-device MQTT credentials are generated, the broker is updated and the
    credentials are sent to the device as an AES-256-GCM encrypted envelope keyed
    by the account binding token (HKDF) and bound to the claim nonce.
    """
    dev_id = req.device_id
    if not dev_id:
        raise HTTPException(400, "缺少设备 ID")
    # Internal pending claims include the verified nonce (never returned by the public pending API).
    pending = {p.get("id"): p for p in getattr(bridge, "_pending_claims", {}).values() if p.get("owner") == user.username}
    with SessionLocal() as db:
        existing = db.get(Device, dev_id)
        if existing:
            if existing.user_id == user.id:
                raise HTTPException(409, "该设备已绑定到当前账号")
            raise HTTPException(409, "该设备已被绑定，如需重新配对请先在设备上恢复出厂设置")
    if dev_id not in pending:
        # Do not leak whether the device exists for another account.
        raise HTTPException(404, "未发现归属当前账号的待绑定设备（设备需配置本账号的绑定令牌）")
    info = pending[dev_id]
    if info.get("owner") != user.username:
        raise HTTPException(403, "该设备不属于当前账号")
    nonce = str(info.get("nonce") or "")
    sig = str(info.get("sig") or "")
    with SessionLocal() as db:
        u = db.get(User, user.id)
        bind_token = binding.decrypt_token(u.bind_token_enc or "")
        pnonce = db.scalar(select(PairNonce).where(PairNonce.nonce == nonce, PairNonce.device_id == dev_id, PairNonce.owner == user.username))
    # Re-verify the signature against the CURRENT binding token (a reset between
    # claim publication and this call must invalidate the old pending claim).
    if not bind_token or not pnonce or not binding.verify_claim_signature(bind_token, dev_id, user.username, nonce, sig):
        raise HTTPException(403, "绑定令牌校验失败，请确认设备配置的是本账号当前的绑定令牌")
    mqtt_user = f"dev_{dev_id}"
    mqtt_pass = os.urandom(18).hex()
    with SessionLocal() as db:
        if db.get(Device, dev_id):
            raise HTTPException(409, "设备已被绑定")
        dev = Device(
            id=dev_id,
            user_id=user.id,
            name=(req.name or info.get("name") or "ESP32 继电器")[:60],
            fw=(info.get("fw") or "1.1.0")[:24],
            token=os.urandom(24).hex(),
            mqtt_user=mqtt_user,
            mqtt_pass=mqtt_pass,
        )
        db.add(dev)
        _log(db, dev_id, user.id, "claim", f"user={user.username}")
        db.commit()
        out = _device_out(dev)
    try:
        broker.add_mqtt_user(mqtt_user, mqtt_pass)
        broker.sync_acl()
    except Exception as e:
        log.warning("broker update failed: %s", e)
    conf = get_settings()
    plaintext = {
        "mqtt_user": mqtt_user, "mqtt_pass": mqtt_pass,
        "mqtt_host": conf.mqtt_host, "mqtt_port": conf.mqtt_port,
        "topic_prefix": f"aurora/d/{dev_id}", "nonce": nonce,
    }
    envelope = binding.encrypt_pair_ack(bind_token, dev_id, plaintext)
    # Consumption tracking: the PairNonce row is kept (used=True) forever so this
    # signed claim can never be replayed; only the pending ack is one-time.
    bridge.send_pair_ack(dev_id, nonce, envelope)
    with SessionLocal() as db:
        d = db.get(Device, dev_id)
        if d:
            d.ha_discovery_published = True
            db.commit()
    await asyncio.sleep(1.5)
    bridge.publish_discovery(dev_id, out.name, user.id, out.channel_names, out.channel_count)
    await hub.broadcast({"type": "devices_changed", "user_id": user.id})
    return {"ok": True, "device": out.model_dump()}


@app.get("/api/devices/pending")
async def pending_devices(user: User = Depends(get_current_user)):
    """Devices that published a valid signed claim for THIS account only.

    Device entries never include the claim token/nonce/signature and are never
    shown to other accounts (nor pushed to their WebSockets).
    """
    return {"pending": bridge.pending_devices(owner=user.username)}


@app.patch("/api/devices/{device_id}")
async def update_device(device_id: str, req: DeviceUpdate, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        dev = _get_owned_device(db, user, device_id)
        if req.name is not None:
            dev.name = req.name.strip()[:60] or dev.name
        if req.channel_names is not None:
            count = max(1, int(dev.channel_count or 1))
            names = _parse_channel_names(dev)
            for k, v in req.channel_names.items():
                try:
                    ch = int(k)
                except Exception:
                    continue
                if ch < 1 or ch > count:
                    continue
                nm = str(v).strip()[:32]
                if nm:
                    names[str(ch)] = nm
                else:
                    names.pop(str(ch), None)
            dev.channel_names_json = json.dumps(names, ensure_ascii=False)
        _log(db, device_id, user.id, "rename", dev.name)
        db.commit()
        out = _device_out(dev)
    if bridge.connected.is_set():
        bridge.publish_discovery(device_id, out.name, user.id, out.channel_names, out.channel_count)
    await hub.broadcast({"type": "devices_changed", "user_id": user.id})
    return {"ok": True, "device": out.model_dump()}


@app.delete("/api/devices/{device_id}")
async def delete_device(device_id: str, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        dev = _get_owned_device(db, user, device_id)
        mqtt_user = dev.mqtt_user
        count = int(dev.channel_count or 1)
        db.delete(dev)
        _log(db, device_id, user.id, "delete", "")
        db.commit()
    bridge.revoke_pair_ack(device_id)
    getattr(bridge, "_pending_claims", {}).pop(device_id, None)
    ha.remove_discovery(device_id, channel_count=count)
    try:
        broker.remove_mqtt_user(mqtt_user)
        broker.sync_acl()
    except Exception as e:
        log.warning("broker cleanup failed: %s", e)
    # Best-effort removal of HA registry entries left behind (needs AURORA_HA_TOKEN).
    try:
        await asyncio.to_thread(ha.remove_ha_registry_entities, device_id)
    except Exception as e:
        log.warning("HA registry cleanup failed: %s", e)
    await hub.broadcast({"type": "devices_changed", "user_id": user.id})
    return {"ok": True}


@app.post("/api/devices/{device_id}/control")
async def control_device(device_id: str, req: ControlAction, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        dev = _get_owned_device(db, user, device_id)
        if not bridge.connected.is_set():
            raise HTTPException(503, "MQTT 未连接，请稍后重试")
        count = max(1, int(dev.channel_count or 1))
        action = req.action
        if action not in ("on", "off", "toggle", "pulse", "mode", "pulse_ms", "config",
                          "schedule_set", "schedule_delete", "countdown"):
            raise HTTPException(400, "未知动作")
        ch = req.ch if req.ch is not None else 1
        if ch < 1 or ch > count:
            raise HTTPException(400, f"通道号无效（有效范围 1..{count}）")
        payload: dict = {"action": action, "ch": ch}
        channels = _parse_channels(dev)
        c = channels[ch - 1]
        if action == "mode":
            if req.mode not in ("toggle", "momentary"):
                raise HTTPException(400, "模式只能是 toggle 或 momentary")
            payload["mode"] = req.mode
            c["mode"] = req.mode
        elif action == "pulse_ms":
            ms = int(req.ms or 1000)
            ms = max(100, min(600000, ms))
            payload["ms"] = ms
            c["pulse_ms"] = ms
        elif action == "config":
            payload["mode"] = req.mode or c["mode"]
            payload["pulse_ms"] = int(req.ms or c["pulse_ms"])
            c["mode"] = payload["mode"]
            c["pulse_ms"] = payload["pulse_ms"]
            if req.tz:
                payload["tz"] = str(req.tz)[:32]
            if req.ntp:
                payload["ntp"] = str(req.ntp)[:64]
        elif action == "schedule_set":
            # Device is the source of truth for schedules; validate basic shape and pass through.
            # Empty sched_id = create: the device assigns the first free slot (1..8).
            sid = str(req.sched_id or "").strip()
            if len(sid) > 8 or (sid and not sid.isdigit()):
                raise HTTPException(400, "schedule id 无效")
            payload["sched_id"] = sid
            if req.enabled is not None:
                payload["enabled"] = bool(req.enabled)
            if req.time is not None:
                t = str(req.time).strip()
                try:
                    hh, mm = t.split(":")
                    hh_i, mm_i = int(hh), int(mm)
                except Exception:
                    raise HTTPException(400, "时间格式须为 HH:MM")
                if not (0 <= hh_i <= 23 and 0 <= mm_i <= 59):
                    raise HTTPException(400, "时间超出范围")
                payload["time"] = f"{hh_i:02d}:{mm_i:02d}"
            if req.state is not None:
                payload["state"] = bool(req.state)
            if req.days is not None:
                days = []
                for d in req.days:
                    try:
                        di = int(d)
                    except Exception:
                        continue
                    if 0 <= di <= 6 and di not in days:
                        days.append(di)
                payload["days"] = sorted(days)
        elif action == "schedule_delete":
            sid = str(req.sched_id or "").strip()
            if not sid or len(sid) > 8:
                raise HTTPException(400, "schedule id 不能为空")
            payload["sched_id"] = sid
        elif action == "countdown":
            # minutes -> device protocol uses seconds "delay" (兼容 minutes 字段)
            if req.minutes is None and req.delay is None:
                raise HTTPException(400, "请填写倒计时分钟数")
            minutes = int(req.minutes if req.minutes is not None else max(1, int(req.delay or 60) // 60))
            if minutes < 1 or minutes > 1440:
                raise HTTPException(400, "倒计时分钟数须为 1..1440")
            payload["minutes"] = minutes
            payload["delay"] = minutes * 60
            payload["state"] = bool(req.state) if req.state is not None else True
        dev.channels_json = json.dumps(channels)
        # Legacy top-level columns mirror channel 1
        dev.relay, dev.desired, dev.mode, dev.pulse_ms = channels[0]["relay"], channels[0]["desired"], channels[0]["mode"], channels[0]["pulse_ms"]
        _log(db, device_id, user.id, f"control:{action}", json.dumps(payload))
        db.commit()
    ok = bridge.publish_command(device_id, payload)
    if not ok:
        raise HTTPException(503, "MQTT 发送失败")
    await hub.broadcast({"type": "command_sent", "device_id": device_id, "user_id": user.id, "payload": payload})
    return {"ok": True, "ch": ch}


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, token: str = ""):
    payload = decode_token(token)
    if not payload:
        await ws.close(code=4401)
        return
    with SessionLocal() as db:
        user = db.get(User, int(payload["sub"]))
        if not user:
            await ws.close(code=4401)
            return
    await hub.connect(ws, user)
    try:
        await ws.send_json({"type": "hello", "user_id": user.id})
        while True:
            # keepalive; client pings are ignored beyond the receive loop
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hub.disconnect(ws)


# ---------------------------------------------------------------------------
# Static web frontend
# ---------------------------------------------------------------------------
if os.path.isdir(WEB_DIR):
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/")
async def index():
    p = os.path.join(WEB_DIR, "index.html")
    if os.path.exists(p):
        return FileResponse(p)
    return JSONResponse({"service": "AuroraRelay Cloud", "docs": "/docs"})


@app.get("/app")
async def app_page():
    p = os.path.join(WEB_DIR, "app.html")
    if os.path.exists(p):
        return FileResponse(p)
    return JSONResponse({"error": "app.html not found"}, status_code=404)
