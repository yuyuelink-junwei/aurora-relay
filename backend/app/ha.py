"""Home Assistant integration helpers (MQTT discovery + registry cleanup).

Multi-channel discovery (Step A): every channel publishes three retained
configs under homeassistant/{switch,select,number}/aurora_{id}_ch{n}/config:

  * switch  : relay state/command for channel n   (unique_id aurora_{id}_relay_{n})
  * select  : mode toggle/momentary                (unique_id aurora_{id}_mode_{n})
  * number  : momentary pulse width in ms          (unique_id aurora_{id}_pulse_{n})

All entities of one device share the same `device` block (identifiers
[aurora_{id}]) so Home Assistant groups them under a single device.

The old single-channel discovery topics
homeassistant/{switch,select,number}/aurora_{id}/config are cleared when the
first multi-channel discovery is published and on device deletion.
"""
import asyncio
import json
import logging

from .config import get_settings

log = logging.getLogger("aurora.ha")

MAX_CHANNELS_CLEANUP = 16   # upper bound when clearing per-channel discovery on delete


def _device_block(dev_id: str, name: str, fw: str = "1.1.0") -> dict:
    return {
        "identifiers": [f"aurora_{dev_id}"],
        "name": name,
        "manufacturer": "AuroraRelay / KernoQ",
        "model": "ESP32 Multi-Relay (4-ch, active-low)",
        "sw_version": fw or "1.1.0",
        "configuration_url": get_settings().public_url,
    }


def _clean_legacy(dev_id: str):
    """Clear the old single-channel discovery topics (and their retained payloads)."""
    from .mqtt_bridge import bridge

    prefix = get_settings().ha_discovery_prefix
    for comp in ("switch", "select", "number"):
        bridge.client.publish(f"{prefix}/{comp}/aurora_{dev_id}/config", "", qos=1, retain=True)


def publish_discovery(dev_id: str, name: str, user_id: int, channel_names: dict | None = None, channel_count: int | None = None, fw: str | None = None):
    from .mqtt_bridge import bridge

    if not bridge.client or not bridge.connected.is_set():
        return
    prefix = get_settings().ha_discovery_prefix
    names = channel_names or {}
    count = int(channel_count or 1)
    if count < 1:
        count = 1
    dev = _device_block(dev_id, name, fw or "1.1.0")
    state_topic = f"aurora/d/{dev_id}/state"
    command_topic = f"aurora/d/{dev_id}/cmd"
    avail_topic = f"aurora/d/{dev_id}/availability"

    # Remove legacy single-channel discovery topics once, so HA drops the old
    # switch.aurora_{id} / select / number entities.
    _clean_legacy(dev_id)

    for ch in range(1, count + 1):
        label = names.get(str(ch), "") or f"通道{ch}"
        ch_name = f"{name} {label}"
        base_id = f"aurora_{dev_id}_ch{ch}"
        # Multi-channel state (channels[]) is the primary format; legacy single-channel
        # firmware (no channels[]) falls back to top-level relay/mode/pulse_ms for ch1.
        lst = (f"{{% if value_json.channels is defined and value_json.channels %}}"
               f"{{% set c = value_json.channels | selectattr('ch','equalto',{ch}) | first %}}")
        lst_else = (f"{{% else %}}{{% set c = {{'relay': value_json.relay, 'mode': value_json.mode, 'pulse_ms': value_json.pulse_ms}} %}}{{% endif %}}")

        switch_cfg = {
            "name": ch_name,
            "unique_id": f"aurora_{dev_id}_relay_{ch}",
            "state_topic": state_topic,
            "value_template": lst + "{{ 'ON' if c.relay else 'OFF' }}" + lst_else,
            "command_topic": command_topic,
            "payload_on": json.dumps({"action": "on", "ch": ch}),
            "payload_off": json.dumps({"action": "off", "ch": ch}),
            "state_on": "ON",
            "state_off": "OFF",
            "availability_topic": avail_topic,
            "payload_available": "online",
            "payload_not_available": "offline",
            "optimistic": False,
            "retain": False,
            "device": dev,
            "icon": "mdi:electric-switch",
        }
        bridge.client.publish(f"{prefix}/switch/{base_id}/config", json.dumps(switch_cfg), qos=1, retain=True)

        mode_cfg = {
            "name": f"{ch_name} 模式",
            "unique_id": f"aurora_{dev_id}_mode_{ch}",
            "state_topic": state_topic,
            "value_template": lst + "{{ c.mode }}" + lst_else,
            "command_topic": command_topic,
            "command_template": '{"action":"mode","ch":%d,"mode":"{{ value }}"}' % ch,
            "options": ["toggle", "momentary"],
            "availability_topic": avail_topic,
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": dev,
            "icon": "mdi:toggle-switch-variant",
        }
        bridge.client.publish(f"{prefix}/select/{base_id}/config", json.dumps(mode_cfg), qos=1, retain=True)

        pulse_cfg = {
            "name": f"{ch_name} 脉冲",
            "unique_id": f"aurora_{dev_id}_pulse_{ch}",
            "state_topic": state_topic,
            "value_template": lst + "{{ c.pulse_ms }}" + lst_else,
            "command_topic": command_topic,
            "command_template": '{"action":"pulse_ms","ch":%d,"ms":{{ value }}}' % ch,
            "min": 100,
            "max": 600000,
            "step": 100,
            "mode": "box",
            "unit_of_measurement": "ms",
            "availability_topic": avail_topic,
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": dev,
            "icon": "mdi:timer-outline",
        }
        bridge.client.publish(f"{prefix}/number/{base_id}/config", json.dumps(pulse_cfg), qos=1, retain=True)


def publish_state(dev_id: str, name: str, relay: bool, mode: str, pulse_ms: int, online: bool = True):
    """No-op helper: HA entities are templated from the retained device state."""
    return


def publish_availability(dev_id: str, online: bool):
    from .mqtt_bridge import bridge

    if not bridge.client:
        return
    # Device availability topic is published by the device itself.
    return


def remove_discovery(dev_id: str, channel_count: int | None = None):
    """Clear retained discovery configs (all channels + legacy single-ch) and state."""
    from .mqtt_bridge import bridge

    if not bridge.client or not bridge.connected.is_set():
        return
    prefix = get_settings().ha_discovery_prefix
    n = max(MAX_CHANNELS_CLEANUP, int(channel_count or 0))
    for comp in ("switch", "select", "number"):
        for ch in range(1, n + 1):
            bridge.client.publish(f"{prefix}/{comp}/aurora_{dev_id}_ch{ch}/config", "", qos=1, retain=True)
    # Legacy single-channel discovery topics
    _clean_legacy(dev_id)
    for suffix in ("state", "availability"):
        bridge.client.publish(f"aurora/d/{dev_id}/{suffix}", "", qos=1, retain=True)


def remove_ha_registry_entities(dev_id: str) -> int:
    """Remove orphaned HA registry entries created by this backend for ``dev_id``.

    Home Assistant keeps registry entries whose discovery config vanished while
    the entity was unavailable. When AURORA_HA_TOKEN (admin token) is set we
    remove exactly the entities/devices created by this backend for ``dev_id``.
    """
    conf = get_settings()
    if not conf.ha_token:
        return 0

    async def _run() -> int:
        try:
            import websockets
        except Exception:
            return 0
        url = conf.ha_url.rstrip("/").replace("http://", "ws://").replace("https://", "wss://") + "/api/websocket"
        removed = 0
        try:
            async with websockets.connect(url, open_timeout=5, close_timeout=2) as ws:
                hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if hello.get("type") != "auth_required":
                    return 0
                await ws.send(json.dumps({"type": "auth", "access_token": conf.ha_token}))
                auth = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if auth.get("type") != "auth_ok":
                    return 0
                msg_id = 0

                async def send(msg: dict):
                    nonlocal msg_id
                    msg_id += 1
                    await ws.send(json.dumps({"id": msg_id, **msg}))
                    while True:
                        reply = json.loads(await asyncio.wait_for(ws.recv(), 10))
                        if reply.get("id") == msg_id:
                            return reply

                entities = (await send({"type": "config/entity_registry/list"})).get("result") or []
                for e in entities:
                    uid = str(e.get("unique_id", ""))
                    # legacy: aurora_{id}_relay|mode|pulse ; multi: aurora_{id}_relay_1 ...
                    if uid.startswith(f"aurora_{dev_id}_"):
                        r = await send({"type": "config/entity_registry/remove", "entity_id": e["entity_id"]})
                        if r.get("success"):
                            removed += 1
                devices = (await send({"type": "config/device_registry/list"})).get("result") or []
                for d in devices:
                    ids = [str(i[1]) for i in (d.get("identifiers") or []) if len(i) > 1]
                    if f"aurora_{dev_id}" in ids:
                        await send({"type": "config/device_registry/remove", "device_id": d["id"]})
        except Exception:
            pass
        return removed

    try:
        return asyncio.run(_run())
    except Exception:
        return 0
