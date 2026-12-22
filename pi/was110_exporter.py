#!/usr/bin/env python3
"""Prometheus exporter for a WAS-110 running 8311 firmware.

Translates the module's credential-free JSON endpoint
(/cgi-bin/luci/8311/metrics) into Prometheus text on every scrape.
Read-only; stdlib only. The module's certificate is self-signed and no secret
is ever sent to it, so TLS verification is off.
"""
import json
import os
import ssl
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

URL = os.environ.get("WAS110_URL", "https://192.168.11.1/cgi-bin/luci/8311/metrics")
ADDR = os.environ.get("WAS110_EXPORTER_ADDR", "0.0.0.0")
PORT = int(os.environ.get("WAS110_EXPORTER_PORT", "9689"))
TIMEOUT = 8

# JSON key -> (metric, labels, help)
FIELDS = [
    ("cpu1_tempC", "was110_cpu_temperature_celsius", '{sensor="cpu1"}', "Module processor temperature"),
    ("cpu2_tempC", "was110_cpu_temperature_celsius", '{sensor="cpu2"}', "Module processor temperature"),
    ("optic_tempC", "was110_optic_temperature_celsius", "", "Laser/optics temperature"),
    ("module_voltage", "was110_module_voltage_volts", "", "Module supply voltage"),
    ("ploam_state", "was110_ploam_state", "", "PON state x10 (11 = O1.1 no signal, 51 = O5.1 connected)"),
    ("rx_power_dBm", "was110_rx_power_dbm", "", "Received optical power (-40 = no light)"),
    ("tx_power_dBm", "was110_tx_power_dbm", "", "Transmitted optical power (-40 = laser off)"),
    ("tx_bias_mA", "was110_tx_bias_milliamps", "", "Laser bias current"),
]


def fetch():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(URL, context=ctx, timeout=TIMEOUT) as r:
        return json.load(r)


def render(data):
    """Prometheus text for a decoded reading; None means the module is unreachable."""
    out = [
        "# HELP was110_up 1 if the module's metrics page answered",
        "# TYPE was110_up gauge",
        f"was110_up {0 if data is None else 1}",
    ]
    seen = set()
    for key, metric, labels, text in FIELDS:
        value = (data or {}).get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if metric not in seen:
            seen.add(metric)
            out += [f"# HELP {metric} {text}", f"# TYPE {metric} gauge"]
        out.append(f"{metric}{labels} {value}")
    return "\n".join(out) + "\n"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        try:
            data = fetch()
            if not isinstance(data, dict):
                raise ValueError("unexpected JSON")
        except (OSError, ValueError) as e:
            print(f"fetch failed: {type(e).__name__}: {e}", flush=True)
            data = None
        body = render(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer((ADDR, PORT), Handler).serve_forever()
