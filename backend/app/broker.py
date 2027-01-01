"""Mosquitto credential / ACL file management (runs on the broker host).

Files managed in /etc/aurora (paths configurable):
  * passwd  - user:hash lines (PBKDF2-SHA512, same format as mosquitto_passwd)
  * aclfile - ACLs; Mosquitto reloads passwords and ACLs on SIGHUP.

The broker is configured with ``allow_anonymous true`` but the anonymous
account is locked down by ACL to the bootstrap pairing topics only. The bridge
account (``backend``) is an administrator for aurora/# and homeassistant/#.
Each claimed device gets its own ``dev_<id>`` account restricted to its own
topics; unclaimed devices cannot read any command topic.
"""
import base64
import hashlib
import os
import signal
import subprocess
import tempfile

from .config import get_settings

_PBKDF2_ITERATIONS = 101


def pbkdf2_hash(password: str, iterations: int = _PBKDF2_ITERATIONS) -> str:
    # Mosquitto 2.x $7$ format: PBKDF2-HMAC-SHA512 with a 12-byte random salt and
    # a 64-byte derived key, both encoded as base64 (NOT hex).
    salt = os.urandom(12)
    dk = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, iterations)
    return f"$7${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def _atomic_write(path: str, text: str, mode: int = 0o640):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".aurora_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        try:
            os.chown(tmp, 105, 106)  # mosquitto:mosquitto (Debian/Ubuntu)
        except Exception:
            pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _read_passwd() -> list[str]:
    path = get_settings().broker_passwd_file
    if not os.path.exists(path):
        return []
    return open(path, encoding="utf-8").read().splitlines()


def add_mqtt_user(username: str, password: str):
    entry = f"{username}:{pbkdf2_hash(password)}"
    out, replaced = [], False
    for ln in _read_passwd():
        if ln.startswith(username + ":"):
            if not replaced:
                out.append(entry)
                replaced = True
        else:
            out.append(ln)
    if not replaced:
        out.append(entry)
    _atomic_write(get_settings().broker_passwd_file, "\n".join(out) + "\n")
    reload_broker()


def remove_mqtt_user(username: str):
    lines = [ln for ln in _read_passwd() if not ln.startswith(username + ":")]
    _atomic_write(get_settings().broker_passwd_file, "\n".join(lines) + ("\n" if lines else ""))
    reload_broker()


def reload_broker():
    try:
        pids = subprocess.run(["pgrep", "-x", "mosquitto"], capture_output=True, text=True, timeout=5).stdout.split()
        for pid in pids:
            os.kill(int(pid), signal.SIGHUP)
    except Exception:
        pass


def sync_acl():
    """Regenerate the ACL file from the database (Step B: no anonymous access).

    Accounts:
      provision  - dedicated provisioning account: write aurora/pair/#, read aurora/pair-ack/#
      backend    - bridge/admin: readwrite aurora/# + homeassistant/#
      dev_<id>   - per-device: read/write only its own aurora/d/<id>/# subtree
    """
    from sqlalchemy import select
    from .db import Device, SessionLocal

    conf = get_settings()
    with SessionLocal() as db:
        devices = db.scalars(select(Device)).all()

    prov_user = conf.mqtt_prov_user
    lines = [
        "# Managed by AuroraRelay/KernoQ backend - do not edit by hand",
        "# Step B: anonymous access is DISABLED (allow_anonymous false in aurora.conf).",
        "",
        "# Provisioning account: pairing topics only (signed claims; no device data).",
        f"user {prov_user}",
        "topic write aurora/pair/#",
        "topic read aurora/pair-ack/#",
        "",
        "# Backend bridge (admin).",
        f"user {conf.mqtt_admin_user}",
        "topic readwrite aurora/#",
        "topic readwrite homeassistant/#",
        "",
    ]
    for d in devices:
        lines += [
            f"user {d.mqtt_user}",
            f"topic readwrite aurora/d/{d.id}/#",
            "",
        ]
    _atomic_write(conf.broker_acl_file, "\n".join(lines))
    reload_broker()
