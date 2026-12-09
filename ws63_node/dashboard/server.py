#!/usr/bin/env python3
"""Serve the local SLAM display and atomically written ROS snapshots."""

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
from socketserver import ThreadingMixIn
import time
from urllib.parse import parse_qs, urlsplit

from site_station import SiteStation, fresh_state


ROOT = Path(__file__).resolve().parent
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/watch": ("watch.html", "text/html; charset=utf-8"),
    "/watch.js": ("watch.js", "text/javascript; charset=utf-8"),
}


def snapshot(path, live=False):
    try:
        data = path.read_bytes()
        state = json.loads(data.decode("utf-8"))
        now = time.time()
        link = state.get("link") or {}
        if not (state.get("map") or link):
            return None
        if live:
            last_scan = state.get("last_scan_at") or 0
            last_link = link.get("updated_ms", 0) / 1000.0
            if not (0 <= now - state["written_at"] < 6 and
                    (0 <= now - last_scan < 6 or 0 <= now - last_link < 6)):
                return None
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def load_zones(path):
    """Resolve each monitoring source and its confirmation store independently."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("zones config must be a non-empty array")
    zones, port_names, files = {}, set(), set()
    for row in data:
        if not isinstance(row, dict):
            raise ValueError("each zone must be an object")
        zone, name, watch, confirmations = (row.get(key) for key in ("id", "name", "watch", "confirmations"))
        port = row.get("port", "off")
        if not all(isinstance(value, str) and value.strip() for value in (zone, name, watch, confirmations, port)):
            raise ValueError("zone id, name, watch, confirmations and port must be non-empty strings")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", zone) or zone in zones:
            raise ValueError("invalid or duplicate zone id: " + zone)
        watch, confirmations = [(path.parent / value).resolve() for value in (watch, confirmations)]
        offers = confirmations.with_name(confirmations.name + ".offers.sqlite3")
        zone_files = {watch, confirmations, offers}
        if len(zone_files) != 3 or files & zone_files:
            raise ValueError("zone paths must be distinct: " + zone)
        if port != "off":
            port_key = str(Path(port).resolve()) if port != "auto" else port
            if port_key in port_names or (len(data) > 1 and port == "auto"):
                raise ValueError("use distinct explicit serial ports for multiple zones")
            port_names.add(port_key)
        files.update(zone_files)
        zones[zone] = (name, SiteStation(watch, confirmations, port))
    return zones


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        request = urlsplit(self.path)
        route = request.path
        if route in STATIC:
            filename, content_type = STATIC[route]
            return self.reply(200, content_type, (ROOT / filename).read_bytes())
        if route == "/api/status":
            data = {"live": snapshot(ROOT / "live.json", live=True) is not None,
                    "recorded": snapshot(ROOT / "recording.json") is not None}
            return self.reply(200, "application/json", json.dumps(data).encode("utf-8"))
        if route in ("/api/live", "/api/recorded"):
            live = route == "/api/live"
            data = None
            if not live and parse_qs(request.query).get("profile") == ["coverage"]:
                data = snapshot(ROOT / "coverage_recording.json")
            if data is None:
                data = snapshot(ROOT / ("live.json" if live else "recording.json"), live=live)
            return self.reply(200, "application/json", data or b"null")
        if route == "/api/zones":
            rows = []
            for zone, (name, station) in self.server.zones.items():
                watch = station.decorate(station.read_watch())
                latest = fresh_state(watch, time.time())
                pending = bool(watch and any(event.get("site_pending") for event in watch.get("events", ())))
                rows.append(dict(id=zone, name=name, state=latest.get("state") if latest else None,
                                 pending=pending))
            data = dict(default=self.server.default_zone, zones=rows)
            return self.reply(200, "application/json", json.dumps(data).encode("utf-8"))
        if route in ("/api/watch", "/api/station"):
            zones = parse_qs(request.query, keep_blank_values=True).get("zone", [self.server.default_zone])
            if len(zones) != 1 or zones[0] not in self.server.zones:
                return self.reply(404, "application/json", b'{"error":"unknown zone"}')
            _, station = self.server.zones[zones[0]]
            data = station.decorate(station.read_watch()) if route == "/api/watch" else station.reception()
            return self.reply(200, "application/json", json.dumps(data).encode("utf-8"))
        return self.reply(404, "text/plain", b"Not found")

    def reply(self, status, content_type, data):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, _format, *_args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--station-port", default="auto", help="ESP32 serial port, auto, or off")
    parser.add_argument("--station-watch", type=Path, default=ROOT / "watch.json", help="watch snapshot path")
    parser.add_argument("--station-log", type=Path, default=ROOT / "site_confirmations.json", help="confirmation store path")
    parser.add_argument("--zones-config", type=Path, help="JSON file specifying monitoring zones")
    args = parser.parse_args()
    try:
        zones = (load_zones(args.zones_config) if args.zones_config else
                 {"default": ("监测通道", SiteStation(args.station_watch, args.station_log, args.station_port))})
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    with Server(("127.0.0.1", args.port), Handler) as server:
        server.zones = zones
        server.default_zone = next(iter(zones))
        for _, station in zones.values():
            if station.port != "off":
                station.start()
        print("SLAM display at http://127.0.0.1:%d" % args.port, flush=True)
        try:
            server.serve_forever()
        finally:
            for _, station in zones.values():
                station.stop.set()


if __name__ == "__main__":
    main()
