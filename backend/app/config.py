import os
from functools import lru_cache

from pydantic import BaseModel, ConfigDict


class Settings(BaseModel):
    # Read every AURORA_* environment variable (e.g. AURORA_JWT_SECRET).
    model_config = ConfigDict(env_prefix="AURORA_", extra="ignore")

    app_name: str = "AuroraRelay Cloud"
    data_dir: str = "data"
    jwt_secret: str = ""
    jwt_expire_hours: int = 72
    public_url: str = "http://10.0.1.70:8000"

    # MQTT broker (Mosquitto) where devices and the backend connect.
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_admin_user: str = "backend"
    # Step B dedicated provisioning account (pairing topics only)
    mqtt_prov_user: str = "provision"
    mqtt_prov_pass: str = ""
    mqtt_admin_pass: str = ""
    # Broker control socket used to trigger SIGHUP (reload) after ACL changes.
    broker_conf_dir: str = "/etc/mosquitto/conf.d"
    broker_passwd_file: str = "/etc/aurora/passwd"
    broker_acl_file: str = "/etc/aurora/acl"
    pair_request_topic: str = "aurora/pair-request"
    pair_ack_topic: str = "aurora/pair-ack/#"

    ha_url: str = "http://127.0.0.1:8123"
    ha_token: str = ""
    ha_discovery_prefix: str = "homeassistant"

    # Pairing
    pairing_max_attempts: int = 20
    pairing_ttl_seconds: int = 900
    # Step B: open registration is disabled by default (set AURORA_ALLOW_REGISTRATION=true to re-enable)
    allow_registration: bool = False
    bind_owner_default: str = "kernoq"
    nonce_ttl_seconds: int = 300


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    for field in Settings.model_fields:
        key = "AURORA_" + field.upper()
        val = os.environ.get(key)
        if val is None:
            continue
        typ = Settings.model_fields[field].annotation
        try:
            if typ is int:
                setattr(s, field, int(val))
            elif typ is bool:
                setattr(s, field, str(val).strip().lower() in ("1", "true", "yes", "on"))
            else:
                setattr(s, field, val)
        except ValueError:
            pass
    return s
