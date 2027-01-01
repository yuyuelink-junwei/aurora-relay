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

from . import __version__, broker, ha
from .config import get_settings
from .db import Device, EventLog, SessionLocal, User, init_db
from .mqtt_bridge import bridge
from .schemas import (
    DeviceCreate, DeviceOut, DeviceUpdate, LoginRequest, RegisterRequest, TokenResponse,
    UserOut, ControlAction, PairClaimRequest,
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
    loop = asyncio.get_running_loop()
    bridge.start(loop)
    # Make sure the broker ACL exists and the bridge user can connect.
    try:
        broker.sync_acl()
    except Exception as e:
        log.warning("initial ACL sync failed: %s", e)
    yield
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


def _device_out(d: Device) -> DeviceOut:
    return DeviceOut(
        id=d.id, name=d.name, model=d.model, fw=d.fw, online=bool(d.online),
        relay=bool(d.relay), desired=bool(d.desired), mode=d.mode or "toggle",
        pulse_ms=d.pulse_ms or 1000, created_at=d.created_at,
        state=json.loads(d.last_state_json or "{}"),
        mqtt_user=d.mqtt_user, ha_discovery_published=bool(d.ha_discovery_published),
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


@app.get("/api/auth/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)):
    return UserOut(id=user.id, username=user.username, email=user.email, is_admin=bool(user.is_admin), created_at=user.created_at)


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
    """Claim an already-discovered device and bind it to the current account.

    The device must have published a pairing request (it is in
    bridge.pending_devices()). We generate per-device MQTT credentials, write
    the broker password/ACL, send the ack to the device, and publish HA
    discovery.
    """
    pending = {p.get("id"): p for p in bridge.pending_devices()}
    dev_id = req.device_id
    if not dev_id:
        raise HTTPException(400, "缺少设备 ID")
    if dev_id not in pending:
        # Could already be claimed by someone else.
        with SessionLocal() as db:
            existing = db.get(Device, dev_id)
            if existing:
                raise HTTPException(409, "该设备已被认领，如需重新配对请先在设备上恢复出厂")
        raise HTTPException(404, "未发现待配对的设备，请确认设备已联网并处于配网模式")
    info = pending[dev_id]
    claim_token = str(info.get("claim_token") or info.get("token") or "")
    if info.get("legacy_claim"):
        # Older firmware builds don't send a claim token; the device is on the
        # local LAN and has no web-visible token, so a logged-in user on the
        # same network may claim it by ID (the pair-ack is still only sent to
        # the device's own MQTT client over its private ack topic).
        pass
    elif req.claim_token:
        if not claim_token or req.claim_token.strip() != claim_token:
            raise HTTPException(403, "认领令牌不匹配，请核对设备热点页面上的令牌")
    elif not info.get("trusted_device"):
        # The request arrived over the unauthenticated bootstrap channel, so
        # ownership must be proven by the physical claim token when the user
        # does not supply one. (The dashboard auto-fill supplies it.)
        if claim_token:
            raise HTTPException(403, "请输入设备热点页面上显示的认领令牌")

    mqtt_user = f"dev_{dev_id}"
    mqtt_pass = os.urandom(18).hex()
    with SessionLocal() as db:
        if db.get(Device, dev_id):
            raise HTTPException(409, "设备已被绑定")
        # a device bound to another account must be released by its owner first
        dev = Device(
            id=dev_id,
            user_id=user.id,
            name=(req.name or info.get("name") or "ESP32 继电器")[:60],
            fw=(info.get("fw") or "1.0.0")[:24],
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
    ack = {
        "mqtt_host": conf.mqtt_host,
        "mqtt_port": conf.mqtt_port,
        "mqtt_user": mqtt_user,
        "mqtt_pass": mqtt_pass,
        "topic_prefix": f"aurora/d/{dev_id}",
        "ha_prefix": conf.ha_discovery_prefix,
    }
    bridge.send_pair_ack(dev_id, ack)
    with SessionLocal() as db:
        d = db.get(Device, dev_id)
        if d:
            d.ha_discovery_published = True
            db.commit()
    # Allow the device to reconnect with its new credentials and publish state.
    await asyncio.sleep(1.5)
    bridge.publish_discovery(dev_id, out.name, user.id)
    await hub.broadcast({"type": "devices_changed", "user_id": user.id})
    return {"ok": True, "device": out.model_dump()}


@app.get("/api/devices/pending")
async def pending_devices(user: User = Depends(get_current_user)):
    """Discovered-but-unclaimed devices (works for any logged-in user)."""
    with SessionLocal() as db:
        claimed = {d.id for d in db.scalars(select(Device)).all()}
    return {"pending": [p for p in bridge.pending_devices() if p.get("id") not in claimed]}


@app.patch("/api/devices/{device_id}")
async def update_device(device_id: str, req: DeviceUpdate, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        dev = _get_owned_device(db, user, device_id)
        if req.name is not None:
            dev.name = req.name.strip()[:60] or dev.name
        _log(db, device_id, user.id, "rename", dev.name)
        db.commit()
        out = _device_out(dev)
    if bridge.connected.is_set():
        bridge.publish_discovery(device_id, out.name, user.id)
    await hub.broadcast({"type": "devices_changed", "user_id": user.id})
    return {"ok": True, "device": out.model_dump()}


@app.delete("/api/devices/{device_id}")
async def delete_device(device_id: str, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        dev = _get_owned_device(db, user, device_id)
        mqtt_user = dev.mqtt_user
        db.delete(dev)
        _log(db, device_id, user.id, "delete", "")
        db.commit()
    bridge.revoke_pair_ack(device_id)
    getattr(bridge, "_pending_claims", {}).pop(device_id, None)
    ha.remove_discovery(device_id)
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
        action = req.action
        if action not in ("on", "off", "toggle", "pulse", "mode", "pulse_ms", "config"):
            raise HTTPException(400, "未知动作")
        payload: dict = {"action": action}
        if action == "mode":
            if req.mode not in ("toggle", "momentary"):
                raise HTTPException(400, "模式只能是 toggle 或 momentary")
            payload["mode"] = req.mode
            dev.mode = req.mode
        elif action == "pulse_ms":
            ms = int(req.ms or 1000)
            ms = max(100, min(600000, ms))
            payload["ms"] = ms
            dev.pulse_ms = ms
        elif action == "config":
            payload["mode"] = req.mode or dev.mode
            payload["pulse_ms"] = int(req.ms or dev.pulse_ms)
        _log(db, device_id, user.id, f"control:{action}", json.dumps(payload))
        db.commit()
    ok = bridge.publish_command(device_id, payload)
    if not ok:
        raise HTTPException(503, "MQTT 发送失败")
    await hub.broadcast({"type": "command_sent", "device_id": device_id, "user_id": user.id, "payload": payload})
    return {"ok": True}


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
