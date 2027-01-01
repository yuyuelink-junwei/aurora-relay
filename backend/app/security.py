import hashlib
import hmac
import os
from datetime import datetime, timedelta, timezone

import jwt

from .config import get_settings

_ITER = 120_000


def _secret_file() -> str:
    s = get_settings().jwt_secret
    if s:
        return s
    # Persist a generated secret so tokens survive restarts.
    p = os.path.join(get_settings().data_dir, "jwt_secret.txt")
    if os.path.exists(p):
        return open(p, encoding="utf-8").read().strip()
    s = os.urandom(32).hex()
    os.makedirs(get_settings().data_dir, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(s)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return s


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITER)
    return f"pbkdf2_sha256${_ITER}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iters, salt_hex, hash_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def create_access_token(user_id: int, username: str, hours: int | None = None) -> str:
    s = get_settings()
    exp = datetime.now(timezone.utc) + timedelta(hours=hours or s.jwt_expire_hours)
    payload = {"sub": str(user_id), "username": username, "exp": exp, "iat": datetime.now(timezone.utc)}
    return jwt.encode(payload, _secret_file(), algorithm="HS256")


def decode_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, _secret_file(), algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
