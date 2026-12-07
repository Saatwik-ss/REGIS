"""Private loopback bridge for call liveness and the WebRTC benchmark."""

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import time


def state_path():
    return Path(os.environ["XDG_RUNTIME_DIR"]) / "regis-call.json"


def active():
    try:
        info = json.loads(state_path().read_text())
        if 0 <= time.monotonic() - info["at"] < 4:
            return info
    except (KeyError, ValueError, OSError):
        pass
    return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def valid(self):
        return (self.path == self.server.path and
                self.headers.get("Host") == self.server.host)

    def do_GET(self):
        if not self.valid():
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(self.server.page)

    def do_POST(self):
        if not self.valid() or self.headers.get("Origin") != "http://" + self.server.host:
            self.send_error(403)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 4096:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            self.server.last_seen = time.monotonic()
            if data.get("ended") is True:
                self.server.clear()
                self.server.call_id = secrets.token_hex(12)
                self.server.packets = self.server.frames = 0
            if data.get("ended") is True or data.get("keepalive") is True:
                self.send_response(204)
                self.end_headers()
                return
            packets, frames = data["audio"], data["video"]
            if type(packets) is not int or type(frames) is not int:
                raise ValueError
            if packets > self.server.packets and frames > self.server.frames:
                self.server.packets = packets
                self.server.frames = frames
                record = dict(id=self.server.call_id, at=time.monotonic(), stats=data,
                              test=self.server.test)
                path = state_path()
                temp = path.with_suffix("." + self.server.call_id)
                temp.write_text(json.dumps(record))
                temp.replace(path)
            self.send_response(204)
            self.end_headers()
        except (ValueError, KeyError, TypeError):
            self.send_error(400)


class Bridge(HTTPServer):
    def __init__(self, test=False):
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.path = "/" + secrets.token_urlsafe(32)
        self.url = "http://" + self.host + self.path
        self.call_id = secrets.token_hex(12)
        self.test = test
        self.frames = self.packets = 0
        self.last_seen = time.monotonic()
        desktop = Path(__file__).resolve().parents[1] / "desktop"
        self.page = (desktop / ("call-test.html" if test else "call.html")).read_bytes()

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(2)
        return connection, address

    def clear(self):
        if (active() or {}).get("id") == self.call_id:
            state_path().unlink(missing_ok=True)

    def server_close(self):
        super().server_close()
        self.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    with Bridge(args.test) as bridge:
        subprocess.Popen(["firefox-esr", "--new-window", bridge.url])
        bridge.timeout = 1
        while time.monotonic() - bridge.last_seen < 300:
            bridge.handle_request()


if __name__ == "__main__":
    main()
