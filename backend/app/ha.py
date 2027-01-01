"""Home Assistant integration helpers (MQTT discovery + registry cleanup).

Discovery is published by this backend (admin MQTT user) as retained messages
under homeassistant/{switch,select,number}/aurora_{id}/config, which Home
Assistant picks up automatically through its built-in MQTT integration. Every
device exposes:
  * a switch entity   (state/command + availability)
  * a select entity   (toggle / momentary mode)
  * a number entity   (momentary pulse length in ms)

The switch state is templated from the retained JSON state published by the
device itself, so HA, the web console and the device all agree.
"""
import asyncio
import json
import logging

from .config import get_settings

log = logging.getLogger("aurora.ha")


def _device_block(dev_id: str, name: str, user_id: int) -> dict:
    return {
        "identifiers": [f"aurora_{dev_id}"],
        "name": name,
        "manufacturer": "AuroraRelay",
        "model": "ESP32-Relay1 (active-low)",
        "sw_version": "1.0.0",
        "configuration_url": get_settings().public_url,
    }


def publish_discovery(dev_id: str, name: str, user_id: int):
    from .mqtt_bridge import bridge

    if not bridge.client or not bridge.connected.is_set():
        return
    prefix = get_settings().ha_discovery_prefix
    dev = _device_block(dev_id, name, user_id)
    # Main switch entity
    switch_cfg = {
        "name": name,
        "unique_id": f"aurora_{dev_id}_relay",
        "state_topic": f"aurora/d/{dev_id}/state",
        "value_template": "{{ 'ON' if value_json.relay else 'OFF' }}",
        "command_topic": f"aurora/d/{dev_id}/cmd",
        "payload_on": json.dumps({"action": "on"}),
        "payload_off": json.dumps({"action": "off"}),
        "state_on": "ON",
        "state_off": "OFF",
        "availability_topic": f"aurora/d/{dev_id}/availability",
        "payload_available": "online",
        "payload_not_available": "offline",
        "optimistic": False,
        "retain": False,
        "device": dev,
        "icon": "mdi:electric-switch",
    }
    bridge.client.publish(f"{prefix}/switch/aurora_{dev_id}/config", json.dumps(switch_cfg), qos=1, retain=True)

    mode_cfg = {
        "name": f"{name} 模式",
        "unique_id": f"aurora_{dev_id}_mode",
        "state_topic": f"aurora/d/{dev_id}/state",
        "value_template": "{{ value_json.mode }}",
        "command_topic": f"aurora/d/{dev_id}/cmd",
        "command_template": '{"action":"mode","mode":"{{ value }}"}',
        "options": ["toggle", "momentary"],
        "availability_topic": f"aurora/d/{dev_id}/availability",
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": dev,
        "icon": "mdi:toggle-switch-variant",
    }
    bridge.client.publish(f"{prefix}/select/aurora_{dev_id}/config", json.dumps(mode_cfg), qos=1, retain=True)

    pulse_cfg = {
        "name": f"{name} 脉冲",
        "unique_id": f"aurora_{dev_id}_pulse",
        "state_topic": f"aurora/d/{dev_id}/state",
        "value_template": "{{ value_json.pulse_ms }}",
        "command_topic": f"aurora/d/{dev_id}/cmd",
        "command_template": '{"action":"pulse_ms","ms":{{ value }}}',
        "min": 100,
        "max": 600000,
        "step": 100,
        "mode": "box",
        "unit_of_measurement": "ms",
        "availability_topic": f"aurora/d/{dev_id}/availability",
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": dev,
        "icon": "mdi:timer-outline",
    }
    bridge.client.publish(f"{prefix}/number/aurora_{dev_id}/config", json.dumps(pulse_cfg), qos=1, retain=True)


def publish_state(dev_id: str, name: str, relay: bool, mode: str, pulse_ms: int, online: bool = True):
    """No-op helper: HA switch state is templated from the retained device state."""
    return


def publish_availability(dev_id: str, online: bool):
    from .mqtt_bridge import bridge

    if not bridge.client:
        return
    # Device availability topic is published by the device itself.
    return


def remove_discovery(dev_id: str):
    """Clear retained discovery configs and state so HA forgets the entity."""
    from .mqtt_bridge import bridge

    if not bridge.client or not bridge.connected.is_set():
        return
    prefix = get_settings().ha_discovery_prefix
    for comp in ("switch", "select", "number"):
        bridge.client.publish(f"{prefix}/{comp}/aurora_{dev_id}/config", "", qos=1, retain=True)
    for suffix in ("state", "availability"):
        bridge.client.publish(f"aurora/d/{dev_id}/{suffix}", "", qos=1, retain=True)


def remove_ha_registry_entities(dev_id: str) -> int:
    """Remove orphaned HA registry entries for a deleted device.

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
