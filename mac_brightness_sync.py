# mac_brightness_sync_gamma.py
#
# Purpose:
#   1. Treat Mac / BetterDisplay visible brightness as linear master_percent 0..100.
#   2. Sync master_percent with Windows.
#   3. Keep Redmi / Xiaomi display ADB connected.
#   4. Provide Redmi ADB brightness HTTP API for BetterDisplay:
#        /redmi/set?percent=50&token=...
#        /redmi/get?token=...
#        /redmi/get?token=...&format=plain
#
# Redmi actual hardware value is gammaed through gamma_lookup_2_2.py:
#   redmi_device_percent = MASTER_TO_GAMMA[master_percent]
#
# Requirements:
#   brew install waydabber/betterdisplay/betterdisplaycli
#   Android platform-tools, adb path usually: /opt/homebrew/bin/adb

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode
from urllib.request import urlopen, Request
from urllib.error import URLError
import os
import re
import subprocess
import threading
import time
import json

from gamma_lookup_2_2 import (
    clamp_percent,
    master_to_gamma_percent,
    gamma_percent_to_master,
    device_percent_to_gamma_percent,
    master_to_device_percent,
    device_percent_to_master,
    MASTER_TO_GAMMA,
    GAMMA_TO_MASTER,
)

# -----------------------------
# Hardcoded default network config
# -----------------------------
# Redmi ADB: 192.168.9.106:5555
# Windows service: http://192.168.9.107:59000
# Mac service: http://192.168.9.100:59001
#
# You can still override these defaults with environment variables,
# but normal use does not require setting env vars.
# Only TOKEN should usually be changed.
#
# -----------------------------
# Basic config
# -----------------------------
TOKEN = os.environ.get("TOKEN", "change-me-long-random")
WIN_URL = os.environ.get("WIN_URL", "http://192.168.9.107:59000/set")
BIND = os.environ.get("MAC_BIND", "0.0.0.0")
PORT = int(os.environ.get("MAC_PORT", "59001"))

BD_CLI = os.environ.get("BD_CLI", "/opt/homebrew/bin/betterdisplaycli")
BD_DISPLAY_NAME = os.environ.get("BD_DISPLAY_NAME", "").strip()

POLL_INTERVAL = float(os.environ.get("POLL_INTERVAL", "0.7"))
CHANGE_THRESHOLD_PERCENT = int(os.environ.get("CHANGE_THRESHOLD_PERCENT", "1"))
ECHO_SUPPRESS_SEC = float(os.environ.get("ECHO_SUPPRESS_SEC", "2.0"))

# -----------------------------
# Redmi / ADB config
# -----------------------------
ADB_BIN = os.environ.get("ADB_BIN", "/opt/homebrew/bin/adb")
REDMI_ADB = os.environ.get("REDMI_ADB", "192.168.9.106:5555")
ADB_KEEPALIVE_INTERVAL = float(os.environ.get("ADB_KEEPALIVE_INTERVAL", "30"))

# Redmi G Pro 32U verified effective key:
#   adb shell settings put global picture_backlight <0..100>
REDMI_SETTINGS_NAMESPACE = os.environ.get("REDMI_SETTINGS_NAMESPACE", "global")
REDMI_WRITE_KEY = os.environ.get("REDMI_WRITE_KEY", "picture_backlight")
REDMI_READ_KEY = os.environ.get("REDMI_READ_KEY", "picture_backlight")

# Most Redmi picture_backlight values are 0..100. Keep configurable.
REDMI_MIN = int(os.environ.get("REDMI_MIN", "0"))
REDMI_MAX = int(os.environ.get("REDMI_MAX", "100"))

# Optional: also update xiaomi_picture_backlight cache. Default off.
REDMI_WRITE_XIAOMI_CACHE = os.environ.get("REDMI_WRITE_XIAOMI_CACHE", "0") == "1"
REDMI_XIAOMI_CACHE_KEY = os.environ.get("REDMI_XIAOMI_CACHE_KEY", "xiaomi_picture_backlight")

# Whether local/remote Mac brightness changes should also write Redmi.
# If BetterDisplay itself calls /redmi/set, you can set SYNC_REDMI_ON_LOCAL_BD_CHANGE=0
# to avoid duplicate writes.
SYNC_REDMI_ON_LOCAL_BD_CHANGE = os.environ.get("SYNC_REDMI_ON_LOCAL_BD_CHANGE", "0") == "1"
SYNC_REDMI_ON_REMOTE_SET = os.environ.get("SYNC_REDMI_ON_REMOTE_SET", "0") == "1"

_state = {
    "last_local_master_percent": None,
    "last_sent_master_percent": None,
    "last_remote_master_percent": None,
    "last_redmi_device_percent": None,
    "last_redmi_master_percent": None,
    "last_error": None,
    "last_remote_until": 0.0,
}
_lock = threading.Lock()


# -----------------------------
# Query parsing
# -----------------------------
def parse_master_percent_from_query(q) -> int:
    """
    Accepted inputs:
      ?percent=50     -> 50
      ?value=50       -> 50
      ?value=0.5      -> 50, backward compatible normalized float
    """
    if "percent" in q:
        return clamp_percent(q.get("percent", ["0"])[0])

    if "value" in q:
        raw = float(q.get("value", ["0"])[0])
        if 0.0 <= raw <= 1.0:
            return clamp_percent(raw * 100.0)
        return clamp_percent(raw)

    raise ValueError("missing percent or value")


# -----------------------------
# BetterDisplay helpers
# -----------------------------
def clamp01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def parse_norm_from_text(text: str):
    if not text:
        return None

    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*%", text)
    if m:
        return clamp01(float(m.group(1)) / 100.0)

    nums = re.findall(r"[-+]?\d+(?:\.\d+)?", text)
    if not nums:
        return None

    candidates = [float(n) for n in nums]
    for v in candidates:
        if 0.0 <= v <= 1.0:
            return clamp01(v)
    for v in candidates:
        if 1.0 < v <= 100.0:
            return clamp01(v / 100.0)

    return None


def set_mac_brightness_master_percent(master_percent: int):
    master_percent = clamp_percent(master_percent)
    args = [BD_CLI, "set"]
    if BD_DISPLAY_NAME:
        args += [f"--name={BD_DISPLAY_NAME}"]
    args += [f"--brightness={master_percent}%"]
    subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def get_mac_brightness_norm():
    attempts = []

    args1 = [BD_CLI, "get"]
    if BD_DISPLAY_NAME:
        args1 += [f"--name={BD_DISPLAY_NAME}"]
    args1 += ["--brightness", "--value"]
    attempts.append(args1)

    args2 = [BD_CLI, "get"]
    if BD_DISPLAY_NAME:
        args2 += [f"--name={BD_DISPLAY_NAME}"]
    args2 += ["--brightness"]
    attempts.append(args2)

    for args in attempts:
        try:
            p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=3)
            text = (p.stdout or "") + "\n" + (p.stderr or "")
            norm = parse_norm_from_text(text)
            if norm is not None:
                return norm
        except Exception as e:
            with _lock:
                _state["last_error"] = f"BetterDisplay get failed: {e}"

    # Fallback to BetterDisplay local HTTP integration, if enabled.
    try:
        from urllib.parse import quote
        if BD_DISPLAY_NAME:
            url = f"http://localhost:55777/get?name={quote(BD_DISPLAY_NAME)}&brightness&value"
        else:
            url = "http://localhost:55777/get?brightness&value"
        with urlopen(url, timeout=3) as r:
            text = r.read().decode("utf-8", errors="ignore")
        norm = parse_norm_from_text(text)
        if norm is not None:
            return norm
    except Exception as e:
        with _lock:
            _state["last_error"] = f"BetterDisplay HTTP get failed: {e}"

    return None


def get_mac_master_percent():
    norm = get_mac_brightness_norm()
    if norm is None:
        return None
    return clamp_percent(norm * 100.0)


# -----------------------------
# Redmi ADB helpers
# -----------------------------
def ensure_redmi_adb_connected():
    subprocess.run(
        [ADB_BIN, "connect", REDMI_ADB],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=8,
    )


def adb_settings_put(namespace: str, key: str, value: int):
    ensure_redmi_adb_connected()
    subprocess.run(
        [
            ADB_BIN, "-s", REDMI_ADB,
            "shell", "settings", "put", namespace, key, str(int(value))
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        timeout=5,
        check=True,
    )


def adb_settings_get(namespace: str, key: str) -> int:
    ensure_redmi_adb_connected()
    p = subprocess.run(
        [
            ADB_BIN, "-s", REDMI_ADB,
            "shell", "settings", "get", namespace, key
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=5,
        check=True,
    )
    m = re.search(r"-?\d+", p.stdout or "")
    if not m:
        raise RuntimeError(f"Cannot parse adb settings get {namespace} {key}: {p.stdout!r} {p.stderr!r}")
    return clamp_percent(int(m.group(0)))


def set_redmi_from_master_percent(master_percent: int):
    """
    Input: visible/linear master percent 0..100.
    Mapping:
      master_percent -> fixed gamma table -> Redmi picture_backlight integer.
    """
    master_percent = clamp_percent(master_percent)
    gamma_percent = master_to_gamma_percent(master_percent)
    redmi_device_percent = master_to_device_percent(master_percent, REDMI_MIN, REDMI_MAX)

    adb_settings_put(REDMI_SETTINGS_NAMESPACE, REDMI_WRITE_KEY, redmi_device_percent)

    if REDMI_WRITE_XIAOMI_CACHE:
        try:
            adb_settings_put(REDMI_SETTINGS_NAMESPACE, REDMI_XIAOMI_CACHE_KEY, redmi_device_percent)
        except Exception:
            pass

    with _lock:
        _state["last_redmi_device_percent"] = redmi_device_percent
        _state["last_redmi_master_percent"] = master_percent

    return {
        "master_percent": master_percent,
        "gamma_percent": gamma_percent,
        "redmi_device_percent": redmi_device_percent,
        "adb_namespace": REDMI_SETTINGS_NAMESPACE,
        "adb_key": REDMI_WRITE_KEY,
    }


def get_redmi_master_percent():
    """
    Read Redmi picture_backlight integer.
    Reverse mapping:
      Redmi device percent -> gamma percent -> fixed inverse table -> master_percent.
    """
    redmi_device_percent = adb_settings_get(REDMI_SETTINGS_NAMESPACE, REDMI_READ_KEY)
    gamma_percent = device_percent_to_gamma_percent(redmi_device_percent, REDMI_MIN, REDMI_MAX)
    master_percent = gamma_percent_to_master(gamma_percent)

    with _lock:
        _state["last_redmi_device_percent"] = redmi_device_percent
        _state["last_redmi_master_percent"] = master_percent

    return {
        "master_percent": master_percent,
        "gamma_percent": gamma_percent,
        "redmi_device_percent": redmi_device_percent,
        "adb_namespace": REDMI_SETTINGS_NAMESPACE,
        "adb_key": REDMI_READ_KEY,
    }


def adb_keepalive_loop():
    while True:
        try:
            ensure_redmi_adb_connected()
        except Exception as e:
            with _lock:
                _state["last_error"] = f"ADB keepalive failed: {e}"
        time.sleep(ADB_KEEPALIVE_INTERVAL)


# -----------------------------
# Mac-Windows sync
# -----------------------------
def send_to_windows(master_percent: int):
    master_percent = clamp_percent(master_percent)

    qs = urlencode({
        "percent": str(master_percent),
        "value": f"{master_percent / 100.0:.5f}",  # backward compatibility with older script
        "source": "mac",
        "token": TOKEN,
    })
    sep = "&" if "?" in WIN_URL else "?"
    url = f"{WIN_URL}{sep}{qs}"

    try:
        req = Request(url, method="GET")
        with urlopen(req, timeout=2) as r:
            r.read()
        with _lock:
            _state["last_sent_master_percent"] = master_percent
            _state["last_error"] = None
    except URLError as e:
        with _lock:
            _state["last_error"] = f"Send to Windows failed: {e}"


def poll_loop():
    while True:
        try:
            master_percent = get_mac_master_percent()
            if master_percent is not None:
                now = time.time()
                should_send = False

                with _lock:
                    _state["last_local_master_percent"] = master_percent
                    last_sent = _state["last_sent_master_percent"]
                    suppress = now < _state["last_remote_until"]
                    if not suppress and (
                        last_sent is None or abs(master_percent - last_sent) >= CHANGE_THRESHOLD_PERCENT
                    ):
                        should_send = True

                if should_send:
                    send_to_windows(master_percent)
                    if SYNC_REDMI_ON_LOCAL_BD_CHANGE:
                        try:
                            set_redmi_from_master_percent(master_percent)
                        except Exception as e:
                            with _lock:
                                _state["last_error"] = f"Set Redmi on local change failed: {e}"

        except Exception as e:
            with _lock:
                _state["last_error"] = f"Mac poll loop error: {e}"

        time.sleep(POLL_INTERVAL)


# -----------------------------
# HTTP API
# -----------------------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _plain(self, code, text):
        data = str(text).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)

        if u.path in ("/health", "/"):
            with _lock:
                st = dict(_state)
            return self._json(200, {
                "ok": True,
                "role": "mac",
                "gamma": "fixed 2.2 lookup table",
                "master_to_gamma": MASTER_TO_GAMMA,
                "gamma_to_master": GAMMA_TO_MASTER,
                "redmi": {
                    "adb": REDMI_ADB,
                    "namespace": REDMI_SETTINGS_NAMESPACE,
                    "read_key": REDMI_READ_KEY,
                    "write_key": REDMI_WRITE_KEY,
                    "min": REDMI_MIN,
                    "max": REDMI_MAX,
                },
                "state": st,
            })

        if u.path == "/state":
            with _lock:
                st = dict(_state)
            return self._json(200, st)

        # BetterDisplay/Redmi API:
        #   /redmi/set?percent=50&token=...
        #   /redmi/set?value=0.5&token=...
        if u.path == "/redmi/set":
            if q.get("token", [""])[0] != TOKEN:
                return self._json(403, {"ok": False, "error": "bad token"})
            try:
                master_percent = parse_master_percent_from_query(q)
                result = set_redmi_from_master_percent(master_percent)
                return self._json(200, {"ok": True, **result})
            except Exception as e:
                with _lock:
                    _state["last_error"] = str(e)
                return self._json(500, {"ok": False, "error": str(e)})

        # BetterDisplay/Redmi API:
        #   /redmi/get?token=...
        #   /redmi/get?token=...&format=plain
        if u.path == "/redmi/get":
            if q.get("token", [""])[0] != TOKEN:
                return self._json(403, {"ok": False, "error": "bad token"})
            try:
                result = get_redmi_master_percent()
                fmt = q.get("format", ["json"])[0].lower()
                if fmt in ("plain", "text", "value"):
                    return self._plain(200, result["master_percent"])
                return self._json(200, {"ok": True, **result})
            except Exception as e:
                with _lock:
                    _state["last_error"] = str(e)
                return self._json(500, {"ok": False, "error": str(e)})

        # Windows -> Mac API:
        #   /set?percent=50&token=...
        if u.path == "/set":
            if q.get("token", [""])[0] != TOKEN:
                return self._json(403, {"ok": False, "error": "bad token"})

            try:
                master_percent = parse_master_percent_from_query(q)
            except Exception as e:
                return self._json(400, {"ok": False, "error": str(e)})

            try:
                with _lock:
                    _state["last_remote_master_percent"] = master_percent
                    _state["last_sent_master_percent"] = master_percent
                    _state["last_remote_until"] = time.time() + ECHO_SUPPRESS_SEC

                set_mac_brightness_master_percent(master_percent)

                redmi_result = None
                if SYNC_REDMI_ON_REMOTE_SET:
                    redmi_result = set_redmi_from_master_percent(master_percent)

                return self._json(200, {
                    "ok": True,
                    "applied_master_percent": master_percent,
                    "redmi": redmi_result,
                })
            except subprocess.CalledProcessError as e:
                err = (e.stderr or e.stdout or str(e)).strip()
                with _lock:
                    _state["last_error"] = err
                return self._json(500, {"ok": False, "error": err})
            except Exception as e:
                with _lock:
                    _state["last_error"] = str(e)
                return self._json(500, {"ok": False, "error": str(e)})

        return self._json(404, {"ok": False, "error": "not found"})


if __name__ == "__main__":
    print(f"[mac] listening on http://{BIND}:{PORT}")
    print(f"[mac] sending master_percent changes to {WIN_URL}")
    print("[mac] gamma=fixed lookup table 2.2")
    print(f"[mac] adb={ADB_BIN} {REDMI_ADB}")
    print(f"[mac] redmi write={REDMI_SETTINGS_NAMESPACE}/{REDMI_WRITE_KEY}, read={REDMI_SETTINGS_NAMESPACE}/{REDMI_READ_KEY}")

    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=adb_keepalive_loop, daemon=True).start()

    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
