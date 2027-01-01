"""Account binding / secure pairing crypto helpers (Step B).

- 256-bit random account binding tokens (secrets.token_urlsafe(32) -> 43 chars);
  stored encrypted at rest in users.bind_token_enc with a key derived from
  AURORA_JWT_SECRET (Fernet-like: AES-128-CBC via ``cryptography.fernet``).
  The API only ever returns the token to the authenticated owner.
- Claim signature:  sig = HMAC-SHA256(bind_token, "id|owner|nonce") hex lowercase.
- Pair-ack encryption: AES-256-GCM with key = HKDF-SHA256(ikm=bind_token, salt=id,
  info=b"aurora-pair-ack-v1"), 12-byte random IV, AAD=id (UTF-8).
  Ciphertext is delivered as {"v":1,"iv":hex,"ct":b64,"tag":b64}; plaintext is
  JSON {"mqtt_user","mqtt_pass","mqtt_host","mqtt_port","topic_prefix","nonce"}.
"""
import base64
import hashlib
import hmac
import os
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

from .config import get_settings


def new_bind_token() -> str:
    """256-bit random binding token, URL-safe, 43 characters."""
    return secrets.token_urlsafe(32)


def _enc_key() -> bytes:
    secret = get_settings().jwt_secret or "aurora-dev-secret"
    dk = hashlib.sha256(b"aurora-bind-token-key-v1|" + secret.encode()).digest()
    return base64.urlsafe_b64encode(dk)


def encrypt_token(token: str) -> str:
    if not token:
        return ""
    return Fernet(_enc_key()).encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_token(enc: str) -> str:
    if not enc:
        return ""
    try:
        return Fernet(_enc_key()).decrypt(enc.encode("ascii")).decode("utf-8")
    except InvalidToken:
        return ""


def claim_signature(bind_token: str, device_id: str, owner: str, nonce: str) -> str:
    msg = f"{device_id}|{owner}|{nonce}".encode("utf-8")
    return hmac.new(bind_token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_claim_signature(bind_token: str, device_id: str, owner: str, nonce: str, sig: str) -> bool:
    if not (bind_token and device_id and owner and nonce and sig):
        return False
    expect = claim_signature(bind_token, device_id, owner, nonce)
    return hmac.compare_digest(expect, sig.strip().lower())


def derive_pair_key(bind_token: str, device_id: str) -> bytes:
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=device_id.encode("utf-8"),
                info=b"aurora-pair-ack-v1")
    return hkdf.derive(bind_token.encode("utf-8"))


def make_claim_nonce() -> str:
    return secrets.token_hex(16)  # 32 hex chars


def encrypt_pair_ack(bind_token: str, device_id: str, plaintext: dict) -> dict:
    """Encrypt the pair-ack payload for one device/claim nonce."""
    import json

    key = derive_pair_key(bind_token, device_id)
    iv = os.urandom(12)
    aes = AESGCM(key)
    ct = aes.encrypt(iv, json.dumps(plaintext, separators=(",", ":")).encode("utf-8"), device_id.encode("utf-8"))
    # AESGCM returns ciphertext||tag (16 bytes)
    body, tag = ct[:-16], ct[-16:]
    return {"v": 1, "iv": iv.hex(), "ct": base64.b64encode(body).decode("ascii"),
            "tag": base64.b64encode(tag).decode("ascii")}


def decrypt_pair_ack(bind_token: str, device_id: str, envelope: dict) -> dict | None:
    """Device-side reference decryptor (used by simulator/tests)."""
    try:
        key = derive_pair_key(bind_token, device_id)
        iv = bytes.fromhex(envelope["iv"])
        body = base64.b64decode(envelope["ct"])
        tag = base64.b64decode(envelope["tag"])
        pt = AESGCM(key).decrypt(iv, body + tag, device_id.encode("utf-8"))
        return __import__("json").loads(pt.decode("utf-8"))
    except Exception:
        return None
