#!/usr/bin/env python3
"""KernoQ/AuroraRelay multi-channel device simulator (protocol-identical to the ESP32 firmware).

Simulates 4 channels (or --channels N) with the same pairing/bootstrap flow,
per-device MQTT credentials, retained multi-channel state and NVS-like
persistence in a JSON file. Use it for end-to-end tests without hardware.

Pairing: publishes {"id","token","fw","name","mac","ip","channel_count"} on
aurora/pair/{id} (same legacy bootstrap topic as the Step A firmware; anonymous
access works until Step B switches MQTT to non-anonymous pairing accounts).
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import signal
import sys
import threading
import time
import urllib.request

import paho.mqtt.client as mqtt

STATE = {
    "channels": [],
    "paired": False,
    "mqtt_user": "",
    "mqtt_pass": "",
    "topic_prefix": "",
    "claim_token": "",
    "schedules": [],      # [{ch,id,enabled,time,state,days:[...]}]
    "tz": "CST-8",
    "ntp": "ntp.aliyun.com",
}


def load_state(path, count):
    if path and os.path.exists(path):
        try:
            STATE.update(json.load(open(path, encoding="utf-8")))
        except Exception:
            pass
    if not STATE.get("channels"):
        STATE["channels"] = [
            {"ch": i, "relay": False, "desired": False, "mode": "toggle", "pulse_ms": 1000}
            for i in range(1, count + 1)
        ]


def _derive_key(bind_token: str, device_id: str) -> bytes:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives import hashes
    except Exception:
        return b""
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=device_id.encode(), info=b"aurora-pair-ack-v1").derive(bind_token.encode())

def decrypt_pair_ack(bind_token: str, device_id: str, env: dict):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key = _derive_key(bind_token, device_id)
        if not key:
            return None
        iv = bytes.fromhex(env["iv"]); ct = base64.b64decode(env["ct"]); tag = base64.b64decode(env["tag"])
        pt = AESGCM(key).decrypt(iv, ct + tag, device_id.encode())
        return json.loads(pt.decode())
    except Exception:
        return None

def next_run(entry: dict):
    """Next local-time epoch seconds for a schedule entry (0 if disabled/invalid)."""
    if not entry.get("enabled", True):
        return 0
    try:
        hh, mm = [int(x) for x in str(entry.get("time", "00:00")).split(":")]
    except Exception:
        return 0
    days = [int(d) for d in (entry.get("days") or []) if 0 <= int(d) <= 6]
    now = time.time()
    for add in range(0, 8):
        lt = time.localtime(now + add * 86400)
        cand = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + add, hh, mm, 0, 0, 0, -1))
        if cand <= now + 1:
            continue
        wd = (time.localtime(cand).tm_wday + 1) % 7   # python Mon=0 -> Sun=0 style
        if days and wd not in days:
            continue
        return int(cand)
    return 0

def save_state(path):
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(STATE, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


class Sim:
    def __init__(self, args):
        self.args = args
        self.id = args.device_id
        self.token = args.claim_token or STATE.get("claim_token") or ""
        self.bind_owner = getattr(args, "owner", "") or "kernoq"
        self.bind_token = getattr(args, "bind_token", "") or ""
        self.prov_user = getattr(args, "prov_user", "provision") or "provision"
        self.prov_pass = getattr(args, "prov_pass", "") or ""
        self.claim_nonce = getattr(args, "nonce", "") or ""
        self.claim_sig = getattr(args, "sig", "") or ""
        self.client = None
        self.timers = {}
        self.cd = {}
        self.lock = threading.Lock()
        self.running = True
        self.connected = threading.Event()

    def log(self, msg):
        print(f"[sim {self.id}] {msg}", flush=True)

    # --------------------------------------------------------------- channels
    def chs(self):
        return STATE["channels"]

    def get(self, ch):
        for c in self.chs():
            if c["ch"] == ch:
                return c
        return None

    def valid(self, ch):
        return 1 <= ch <= len(self.chs())

    # ------------------------------------------------------------------ MQTT
    def state_topic(self): return f"aurora/d/{self.id}/state"
    def avail_topic(self): return f"aurora/d/{self.id}/availability"
    def cmd_topic(self): return f"aurora/d/{self.id}/cmd"
    def pair_topic(self): return f"aurora/pair/{self.id}"
    def ack_topic(self): return f"aurora/pair-ack/{self.id}"

    def build_client(self):
        c = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"aurora-sim-{self.id}",
            protocol=mqtt.MQTTv311,
            clean_session=True,
        )
        if STATE["paired"] and STATE["mqtt_user"] and STATE["mqtt_pass"]:
            c.username_pw_set(STATE["mqtt_user"], STATE["mqtt_pass"])
        elif self.prov_pass:
            c.username_pw_set(self.prov_user, self.prov_pass)
        if STATE["paired"] and STATE["mqtt_user"] and STATE["mqtt_pass"]:
            c.will_set(self.avail_topic(), "offline", qos=1, retain=True)
        c.on_connect = self.on_connect
        c.on_disconnect = self.on_disconnect
        c.on_message = self.on_message
        return c

    def connect(self):
        self.client = self.build_client()
        try:
            self.client.connect(self.args.broker, self.args.port, keepalive=15)
            self.client.loop_start()
            return self.connected.wait(6)
        except Exception as e:
            self.log(f"MQTT connect failed: {e}")
            return False

    def on_connect(self, client, userdata, flags, rc, props=None):
        self.log(f"MQTT connected rc={rc} user={STATE['mqtt_user'] or '(anonymous)'}")
        self.connected.set()
        client.subscribe(self.ack_topic(), qos=1)
        if STATE["paired"] and STATE["mqtt_user"]:
            client.subscribe(self.cmd_topic(), qos=1)
            self.publish_state("boot")
        else:
            self.publish_claim()

    def on_disconnect(self, client, userdata, flags, rc, props=None):
        self.connected.clear()
        self.log(f"MQTT disconnected rc={rc}")

    def publish_claim(self):
        if not self.connected.is_set():
            return
        payload = self.claim_payload()
        self.client.publish(self.pair_topic(), json.dumps(payload), qos=1)
        self.log(f"claim published: owner={payload.get('owner')} nonce={payload.get('nonce')} sig={payload.get('sig')}")

    def claim_payload(self):
        nonce = self.claim_nonce or os.urandom(16).hex()
        self.claim_nonce = nonce
        if self.bind_token:
            sig = hmac.new(self.bind_token.encode(), f"{self.id}|{self.bind_owner}|{nonce}".encode(), hashlib.sha256).hexdigest()
        else:
            sig = self.claim_sig
        return {
            "id": self.id, "owner": self.bind_owner, "nonce": nonce, "sig": sig,
            "fw": "1.1.0", "name": self.args.name, "mac": "aa:bb:cc:dd:ee:ff", "ip": "127.0.0.1",
            "channel_count": len(self.chs()),
        }

    def publish_state(self, source):
        payload = {
            "id": self.id, "online": True, "channel_count": len(self.chs()),
            "channels": [{"ch": c["ch"], "relay": bool(c["relay"]), "desired": bool(c["desired"]),
                          "mode": c["mode"], "pulse_ms": int(c["pulse_ms"])} for c in self.chs()],
            "source": source, "fw": "1.2.0", "ip": "127.0.0.1", "rssi": -50, "active_low": False, "uptime": 1,
            "heartbeat": True,
            "time_synced": True, "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "tz": STATE.get("tz", "CST-8"), "ntp": STATE.get("ntp", "ntp.aliyun.com"),
            "schedules": [dict(x, next=next_run(x)) for x in STATE.get("schedules", [])],
            "countdowns": [{"ch": ch, "remaining": max(0, int(round(v["until"] - time.time()))), "state": v["state"]} for ch, v in self.cd.items()],
        }
        first = self.chs()[0]
        payload.update({"relay": bool(first["relay"]), "desired": bool(first["desired"]),
                        "mode": first["mode"], "pulse_ms": int(first["pulse_ms"])})
        self.client.publish(self.state_topic(), json.dumps(payload), qos=1, retain=True)
        self.client.publish(self.avail_topic(), "online", qos=1, retain=True)

    def on_message(self, client, userdata, msg):
        topic = msg.topic
        try:
            data = json.loads(msg.payload.decode() or "{}")
        except Exception:
            data = {}
        if topic == self.ack_topic():
            pt = None
            if self.bind_token and data.get("iv") and data.get("ct") and data.get("tag"):
                pt = decrypt_pair_ack(self.bind_token, self.id, data)
                if pt is None:
                    self.log("pair ack decrypt FAILED (wrong token/second claim replay?)"); return
                if pt.get("nonce") != self.claim_nonce:
                    self.log("pair ack nonce mismatch -> dropped"); return
            elif data.get("mqtt_user") and data.get("mqtt_pass") and not data.get("iv"):
                self.log("legacy plaintext ack received (unencrypted)"); pt = data
            if pt:
                STATE.update({"paired": True, "mqtt_user": pt["mqtt_user"], "mqtt_pass": pt["mqtt_pass"],
                              "topic_prefix": pt.get("topic_prefix", f"aurora/d/{self.id}")})
                save_state(self.args.state_file)
                self.log(f"pair ack decrypted OK nonce match; user={pt['mqtt_user']}")
                threading.Thread(target=self.reconnect_as_device, daemon=True).start()
            return
        if topic == self.cmd_topic():
            self.handle_command(data)

    def reconnect_as_device(self):
        time.sleep(0.2)
        try:
            self.client.disconnect(); self.client.loop_stop()
        except Exception:
            pass
        self.client = self.build_client()
        try:
            self.client.connect(self.args.broker, self.args.port, keepalive=15)
            self.client.loop_start()
        except Exception as e:
            self.log(f"reconnect failed: {e}")

    # --------------------------------------------------------------- relay
    def set_relay(self, ch, on, source="mqtt", persist=True):
        with self.lock:
            c = self.get(ch)
            if not c:
                self.log(f"invalid ch {ch} ignored"); return
            c["relay"] = bool(on)
            if persist:
                c["desired"] = bool(on)
            if c.get("mode") == "toggle" or not on:
                t = self.timers.pop(ch, None)
                if t:
                    t.cancel()
            save_state(self.args.state_file)
        self.publish_state(source)
        self.log(f"ch{ch} relay={c['relay']} desired={c['desired']} mode={c['mode']} source={source}")

    def pulse(self, ch, ms=None, source="mqtt"):
        with self.lock:
            c = self.get(ch)
            if not c:
                self.log(f"invalid ch {ch} ignored"); return
            length = c["pulse_ms"] if ms is None else ms
            old = self.timers.pop(ch, None)
            if old:
                old.cancel()
            c["relay"] = True
            self.timers[ch] = threading.Timer(max(0.1, length / 1000.0), self._pulse_done, args=(ch,))
            self.timers[ch].daemon = True
            self.timers[ch].start()
        self.publish_state(source)
        self.log(f"ch{ch} PULSE {length}ms (relay=True temporarily)")

    def _pulse_done(self, ch):
        with self.lock:
            c = self.get(ch)
            if c:
                c["relay"] = False
                c["desired"] = False
            self.timers.pop(ch, None)
        save_state(self.args.state_file)
        self.publish_state("timer")
        self.log(f"ch{ch} pulse finished -> OFF")

    def handle_command(self, data):
        action = data.get("action", "")
        ch = data.get("ch", 1)
        try:
            ch = int(ch)
        except Exception:
            self.log(f"invalid ch {ch!r} ignored"); return
        if not self.valid(ch):
            self.log(f"invalid ch {ch} ignored (valid 1..{len(self.chs())})"); return
        c = self.get(ch)
        self.log(f"cmd {data}")
        if action == "on":
            if c["mode"] == "momentary": self.pulse(ch)
            else: self.set_relay(ch, True)
        elif action == "off":
            self.set_relay(ch, False)
        elif action == "toggle":
            if c["mode"] == "momentary": self.pulse(ch)
            else: self.set_relay(ch, not c["relay"])
        elif action == "pulse":
            self.pulse(ch, ms=data.get("ms"))
        elif action == "mode":
            with self.lock:
                c["mode"] = "momentary" if data.get("mode") == "momentary" else "toggle"
            save_state(self.args.state_file); self.publish_state("mqtt")
        elif action == "pulse_ms":
            with self.lock:
                c["pulse_ms"] = max(100, min(600000, int(data.get("ms", c["pulse_ms"]))))
            save_state(self.args.state_file); self.publish_state("mqtt")
        elif action == "config":
            with self.lock:
                if data.get("mode") in ("toggle", "momentary"): c["mode"] = data["mode"]
                if data.get("pulse_ms"): c["pulse_ms"] = max(100, min(600000, int(data["pulse_ms"])))
            save_state(self.args.state_file); self.publish_state("mqtt")
        elif action == "announce":
            self.publish_state("announce")
        elif action == "schedule_set":
            sid = str(data.get("sched_id") or "").strip()
            if not data.get("time") and sid:
                for x in STATE["schedules"]:
                    if x["ch"] == ch and str(x["id"]) == sid:
                        x["enabled"] = bool(data.get("enabled", x.get("enabled", True)))
                        save_state(self.args.state_file); self.publish_state("schedule_enable"); return
                self.log("schedule enable rejected: unknown id"); return
            if not sid: sid = str(len([x for x in STATE["schedules"] if x["ch"]==ch]) + 1)
            t = data.get("time", "00:00")
            entry = {"ch": ch, "id": int(sid), "enabled": bool(data.get("enabled", True)), "time": t,
                     "state": bool(data.get("state", False)), "days": data.get("days", [])}
            if len([x for x in STATE["schedules"] if x["ch"]==ch and x["id"]==entry["id"]]) == 0 and len([x for x in STATE["schedules"] if x["ch"]==ch]) >= 8:
                self.log("schedule_set rejected: channel full"); return
            STATE["schedules"] = [x for x in STATE["schedules"] if not (x["ch"]==ch and x["id"]==entry["id"])] + [entry]
            save_state(self.args.state_file); self.publish_state("schedule_set")
        elif action == "schedule_delete":
            sid = int(data.get("sched_id") or 0)
            STATE["schedules"] = [x for x in STATE["schedules"] if not (x["ch"]==ch and x["id"]==sid)]
            save_state(self.args.state_file); self.publish_state("schedule_delete")
        elif action == "countdown":
            secs = int(data.get("delay") or (int(data.get("minutes") or 0)*60))
            st = bool(data.get("state", True))
            if secs < 1: self.log("countdown rejected"); return
            old = self.timers.pop(f"cd{ch}", None)
            if old: old.cancel()
            self.cd[ch] = {"until": time.time() + secs, "state": st}
            def fire(ch=ch, st=st):
                self.timers.pop(f"cd{ch}", None)
                self.cd.pop(ch, None)
                with self.lock:
                    c = self.get(ch)
                    if c: c["relay"] = bool(st); c["desired"] = bool(st)
                save_state(self.args.state_file)
                self.set_relay(ch, st, source="countdown")
            tm = threading.Timer(secs, fire); tm.daemon = True; self.timers[f"cd{ch}"] = tm; tm.start()
            self.publish_state("countdown_start")
        else:
            self.log(f"unknown action {action}")

    # ---------------------------------------------------------------- run
    def run(self):
        self.log(f"starting: id={self.id} owner={self.bind_owner} bound={'yes' if self.bind_token else 'no'}")
        self.connect()
        last_claim = 0
        while self.running:
            if not self.connected.is_set():
                time.sleep(1); self.connect()
            if not STATE["paired"] and time.time() - last_claim > 10:
                last_claim = time.time(); self.publish_claim()
            if STATE["paired"] and self.connected.is_set() and time.time() - last_claim > 12:
                last_claim = time.time()
                if self.client:
                    self.client.publish(self.avail_topic(), "online", qos=1, retain=True)
            time.sleep(0.5)
        # graceful shutdown: mark offline
        try:
            if self.client:
                self.client.publish(self.avail_topic(), "offline", qos=1, retain=True)
                time.sleep(0.1); self.client.disconnect(); self.client.loop_stop()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--broker", default="10.0.1.70")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--device-id", default="esp32-sim0001")
    ap.add_argument("--claim-token", default="0123456789abcdef01234567")
    ap.add_argument("--name", default="模拟继电器")
    ap.add_argument("--channels", type=int, default=4)
    ap.add_argument("--owner", default="")
    ap.add_argument("--nonce", default="")
    ap.add_argument("--sig", default="")
    ap.add_argument("--bind-token", default="", help="account binding token (secret; never published)")
    ap.add_argument("--prov-user", default="provision")
    ap.add_argument("--prov-pass", default="")
    ap.add_argument("--state-file", default="sim-state.json")
    args = ap.parse_args()
    load_state(args.state_file, args.channels)
    sim = Sim(args)
    signal.signal(signal.SIGTERM, lambda *a: setattr(sim, "running", False))
    signal.signal(signal.SIGINT, lambda *a: setattr(sim, "running", False))
    sim.run()


if __name__ == "__main__":
    main()
