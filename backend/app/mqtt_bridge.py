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
                self._handle_pair_request(payload)
            elif topic.startswith("aurora/pair/") and topic.count("/") == 2:
                # legacy claim topic: aurora/pair/<device-id>
                try:
                    data = json.loads(payload)
                except Exception:
                    data = {}
                data.setdefault("id", topic.rsplit("/", 1)[-1])
                legacy = bool(data.get("legacy_claim", False))
                data["legacy_claim"] = True
                data["claim_token"] = str(data.get("claim_token") or data.get("token") or "")
                self._handle_pair_request(json.dumps(data))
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
    def _handle_pair_request(self, payload: str):
        try:
            data = json.loads(payload)
        except Exception:
            return
        dev_id = str(data.get("id", ""))[:48]
        token = str(data.get("claim_token") or data.get("token") or "")
        if not dev_id:
            return
        ack = self._pending_acks.get(dev_id)
        if ack:
            ack_payload, expires = ack
            import time

            if time.time() < expires:
                self._publish_ack(dev_id, ack_payload)
                return
        # Not claimed yet: remember the device so the web UI can list it.
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._notify_pair_request(data), self.loop)

    async def _notify_pair_request(self, data: dict):
        dev_id = str(data.get("id", ""))
        if not dev_id:
            return
        self._pending_claims = getattr(self, "_pending_claims", {})
        # Never confuse an already-claimed device with a pending one.
        with SessionLocal() as db:
            if db.get(Device, dev_id):
                return
        self._pending_claims[dev_id] = data
        for cb in list(self._ws_callbacks):
            try:
                await cb({"type": "pair_request", "device": data})
            except Exception:
                pass

    def pending_devices(self) -> list[dict]:
        return list(getattr(self, "_pending_claims", {}).values())

    def _handle_pair_ack(self, dev_id: str, payload: str):
        pass

    def _publish_ack(self, dev_id: str, payload: dict):
        if not self.client:
            return
        self.client.publish(f"{PAIR_ACK_PREFIX}{dev_id}", json.dumps(payload), qos=1, retain=False)

    def send_pair_ack(self, dev_id: str, payload: dict):
        """Send per-device MQTT credentials to a device (called on claim)."""
        import time

        self._pending_acks[dev_id] = (payload, time.time() + 3600)
        getattr(self, "_pending_claims", {}).pop(dev_id, None)
        self._publish_ack(dev_id, payload)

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
        from .db import utcnow

        with SessionLocal() as db:
            dev = db.get(Device, dev_id)
            if not dev:
                return
            dev.online = True
            dev.relay = bool(data.get("relay", False))
            dev.desired = bool(data.get("desired", dev.relay))
            dev.mode = "momentary" if data.get("mode") == "momentary" else "toggle"
            try:
                dev.pulse_ms = int(data.get("pulse_ms", dev.pulse_ms))
            except Exception:
                pass
            if data.get("fw"):
                dev.fw = str(data.get("fw"))[:24]
            dev.last_state_json = json.dumps(data)
            db.commit()
            event = {
                "type": "state",
                "device_id": dev_id,
                "user_id": dev.user_id,
                "online": True,
                "relay": dev.relay,
                "desired": dev.desired,
                "mode": dev.mode,
                "pulse_ms": dev.pulse_ms,
                "source": data.get("source", "device"),
            }
        self._broadcast(event)
        # Discovery is (re)published on every state report so HA always sees
        # the current entity set (the backend admin has homeassistant/# access).
        from .ha import publish_discovery

        publish_discovery(dev_id, dev.name, dev.user_id)

    def _handle_availability(self, dev_id: str, payload: str):
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._notify_availability(dev_id, payload.strip()), self.loop)

    async def _notify_availability(self, dev_id: str, status: str):
        online = status == "online"
        with SessionLocal() as db:
            dev = db.get(Device, dev_id)
            if not dev:
                return
            dev.online = online
            db.commit()
        self._broadcast({"type": "availability", "device_id": dev_id, "online": online})
        from .ha import publish_availability

        publish_availability(dev_id, online)

    # ---------------------------------------------------------------- commands
    def publish_command(self, dev_id: str, payload: dict, qos: int = 1) -> bool:
        if not self.client or not self.connected.is_set():
            return False
        self.client.publish(f"aurora/d/{dev_id}/cmd", json.dumps(payload), qos=qos)
        return True

    # ------------------------------------------------------- backend -> HA
    def publish_discovery(self, dev_id: str, name: str, user_id: int):
        """Publish HA MQTT discovery config for a device (called on pairing)."""
        from .ha import publish_discovery

        publish_discovery(dev_id, name, user_id)

    def remove_discovery(self, dev_id: str):
        from .ha import remove_discovery

        remove_discovery(dev_id)

    def notify_device_changed(self, dev_id: str, reason: str):
        """Tell every connected device of its current config (best effort)."""
        payload = {"action": "config", "reason": reason}
        self.publish_command(dev_id, payload)


bridge = MqttBridge()
