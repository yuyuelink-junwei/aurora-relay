# -*- coding: utf-8 -*-
"""Cross-implementation test: backend encrypt_pair_ack -> firmware-equivalent decrypt.

The firmware side below deliberately mirrors status.cpp handlePairAck() step by
step (no calls into backend decrypt helpers):
  json -> v==1 -> iv hex decode (12 bytes) -> tag base64 decode (16 bytes)
  -> ct base64 decode -> HKDF-SHA256(salt=id, info="aurora-pair-ack-v1", ikm=token)
  -> AES-256-GCM decrypt(aad=id, ct||tag) -> JSON -> nonce match.

Run: python test_bind_ack_compat.py
"""
import base64
import hashlib
import hmac
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from app.binding import encrypt_pair_ack, derive_pair_key, claim_signature  # noqa: E402

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def hkdf_firmware(bind_token: str, device_id: str) -> bytes:
    """Matches bindDeriveKey(): extract HMAC(salt=id, ikm=token), expand info||0x01."""
    ikm = bind_token.encode()
    salt = device_id.encode()
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, b"aurora-pair-ack-v1" + b"\x01", hashlib.sha256).digest()


def hex_decode(s: str):
    if len(s) % 2:
        return None
    try:
        return bytes.fromhex(s)
    except ValueError:
        return None


def firmware_handle_pair_ack(bind_token: str, device_id: str, claim_nonce: str, payload: bytes):
    """Return (ok, stage, info) mirroring firmware logs/steps."""
    try:
        env = json.loads(payload)
    except Exception:
        return False, "bad json", None
    if env.get("v") != 1:
        return False, "missing/unsupported version", None
    if not all(isinstance(env.get(k), str) for k in ("iv", "ct", "tag")):
        return False, "missing envelope field", None
    iv = hex_decode(env["iv"])
    if not iv or len(iv) != 12:
        return False, "iv decode failed", None
    try:
        tag = base64.b64decode(env["tag"], validate=True)
    except Exception:
        return False, "tag base64 decode failed", None
    if len(tag) != 16:
        return False, f"GCM tag length {len(tag)} != 16", None
    try:
        ct = base64.b64decode(env["ct"], validate=True)
    except Exception:
        return False, "ct base64 decode failed", None
    key = hkdf_firmware(bind_token, device_id)
    try:
        pt = AESGCM(key).decrypt(iv, ct + tag, device_id.encode())
    except Exception:
        return False, "AES-256-GCM auth failed", None
    try:
        doc = json.loads(pt)
    except Exception:
        return False, "plaintext bad JSON", None
    if doc.get("nonce") != claim_nonce:
        return False, "nonce mismatch", None
    return True, "ok", doc


def main():
    token = "BindTok-" + base64.urlsafe_b64encode(os.urandom(24)).decode().rstrip("=")
    dev = "esp32-6a6cdda0"
    nonce = os.urandom(16).hex()
    plaintext = {
        "mqtt_user": "dev_" + dev, "mqtt_pass": os.urandom(18).hex(),
        "mqtt_host": "10.0.1.70", "mqtt_port": 1883,
        "topic_prefix": "aurora/d/" + dev, "nonce": nonce,
    }
    env = encrypt_pair_ack(token, dev, plaintext)
    raw = json.dumps(env, separators=(",", ":")).encode()
    print("envelope bytes:", len(raw), "fields:", sorted(env.keys()))
    print("iv hex chars:", len(env["iv"]), "| ct b64 chars:", len(env["ct"]), "| tag b64 chars:", len(env["tag"]))

    # 1) normal backend -> firmware decrypt
    ok, stage, doc = firmware_handle_pair_ack(token, dev, nonce, raw)
    assert ok and doc == plaintext, (ok, stage)
    print("[PASS] backend encrypt -> firmware logic decrypt: credentials match, nonce match")

    # 2) fields/lengths
    assert len(bytes.fromhex(env["iv"])) == 12
    assert len(base64.b64decode(env["tag"])) == 16
    assert len(base64.b64decode(env["ct"])) > 100 and base64.b64encode(base64.b64decode(env["ct"])).decode() == env["ct"]
    print("[PASS] iv 12 bytes (hex 24 chars), tag separate field base64 16 bytes, ct base64 (ciphertext only, tag NOT appended)")

    # 3) exact HKDF key match backend derive_pair_key == firmware RFC5869 style
    assert derive_pair_key(token, dev) == hkdf_firmware(token, dev)
    assert HKDF(algorithm=hashes.SHA256(), length=32, salt=dev.encode(), info=b"aurora-pair-ack-v1").derive(token.encode()) == hkdf_firmware(token, dev)
    print("[PASS] HKDF-SHA256 salt=device id, info=aurora-pair-ack-v1, ikm=bind token => 32-byte key identical")

    # 4) wrong token -> GCM auth failure
    ok, stage, _ = firmware_handle_pair_ack("WrongToken-" + "x" * 24, dev, nonce, raw)
    assert not ok and "AES-256-GCM" in stage, stage
    print("[PASS] wrong token rejected at:", stage)

    # 5) wrong AAD (device id mismatch)
    try:
        AESGCM(hkdf_firmware(token, dev)).decrypt(bytes.fromhex(env["iv"]), base64.b64decode(env["ct"]) + base64.b64decode(env["tag"]), b"esp32-other")
        raise AssertionError("wrong AAD must fail")
    except Exception as e:
        if "must fail" in str(e):
            raise
    print("[PASS] wrong AAD rejected")

    # 6) wrong nonce -> nonce mismatch
    ok, stage, _ = firmware_handle_pair_ack(token, dev, "0" * 32, raw)
    assert not ok and stage == "nonce mismatch", stage
    print("[PASS] valid ciphertext with different claim nonce rejected:", stage)

    # 7) old bug demonstration: tag base64 string is not hex; old firmware hex-decode fails
    bad_hex_chars = [c for c in env["tag"] if c not in "0123456789abcdefABCDEF"]
    assert bad_hex_chars, "sample tag should contain base64 chars outside hex alphabet"
    env_old = dict(env); env_old["tag"] = env["tag"]
    # simulate old hex decode: invalid for base64 tag
    assert hex_decode(env_old["tag"]) is None or len(hex_decode(env_old["tag"])) != 16
    print("[PASS] reproduced old bug: base64 tag hex-decoded -> invalid/length mismatch (envelope invalid)")

    # 8) ct buffer capacity rule: (len(b64)/4+1)*3+4 >= decoded length
    cap = (len(env["ct"]) // 4 + 1) * 3 + 4
    assert cap >= len(base64.b64decode(env["ct"]))
    print("[PASS] ct decode buffer capacity formula sufficient")

    # 9) malformed envelope reasons
    for mut, expect in [({"v": 2}, "version"), ({}, "missing envelope field")]:
        e = dict(env); e.pop("iv", None) if not mut else None; e.update(mut)
        ok, stage, _ = firmware_handle_pair_ack(token, dev, nonce, json.dumps(e).encode())
        assert not ok
    print("[PASS] malformed envelope field/version paths return failure reasons")

    # 10) 20 random runs
    for _ in range(20):
        n = os.urandom(16).hex()
        p = dict(plaintext); p["nonce"] = n; p["mqtt_pass"] = os.urandom(18).hex()
        e = encrypt_pair_ack(token, dev, p); r = json.dumps(e, separators=(",", ":")).encode()
        ok, stage, d = firmware_handle_pair_ack(token, dev, n, r)
        assert ok and d == p, stage
    print("[PASS] 20 random round trips")


if __name__ == "__main__":
    main()
