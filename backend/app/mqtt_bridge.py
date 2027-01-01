"""MQTT bridge between ESP32 devices and the FastAPI backend.

Topics (ntfy-style, all under aurora/):
  aurora/pair-request         device -> backend  (unpaired, bootstrap)
  aurora/pair-ack/{id}        backend -> device  (per-device MQTT credentials)
  aurora/d/{id}/state         device -> backend  (retained JSON state)
  aurora/d/{id}/availability  device -> backend  (online/offline, LWT)
  aurora/d/{id}/cmd           backend -> device  (JSON action)

The bridge runs a paho-mqtt client in a background thread; incoming messages
are dispatched on the asyncio loop so WebSocket broadcasts stay thread-safe.
"""
import asyncio
import json
import logging
import threading
from typing import Optional

import paho.mqtt.client as mqtt
from sqlalchemy import select

from .config import get_settings
from .db import Device, EventLog, SessionLocal, gen_secret

log = logging.getLogger("aurora.mqtt")

# Topics allowed for an unpaired device (bootstrap): pair only.
PAIR_REQUEST_TOPIC = "aurora/pair-request"
PAIR_ACK_PREFIX = "aurora/pair-ack/"
PAIR_ACK_TTL_SECONDS = 600


class MqttBridge:
    def __init__(self):
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.client: Optional[mqtt.Client] = None
        self.connected = threading.Event()
        self._ws_callbacks = []
        self._lock = threading.Lock()
        # pending pair acks: device_id -> {payload, expires_at}
        self._pending_acks: dict[str, tuple[dict, float]] = {}
        # Last time each device was seen online (state/availability) for watchdog
        self._last_seen: dict[str, float] = {}
        self._watchdog_task = None

    # ------------------------------------------------------------------ events
    def register_ws(self, cb):
        self._ws_callbacks.append(cb)

    def _broadcast(self, message: dict):
        if not self.loop:
            return
        for cb in list(self._ws_callbacks):
            try:
                asyncio.run_coroutine_threadsafe(cb(message), self.loop)
            except Exception:
                pass

    # -------------------------------------------------------------- lifecycle
    def start(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        conf = get_settings()
        c = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id="aurora-backend",
            protocol=mqtt.MQTTv311,
            clean_session=True,
        )
        c.username_pw_set(conf.mqtt_admin_user, conf.mqtt_admin_pass or None)
        c.reconnect_delay_set(min_delay=1, max_delay=10)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        self.client = c
        threading.Thread(target=self._run, name="mqtt-bridge", daemon=True).start()

    def _run(self):
        while True:
            try:
                self.client.connect(get_settings().mqtt_host, get_settings().mqtt_port, keepalive=30)
                self.client.loop_forever(retry_first_connection=True)
            except Exception as e:  # pragma: no cover - defensive reconnect
                log.warning("mqtt connect error: %s", e)
                import time

                time.sleep(2)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        log.info("MQTT connected rc=%s", reason_code)
        if reason_code == 0 or str(reason_code) == "Success":
            client.subscribe(PAIR_REQUEST_TOPIC, qos=1)
            # Backward compatibility: older firmware builds published their claim
            # on aurora/pair/<device-id> (without token). Accept both.
            client.subscribe("aurora/pair/+", qos=1)
            client.subscribe("aurora/d/+/state", qos=1)
            client.subscribe("aurora/d/+/availability", qos=1)
            client.subscribe("aurora/d/+/pair-ack", qos=1)
            self.connected.set()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        log.warning("MQTT disconnected rc=%s", reason_code)
        self.connected.clear()

    # --------------------------------------------------------------- inbound
    def _on_message(self, client, userdata, msg):
        try:
            topic = msg.topic
            payload = msg.payload.decode("utf-8", "replace")
            if topic == PAIR_REQUEST_TOPIC:
                # Legacy unauthenticated topic: rejected in Step B (signed claims only).
                log.warning("[pair] rejected legacy unsigned claim on %s", topic)
            elif topic.startswith("aurora/pair/") and topic.count("/") == 2:
                self._handle_pair_request(payload, topic_id=topic.rsplit("/", 1)[-1])
            elif topic.startswith("aurora/d/") and topic.endswith("/state"):
                dev_id = topic[len("aurora/d/"):-len("/state")]
                # A device state message on an unclaimed-id topic means the
                # device is provisioned but not bound; keep showing it as pending.
                self._handle_state(dev_id, payload)
            elif topic.startswith("aurora/d/") and topic.endswith("/availability"):
                dev_id = topic[len("aurora/d/"):-len("/availability")]
                self._handle_availability(dev_id, payload)
            elif topic.startswith("aurora/d/") and topic.endswith("/pair-ack"):
                dev_id = topic[len("aurora/d/"):-len("/pair-ack")]
                self._handle_pair_ack(dev_id, payload)
        except Exception as e:
            log.exception("mqtt message handling failed: %s", e)

    # -------------------------------------------------------------- pairing
    # Step B signed claim protocol. Device publishes on aurora/pair/{id}:
    #   {"id","owner","nonce","sig"}  with sig = HMAC-SHA256(bindToken, "id|owner|nonce")
    # The backend looks up the owner account, verifies with the account's binding
    # token, rejects replayed nonces, and only then lists the device as pending
    # for that owner. Invalid / unsigned / legacy-unsigned claims are dropped
    # with a log line (no response is ever sent on the claim topic).
    def _handle_pair_request(self, payload: str, topic_id: str | None = None):
        import time
        try:
            data = json.loads(payload)
        except Exception:
            return
        dev_id = str(data.get("id", "") or topic_id or "")[:48]
        owner = str(data.get("owner", "")).strip()[:64]
        nonce = str(data.get("nonce", "")).strip().lower()
        sig = str(data.get("sig", "")).strip().lower()
        if not dev_id:
            return
        if not (owner and nonce and sig):
            log.warning("[pair] rejected unauthenticated claim for device=%s (missing owner/nonce/sig)", dev_id)
            return
        if len(nonce) < 16 or len(nonce) > 64 or any(ch not in "0123456789abcdef" for ch in nonce):
            log.warning("[pair] rejected claim for device=%s: malformed nonce", dev_id)
            return
        # Verify against the owner account's binding token.
        now = time.time()
        with SessionLocal() as db:
            from .db import PairNonce, User
            from .binding import decrypt_token, verify_claim_signature
            user = db.scalar(select(User).where(User.username == owner))
            if not user:
                log.warning("[pair] rejected claim for device=%s: owner '%s' does not exist", dev_id, owner)
                return
            bind_token = decrypt_token(user.bind_token_enc or "")
            if not bind_token:
                log.warning("[pair] rejected claim for device=%s: owner '%s' has no binding token", dev_id, owner)
                return
            if not verify_claim_signature(bind_token, dev_id, owner, nonce, sig):
                log.warning("[pair] rejected claim for device=%s: signature verification failed (owner=%s)", dev_id, owner)
                return
            # Replay protection: nonce must never have been used before.
            if db.get(PairNonce, nonce):
                log.warning("[pair] rejected claim for device=%s: nonce replay", dev_id)
                return
            # Device already bound to an account cannot be claimed again.
            existing = db.get(Device, dev_id)
            if existing:
                log.info("[pair] claim for already-bound device=%s ignored", dev_id)
                return
            db.add(PairNonce(nonce=nonce, device_id=dev_id, owner=owner, used=True))
            db.commit()
        # Accepted: publish credentials if a claim ack for this exact nonce is
        # already armed, otherwise queue the device for the owner's console.
        ack = self._ack_for_nonce(dev_id, nonce)
        if ack:
            self._publish_ack(dev_id, ack)
            return
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._notify_pair_request(data, nonce), self.loop)

    async def _notify_pair_request(self, data: dict, nonce: str):
        dev_id = str(data.get("id", ""))
        owner = str(data.get("owner", ""))
        if not dev_id:
            return
        self._pending_claims = getattr(self, "_pending_claims", {})
        with SessionLocal() as db:
            from .db import User
            if db.get(Device, dev_id):
                return
            user = db.scalar(select(User).where(User.username == owner))
            if not user:
                return
            user_id = user.id
        # Store only what the owner's console needs: never the signature/nonce secret material beyond labels.
        info = {
            "id": dev_id, "owner": owner, "user_id": user_id, "nonce": nonce,
            "sig": str(data.get("sig", "")).lower(),
            "fw": data.get("fw", ""), "name": data.get("name", ""), "mac": data.get("mac", ""),
            "ip": data.get("ip", ""), "channel_count": data.get("channel_count", 1),
            "received_at": __import__("time").time(),
        }
        self._pending_claims[dev_id] = info
        for cb in list(self._ws_callbacks):
            try:
                await cb({"type": "pair_request", "user_id": user_id, "device": {k: v for k, v in info.items() if k not in ("nonce", "sig", "user_id")}})
            except Exception:
                pass

    def pending_devices(self, owner: str | None = None) -> list[dict]:
        import time
        # Expire stale pending entries (device stopped asking after 10 minutes).
        claims = getattr(self, "_pending_claims", {})
        now = time.time()
        for k in [k for k, v in claims.items() if now - float(v.get("received_at", now)) > 600]:
            claims.pop(k, None)
        items = list(claims.values())
        if owner is not None:
            items = [p for p in items if p.get("owner") == owner]
        # Never expose internal fields to the API response.
        return [{k: v for k, v in p.items() if k not in ("nonce", "sig")} for p in items]

    def _ack_for_nonce(self, dev_id: str, nonce: str) -> dict | None:
        """Return the encrypted pair-ack envelope armed for this device+nonce (one-time)."""
        ack = self._pending_acks.get(dev_id)
        if not ack:
            return None
        envelope, expires, ack_nonce = ack
        if ack_nonce == nonce and __import__("time").time() < expires:
            return envelope
        return None

    def _handle_pair_ack(self, dev_id: str, payload: str):
        pass

    def _publish_ack(self, dev_id: str, payload: dict):
        if not self.client:
            return
        self.client.publish(f"{PAIR_ACK_PREFIX}{dev_id}", json.dumps(payload, separators=(",", ":")), qos=1, retain=False)

    def send_pair_ack(self, dev_id: str, nonce: str, envelope: dict):
        """Arm and send the encrypted credentials for one claim nonce."""
        import time

        self._pending_acks[dev_id] = (envelope, time.time() + 3600, nonce)
        getattr(self, "_pending_claims", {}).pop(dev_id, None)
        self._publish_ack(dev_id, envelope)

    def revoke_pair_ack(self, dev_id: str):
        self._pending_acks.pop(dev_id, None)

    # ---------------------------------------------------------------- state
    def _handle_state(self, dev_id: str, payload: str):
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._notify_state(dev_id, data), self.loop)

    async def _notify_state(self, dev_id: str, data: dict):
        with SessionLocal() as db:
            dev = db.get(Device, dev_id)
            if not dev:
                return
            dev.online = True
            self._last_seen[dev_id] = __import__("time").time()
            raw_channels = data.get("channels")
            channels = []
            if isinstance(raw_channels, list) and raw_channels:
                for i, c in enumerate(raw_channels):
                    if not isinstance(c, dict):
                        continue
                    try:
                        ch = int(c.get("ch", i + 1))
                    except Exception:
                        ch = i + 1
                    channels.append({
                        "ch": ch,
                        "relay": bool(c.get("relay", False)),
                        "desired": bool(c.get("desired", c.get("relay", False))),
                        "mode": "momentary" if c.get("mode") == "momentary" else "toggle",
                        "pulse_ms": max(100, min(600000, int(c.get("pulse_ms", 1000) or 1000))),
                    })
                if channels:
                    channels.sort(key=lambda x: x["ch"])
                    dev.channel_count = max(ch["ch"] for ch in channels)
                    dev.channels_json = json.dumps(channels)
            if not channels:
                # Legacy single-channel payload: keep channel 1 in sync.
                count = max(1, int(dev.channel_count or 1))
                try:
                    stored = json.loads(dev.channels_json or "[]")
                except Exception:
                    stored = []
                channels = stored if isinstance(stored, list) and stored else [
                    {"ch": n, "relay": False, "desired": False, "mode": "toggle", "pulse_ms": 1000} for n in range(1, count + 1)
                ]
                channels[0].update({
                    "relay": bool(data.get("relay", False)),
                    "desired": bool(data.get("desired", data.get("relay", False))),
                    "mode": "momentary" if data.get("mode") == "momentary" else "toggle",
                    "pulse_ms": max(100, min(600000, int(data.get("pulse_ms", 1000) or 1000))),
                })
                dev.channels_json = json.dumps(channels)
            first = channels[0]
            dev.relay = first["relay"]
            dev.desired = first["desired"]
            dev.mode = first["mode"]
            dev.pulse_ms = first["pulse_ms"]
            if data.get("fw"):
                dev.fw = str(data.get("fw"))[:24]
            dev.last_state_json = json.dumps(data)
            db.commit()
            user_id = dev.user_id
            dev_name = dev.name
            count = int(dev.channel_count or 1)
            names = {}
            try:
                names = json.loads(dev.channel_names_json or "{}") or {}
            except Exception:
                names = {}
            event = {
                "type": "state",
                "device_id": dev_id,
                "user_id": user_id,
                "online": True,
                "relay": dev.relay,
                "desired": dev.desired,
                "mode": dev.mode,
                "pulse_ms": dev.pulse_ms,
                "channel_count": count,
                "channels": [dict(c, name=names.get(str(c["ch"]), "")) for c in channels],
                "schedules": data.get("schedules", []),
                "countdowns": data.get("countdowns", []),
                "time_synced": bool(data.get("time_synced", False)),
                "time": data.get("time", ""),
                "tz": data.get("tz", ""),
                "ntp": data.get("ntp", ""),
                "source": data.get("source", "device"),
            }
        self._broadcast(event)
        # Legacy firmware publishes state without channels[]; republish a normalized
        # retained state (with channels[] and the legacy top-level mirrors) so Home
        # Assistant templates and multi-channel clients always see the channel array.
        try:
            if not isinstance(data.get("channels"), list) or not data.get("channels"):
                norm = dict(data)
                norm["channels"] = channels
                norm["channel_count"] = count
                normalized = json.dumps(norm)
                if self.client and self.connected.is_set():
                    self.client.publish(f"aurora/d/{dev_id}/state", normalized, qos=1, retain=True)
        except Exception:
            pass
        # Discovery is (re)published on every state report so HA always sees
        # the current entity set (the backend admin has homeassistant/# access).
        from .ha import publish_discovery

        publish_discovery(dev_id, dev_name, user_id, names, channel_count=count)

    def _handle_availability(self, dev_id: str, payload: str):
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._notify_availability(dev_id, payload.strip()), self.loop)

    async def online_watchdog(self, interval: float = 5.0, timeout: float = 45.0):
        """Mark devices offline if no state/availability was received recently.

        Covers cases where the broker never sees the device LWT (server-side
        network glitches, proxy restart, device frozen without TCP FIN).
        Firmware LWT gives the fast path (~15-30s); this is the safety net.
        """
        import time as _time
        while True:
            await asyncio.sleep(interval)
            now = _time.time()
            changed = []
            with SessionLocal() as db:
                devices = db.scalars(select(Device).where(Device.online == True)).all()
                for d in devices:
                    seen = self._last_seen.get(d.id)
                    # Only devices advertising heartbeat support are watchdog-eligible;
                    # older firmware remains governed by broker LWT/reconnect only.
                    try:
                        hb = bool((json.loads(d.last_state_json or "{}") or {}).get("heartbeat"))
                    except Exception:
                        hb = False
                    if hb and seen is not None and now - seen > timeout:
                        d.online = False
                        changed.append((d.id, d.user_id))
                if changed:
                    db.commit()
            for dev_id, user_id in changed:
                log.info("watchdog: device %s marked offline (no heartbeat for >%ss)", dev_id, timeout)
                self._last_seen.pop(dev_id, None)
                self._broadcast({"type": "availability", "device_id": dev_id, "online": False, "user_id": user_id, "reason": "timeout"})
                try:
                    self.client.publish(f"aurora/d/{dev_id}/availability", "offline", qos=1, retain=True)
                except Exception:
                    pass

    async def _notify_availability(self, dev_id: str, status: str):
        import time as _time
        online = status.strip().lower() == "online"
        with SessionLocal() as db:
            dev = db.get(Device, dev_id)
            if not dev:
                return
            if online:
                self._last_seen[dev_id] = _time.time()
            else:
                self._last_seen.pop(dev_id, None)
            if bool(dev.online) == online:
                # Still record heartbeat; only broadcast on transition.
                db.commit()
                return
            dev.online = online
            user_id = dev.user_id
            db.commit()
        self._broadcast({"type": "availability", "device_id": dev_id, "online": online, "user_id": user_id})
        from .ha import publish_availability

        publish_availability(dev_id, online)

    # ---------------------------------------------------------------- commands
    def publish_command(self, dev_id: str, payload: dict, qos: int = 1) -> bool:
        if not self.client or not self.connected.is_set():
            return False
        self.client.publish(f"aurora/d/{dev_id}/cmd", json.dumps(payload), qos=qos)
        return True

    # ------------------------------------------------------- backend -> HA
    def publish_discovery(self, dev_id: str, name: str, user_id: int, channel_names: dict | None = None, channel_count: int | None = None):
        """Publish HA MQTT discovery config for a device (all channels)."""
        from .ha import publish_discovery

        publish_discovery(dev_id, name, user_id, channel_names or {}, channel_count)

    def remove_discovery(self, dev_id: str, channel_count: int | None = None):
        from .ha import remove_discovery

        remove_discovery(dev_id, channel_count)

    def notify_device_changed(self, dev_id: str, reason: str):
        """Tell every connected device of its current config (best effort)."""
        payload = {"action": "config", "reason": reason}
        self.publish_command(dev_id, payload)


bridge = MqttBridge()
