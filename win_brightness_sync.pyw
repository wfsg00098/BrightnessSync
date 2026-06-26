# win_brightness_sync_gamma.pyw
#
# Purpose:
#   - Network protocol uses visible/linear master_percent 0..100.
#   - Windows WMI hardware brightness uses fixed gamma lookup table.
#   - Windows brightness bar itself may not visually match master_percent. This is expected.
#
# Requirements:
#   python -m pip install pywin32 wmi
#
# Recommended launch:
#   pythonw.exe win_brightness_sync_gamma.pyw

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode
from urllib.request import urlopen, Request
from urllib.error import URLError
from contextlib import contextmanager
import os
import threading
import time
import json

import pythoncom
import wmi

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

# Hardcoded default network config:
#   Redmi ADB: 192.168.9.106:5555, controlled by Mac side
#   Windows service: http://192.168.9.107:59000
#   Mac service: http://192.168.9.100:59001
#
# You can still override these defaults with environment variables,
# but normal use does not require setting env vars.
# Only TOKEN should usually be changed.
TOKEN = os.environ.get("TOKEN", "change-me-long-random")
MAC_URL = os.environ.get("MAC_URL", "http://192.168.9.100:59001/set")
BIND = os.environ.get("WIN_BIND", "0.0.0.0")
PORT = int(os.environ.get("WIN_PORT", "59000"))

# Windows physical range. Gammaed value maps into this range.
WIN_MIN = int(os.environ.get("WIN_MIN", "10"))
WIN_MAX = int(os.environ.get("WIN_MAX", "85"))

POLL_INTERVAL = float(os.environ.get("POLL_INTERVAL", "1.5"))
CHANGE_THRESHOLD_PERCENT = int(os.environ.get("CHANGE_THRESHOLD_PERCENT", "1"))
ECHO_SUPPRESS_SEC = float(os.environ.get("ECHO_SUPPRESS_SEC", "2.0"))

_state = {
    "last_local_device_percent": None,
    "last_local_master_percent": None,
    "last_sent_master_percent": None,
    "last_remote_master_percent": None,
    "last_applied_device_percent": None,
    "last_error": None,
    "last_remote_until": 0.0,
}
_lock = threading.Lock()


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


@contextmanager
def wmi_connection():
    # COM must be initialized in every thread that uses WMI.
    pythoncom.CoInitialize()
    try:
        yield wmi.WMI(namespace=r"root\WMI")
    finally:
        pythoncom.CoUninitialize()


def get_windows_brightness_percent():
    with wmi_connection() as c:
        items = [x for x in c.WmiMonitorBrightness() if getattr(x, "Active", False)]
        if not items:
            raise RuntimeError("No active WmiMonitorBrightness instance found")
        return clamp_percent(items[0].CurrentBrightness)


def set_windows_brightness_percent(device_percent: int):
    device_percent = clamp_percent(device_percent)
    with wmi_connection() as c:
        methods = [x for x in c.WmiMonitorBrightnessMethods() if getattr(x, "Active", False)]
        if not methods:
            raise RuntimeError("No active WmiMonitorBrightnessMethods instance found")
        for m in methods:
            m.WmiSetBrightness(Timeout=0, Brightness=device_percent)


def set_windows_from_master_percent(master_percent: int):
    """
    Input: visible/linear master percent.
    Mapping:
      master_percent -> fixed gamma table -> WIN_MIN..WIN_MAX -> WMI.
    """
    master_percent = clamp_percent(master_percent)
    gamma_percent = master_to_gamma_percent(master_percent)
    windows_device_percent = master_to_device_percent(master_percent, WIN_MIN, WIN_MAX)

    set_windows_brightness_percent(windows_device_percent)

    with _lock:
        _state["last_applied_device_percent"] = windows_device_percent

    return {
        "master_percent": master_percent,
        "gamma_percent": gamma_percent,
        "windows_device_percent": windows_device_percent,
        "win_min": WIN_MIN,
        "win_max": WIN_MAX,
    }


def get_windows_master_percent():
    """
    Read actual Windows WMI brightness.

    Important behavior:
      If WMI returns a value outside WIN_MIN..WIN_MAX, only clip the temporary
      value used for reverse mapping. Do NOT write the clipped value back to WMI.

    This allows manual Windows brightness above WIN_MAX to stay above WIN_MAX,
    while the sync protocol simply treats it as master_percent=100.
    """
    windows_device_percent_raw = get_windows_brightness_percent()
    windows_device_percent_for_mapping = max(WIN_MIN, min(WIN_MAX, windows_device_percent_raw))

    master_percent = device_percent_to_master(
        windows_device_percent_for_mapping,
        WIN_MIN,
        WIN_MAX,
    )
    gamma_percent = device_percent_to_gamma_percent(
        windows_device_percent_for_mapping,
        WIN_MIN,
        WIN_MAX,
    )

    return {
        "master_percent": master_percent,
        "gamma_percent": gamma_percent,
        "windows_device_percent": windows_device_percent_raw,
        "windows_device_percent_for_mapping": windows_device_percent_for_mapping,
        "win_min": WIN_MIN,
        "win_max": WIN_MAX,
        "clipped_for_mapping_only": windows_device_percent_raw != windows_device_percent_for_mapping,
    }


def send_to_mac(master_percent: int):
    master_percent = clamp_percent(master_percent)
    qs = urlencode({
        "percent": str(master_percent),
        "value": f"{master_percent / 100.0:.5f}",  # backward compatibility
        "source": "win",
        "token": TOKEN,
    })
    sep = "&" if "?" in MAC_URL else "?"
    url = f"{MAC_URL}{sep}{qs}"

    try:
        req = Request(url, method="GET")
        with urlopen(req, timeout=2) as r:
            r.read()
        with _lock:
            _state["last_sent_master_percent"] = master_percent
            _state["last_error"] = None
    except URLError as e:
        with _lock:
            _state["last_error"] = f"Send to Mac failed: {e}"


def poll_loop():
    while True:
        try:
            result = get_windows_master_percent()
            device_percent = result["windows_device_percent"]
            master_percent = result["master_percent"]

            now = time.time()
            should_send = False

            with _lock:
                _state["last_local_device_percent"] = device_percent
                _state["last_local_master_percent"] = master_percent
                last_sent = _state["last_sent_master_percent"]
                suppress = now < _state["last_remote_until"]

                if not suppress and (
                    last_sent is None or abs(master_percent - last_sent) >= CHANGE_THRESHOLD_PERCENT
                ):
                    should_send = True

            if should_send:
                send_to_mac(master_percent)

        except Exception as e:
            with _lock:
                _state["last_error"] = f"Windows poll loop error: {e}"

        time.sleep(POLL_INTERVAL)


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

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)

        if u.path in ("/health", "/"):
            with _lock:
                st = dict(_state)
            return self._json(200, {
                "ok": True,
                "role": "windows",
                "gamma": "fixed 2.2 lookup table",
                "master_to_gamma": MASTER_TO_GAMMA,
                "gamma_to_master": GAMMA_TO_MASTER,
                "win_min": WIN_MIN,
                "win_max": WIN_MAX,
                "state": st,
            })

        if u.path == "/state":
            with _lock:
                st = dict(_state)
            return self._json(200, st)

        if u.path == "/get":
            if q.get("token", [""])[0] != TOKEN:
                return self._json(403, {"ok": False, "error": "bad token"})
            try:
                return self._json(200, {"ok": True, **get_windows_master_percent()})
            except Exception as e:
                with _lock:
                    _state["last_error"] = str(e)
                return self._json(500, {"ok": False, "error": str(e)})

        if u.path != "/set":
            return self._json(404, {"ok": False, "error": "not found"})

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

            result = set_windows_from_master_percent(master_percent)
            return self._json(200, {"ok": True, **result})
        except Exception as e:
            with _lock:
                _state["last_error"] = str(e)
            return self._json(500, {"ok": False, "error": str(e)})


if __name__ == "__main__":
    print(f"[windows] listening on http://{BIND}:{PORT}")
    print(f"[windows] sending master_percent changes to {MAC_URL}")
    print("[windows] gamma=fixed lookup table 2.2")
    print(f"[windows] scaling: gammaed 0..100 -> Windows {WIN_MIN}..{WIN_MAX}%")

    threading.Thread(target=poll_loop, daemon=True).start()
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
