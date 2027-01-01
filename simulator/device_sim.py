#!/usr/bin/env python3
"""AuroraRelay device simulator (protocol-identical to the ESP32 firmware).

It exercises the same bootstrap MQTT pairing flow, per-device credentials,
retained state, toggle/momentary modes and NVS-like persistence in a JSON
file. Use it for end-to-end tests when no physical ESP32 is attached.

Usage:
  python3 device_sim.py --broker 10.0.1.70 --api http://10.0.1.70:8000 \
      --device-id esp32-sim0001 --claim-token 0123456789abcdef01234567 \
      --state-file sim-state.json [--once]

The simulator does NOT know the web account password. It only prints the
claim token, which the operator enters in the dashboard (or the test harness
reads from stdout / the state file).
"""
import argparse
import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request

import paho.mqtt.client as mqtt

STATE = {
    "relay": False,
    "desired": False,
    "mode": "toggle",
    "pulse_ms": 1000,
    "paired": False,
    "mqtt_user": "",
    "mqtt_pass": "",
    "topic_prefix": "",
    "claim_token": "",
}


def load_state(path):
    if path and os.path.exists(path):
        try:
            STATE.update(json.load(open(path, encoding="utf-8")))
        except Exception:
            pass


def save_state(path):
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(STATE, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def post_json(url, payload, timeout=8):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode() or "{}")


class Sim:
    def __init__(self, args):
        self.args = args
        self.id = args.device_id
        self.token = args.claim_token or STATE.get("claim_token") or ""
        STATE["claim_token"] = self.token
        self.client = None
        self.pulse_timer = None
        self.lock = threading.Lock()
        self.running = True
        self.connected = threading.Event()
        self.paired = threading.Event()

    # ---------------------------------------------------------------- output
    def log(self, msg):
        print(f"[sim {self.id}] {msg}", flush=True)

    # ------------------------------------------------------------------ MQTT
    def build_client(self):
        c = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"aurora-sim-{self.id}",
            protocol=mqtt.MQTTv311,
            clean_session=True,
        )
        if STATE["paired"] and STATE["mqtt_user"] and STATE["mqtt_pass"]:
            c.username_pw_set(STATE["mqtt_user"], STATE["mqtt_pass"])
        c.on_connect = self.on_connect
        c.on_disconnect = self.on_disconnect
        c.on_message = self.on_message
        c.will_set(self.avail_topic(), "offline", qos=1, retain=True)
        return c

    def state_topic(self):
        return f"aurora/d/{self.id}/state"

    def avail_topic(self):
        return f"aurora/d/{self.id}/availability"

    def cmd_topic(self):
        return f"aurora/d/{self.id}/cmd"

    def ack_topic(self):
        return f"aurora/pair-ack/{self.id}"

    def connect(self):
        self.client = self.build_client()
        try:
            self.client.connect(self.args.broker, self.args.port, keepalive=30)
            self.client.loop_start()
            ok = self.connected.wait(6)
            if not ok:
                self.log("MQTT connect timeout")
            return ok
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
        payload = {
            "id": self.id, "token": self.token, "fw": "1.0.0",
            "name": self.args.name, "mac": "aa:bb:cc:dd:ee:ff",
            "ip": "127.0.0.1",
        }
        self.client.publish("aurora/pair-request", json.dumps(payload), qos=1)
        self.log(f"pair request published (token {self.token})")

    def publish_state(self, source):
        payload = {
            "id": self.id,
            "online": True,
            "relay": bool(STATE["relay"]),
            "desired": bool(STATE["desired"]),
            "mode": STATE["mode"],
            "pulse_ms": int(STATE["pulse_ms"]),
            "source": source,
            "fw": "1.0.0",
            "ip": "127.0.0.1",
            "rssi": -50,
            "gpio": 26,
            "active_low": True,
            "uptime": 1,
        }
        self.client.publish(self.state_topic(), json.dumps(payload), qos=1, retain=True)
        self.client.publish(self.avail_topic(), "online", qos=1, retain=True)

    def on_message(self, client, userdata, msg):
        topic = msg.topic
        try:
            data = json.loads(msg.payload.decode() or "{}")
        except Exception:
            data = {}
        if topic == self.ack_topic():
            self.log(f"pair ack: {str(data)[:120]}")
            if data.get("mqtt_user") and data.get("mqtt_pass"):
                STATE.update({
                    "paired": True,
                    "mqtt_user": data["mqtt_user"],
                    "mqtt_pass": data["mqtt_pass"],
                    "topic_prefix": data.get("topic_prefix", f"aurora/d/{self.id}"),
                })
                save_state(self.args.state_file)
                self.paired.set()
                self.log("credentials stored; reconnecting as device")
                threading.Thread(target=self.reconnect_as_device, daemon=True).start()
            return
        if topic == self.cmd_topic():
            self.handle_command(data)

    def reconnect_as_device(self):
        time.sleep(0.2)
        try:
            self.client.disconnect()
        except Exception:
            pass
        try:
            self.client.loop_stop()
        except Exception:
            pass
        self.client = self.build_client()
        try:
            self.client.connect(self.args.broker, self.args.port, keepalive=30)
            self.client.loop_start()
        except Exception as e:
            self.log(f"reconnect failed: {e}")

    # --------------------------------------------------------------- relay
    def set_relay(self, on, source="mqtt", persist=True):
        with self.lock:
            if STATE["mode"] == "momentary" and on:
                # momentary: energise for pulse_ms then release
                STATE["relay"] = True
                if self.pulse_timer:
                    self.pulse_timer.cancel()
                self.pulse_timer = threading.Timer(
                    max(0.1, STATE["pulse_ms"] / 1000.0), self._pulse_done
                )
                self.pulse_timer.daemon = True
                self.pulse_timer.start()
            else:
                STATE["relay"] = bool(on)
                if persist:
                    STATE["desired"] = bool(on)
                if self.pulse_timer:
                    self.pulse_timer.cancel()
                    self.pulse_timer = None
            save_state(self.args.state_file)
        self.publish_state(source)
        self.log(f"relay={STATE['relay']} desired={STATE['desired']} mode={STATE['mode']} source={source}")

    def _pulse_done(self):
        with self.lock:
            STATE["relay"] = False
            self.pulse_timer = None
        save_state(self.args.state_file)
        self.publish_state("timer")
        self.log("pulse finished, relay OFF")

    def handle_command(self, data):
        action = data.get("action", "")
        self.log(f"cmd {data}")
        if action == "on":
            self.set_relay(True)
        elif action == "off":
            self.set_relay(False)
        elif action == "toggle":
            if STATE["mode"] == "momentary":
                self.set_relay(True)
            else:
                self.set_relay(not STATE["relay"])
        elif action == "pulse":
            ms = int(data.get("ms", STATE["pulse_ms"]))
            old = STATE["pulse_ms"]
            STATE["pulse_ms"] = max(100, min(600000, ms))
            self.set_relay(True)
            STATE["pulse_ms"] = old
        elif action == "mode":
            STATE["mode"] = "momentary" if data.get("mode") == "momentary" else "toggle"
            if STATE["mode"] == "momentary":
                STATE["relay"] = False
            save_state(self.args.state_file)
            self.publish_state("mqtt")
        elif action == "pulse_ms":
            STATE["pulse_ms"] = max(100, min(600000, int(data.get("ms", STATE["pulse_ms"]))))
            save_state(self.args.state_file)
            self.publish_state("mqtt")
        elif action == "config":
            if data.get("mode") in ("toggle", "momentary"):
                STATE["mode"] = data["mode"]
            if data.get("pulse_ms"):
                STATE["pulse_ms"] = max(100, min(600000, int(data["pulse_ms"])))
            save_state(self.args.state_file)
            self.publish_state("mqtt")
        elif action == "identify":
            self.log("identify: blinking (simulated)")
        else:
            self.log(f"unknown action {action}")

    # ---------------------------------------------------------------- run
    def run(self):
        if not self.token:
            self.log("no claim token; generating")
            self.token = os.urandom(12).hex()
            STATE["claim_token"] = self.token
            save_state(self.args.state_file)
        self.log(f"claim token = {self.token}")
        self.log(f"device id   = {self.id}")
        # Restore NVS state: toggle mode remembers relay, momentary boots OFF.
        if STATE["mode"] == "momentary":
            STATE["relay"] = False
        self.connect()
        last_claim = 0
        while self.running:
            if not self.connected.is_set():
                time.sleep(1)
                self.connect()
            if not STATE["paired"] and time.time() - last_claim > 10:
                last_claim = time.time()
                self.publish_claim()
            time.sleep(0.5)
        self.shutdown()

    def shutdown(self):
        try:
            if self.client:
                self.client.publish(self.avail_topic(), "offline", qos=1, retain=True)
                time.sleep(0.1)
                self.client.disconnect()
                self.client.loop_stop()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--broker", default="10.0.1.70")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--api", default="http://10.0.1.70:8000")
    ap.add_argument("--device-id", default="esp32-sim0001")
    ap.add_argument("--claim-token", default="")
    ap.add_argument("--name", default="模拟继电器")
    ap.add_argument("--state-file", default="sim-state.json")
    ap.add_argument("--claim-token-out", default="")
    args = ap.parse_args()
    load_state(args.state_file)
    if args.claim_token:
        STATE["claim_token"] = args.claim_token
    if not STATE.get("claim_token"):
        STATE["claim_token"] = os.urandom(12).hex()
    if args.claim_token_out:
        open(args.claim_token_out, "w").write(STATE["claim_token"])
    sim = Sim(args)
    if not args.claim_token:
        args.claim_token = STATE["claim_token"]
    sim.token = STATE["claim_token"]
    signal.signal(signal.SIGTERM, lambda *a: setattr(sim, "running", False))
    signal.signal(signal.SIGINT, lambda *a: setattr(sim, "running", False))
    sim.run()


if __name__ == "__main__":
    main()
