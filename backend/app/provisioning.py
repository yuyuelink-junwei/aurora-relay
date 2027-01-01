"""Pairing helpers (shared by the HTTP API and the MQTT bridge)."""
import os

from . import broker
from .config import get_settings


def create_device_credentials(device_id: str) -> tuple[str, str]:
    """Generate and install per-device MQTT credentials on the broker."""
    mqtt_user = f"dev_{device_id}"
    mqtt_pass = os.urandom(18).hex()
    try:
        broker.add_mqtt_user(mqtt_user, mqtt_pass)
        broker.sync_acl()
    except Exception:
        pass
    return mqtt_user, mqtt_pass


def pair_ack_payload(device_id: str, mqtt_user: str, mqtt_pass: str) -> dict:
    conf = get_settings()
    return {
        "mqtt_host": conf.mqtt_host,
        "mqtt_port": conf.mqtt_port,
        "mqtt_user": mqtt_user,
        "mqtt_pass": mqtt_pass,
        "topic_prefix": f"aurora/d/{device_id}",
        "ha_prefix": conf.ha_discovery_prefix,
    }
