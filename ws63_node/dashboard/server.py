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
from vision import VisionManager, parse_key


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


def snapshot_meta(path):
    """Describe a snapshot file without filtering by freshness."""
    unavailable = {"exists": False, "has_map": False, "has_data": False,
                   "written_at": None, "fresh": False}
    try:
        state = json.loads(path.read_bytes().decode("utf-8"))
        link = state.get("link") or {}
        written_at = state.get("written_at") or 0
        last_scan = state.get("last_scan_at") or 0
        last_link = link.get("updated_ms", 0) / 1000.0
        now = time.time()
        has_map = bool(state.get("map"))
        has_data = has_map or bool(link)
        fresh = has_data and 0 <= now - written_at < 6 and (
            0 <= now - last_scan < 6 or 0 <= now - last_link < 6)
    except (OSError, ValueError, AttributeError, TypeError):
        return unavailable
    return {"exists": True, "has_map": has_map, "has_data": has_data,
            "written_at": written_at, "fresh": fresh,
            "map_stamp": state.get("map_stamp"), "source": state.get("source")}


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
        signoffs = confirmations.with_name(confirmations.name + ".signoffs.sqlite3")
        zone_files = {watch, confirmations, offers, signoffs}
        if len(zone_files) != 4 or files & zone_files:
            raise ValueError("zone paths must be distinct: " + zone)
        if port != "off":
            port_key = str(Path(port).resolve()) if port != "auto" else port
            if port_key in port_names or (len(data) > 1 and port == "auto"):
                raise ValueError("use distinct explicit serial ports for multiple zones")
            port_names.add(port_key)
        files.update(zone_files)
        station = SiteStation(watch, confirmations, port, signoffs)
        vision = row.get("vision") or {}
        if not isinstance(vision, dict):
            raise ValueError("vision must be an object: " + zone)
        station.vision_config = _vision_config(path.parent, zone, vision)
        zones[zone] = (name, station)
    return zones


def _vision_config(base, zone, values, defaults=None):
    """Resolve a zone's optional Atlas settings without changing old configs."""
    values = values if isinstance(values, dict) else {}
    defaults = defaults or {}
    atlas_url = values.get("atlas_url", defaults.get("atlas_url", ""))
    evidence_dir = values.get("evidence_dir", defaults.get("evidence_dir", "vision-evidence/" + zone))
    evidence_dir = Path(evidence_dir)
    if not evidence_dir.is_absolute():
        evidence_dir = (Path(base) / evidence_dir).resolve()
    return {
        "atlas_url": atlas_url.rstrip("/") if isinstance(atlas_url, str) else "",
        "camera_profile": values.get("camera_profile", defaults.get("camera_profile", "default")),
        "evidence_dir": str(evidence_dir),
        "timeout_s": float(values.get("timeout_s", defaults.get("timeout_s", 3.0))),
        "poll_interval_s": float(values.get("poll_interval_s", defaults.get("poll_interval_s", 2.0))),
        "job_wait_s": float(values.get("job_wait_s", defaults.get("job_wait_s", 120.0))),
        "max_attempts": int(values.get("max_attempts", defaults.get("max_attempts", 3)))
    }


def monitoring_status(watch, latest):
    if watch is None:
        return "unavailable"
    if not watch.get("running"):
        return "stopped"
    if latest is not None:
        return "live"
    return "stale" if watch.get("latest") else "awaiting_report"


def watch_response(zone, name, station, now, vision=None):
    watch = station.decorate(station.read_watch(), now)
    latest = fresh_state(watch, now)
    status = monitoring_status(watch, latest)
    if watch is None:
        watch = dict(running=False, latest=None, latest_at=None, events=[], site_station_online=False)
    watch.update(zone=zone, zone_name=name, monitoring_status=status)
    events = watch.setdefault("events", [])
    # The gateway emits newest first. A recovery can belong only to the
    # preceding intrusion in that session, within the same baseline.
    recoveries = {}
    for event in events:
        session = event.get("session")
        kind = event.get("kind")
        if kind == "restored" and event.get("state") == "clear":
            recoveries[session] = event.get("event_id")
        elif kind == "intrusion":
            event["recovery_event_id"] = recoveries.pop(session, None)
        elif kind == "baseline":
            recoveries.pop(session, None)
    for event in events:
        if event.get("kind") == "intrusion":
            key = (event.get("session"), event.get("event_id"))
            status = station.signoff_status(watch, zone, key, now)
            event.update(handover_eligible=status["eligible"], handover_missing=status["missing"],
                         handover_signed=status["signed"], handover_signoff=status["record"])
    if vision is not None:
        vision.attach(watch, zone)
    return watch


def parse_event_key(values):
    try:
        if len(values) != 1:
            return None
        session, event_id = (int(part) for part in values[0].split(":"))
        if not (0 < session <= 0xffffffff and 0 < event_id <= 0xffffffff):
            return None
        return session, event_id
    except (TypeError, ValueError):
        return None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        request = urlsplit(self.path)
        route = request.path
        if route in STATIC:
            filename, content_type = STATIC[route]
            return self.reply(200, content_type, (ROOT / filename).read_bytes())
        if route == "/api/status":
            live_meta = snapshot_meta(ROOT / "live.json")
            recorded_meta = snapshot_meta(ROOT / "recording.json")
            data = {"live": live_meta["fresh"],
                    "recorded": recorded_meta["has_data"],
                    "live_meta": live_meta,
                    "recorded_meta": recorded_meta}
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
            now = time.time()
            for zone, (name, station) in self.server.zones.items():
                watch = station.decorate(station.read_watch(), now)
                latest = fresh_state(watch, now)
                pending = bool(watch and any(event.get("site_pending") for event in watch.get("events", ())))
                rows.append(dict(id=zone, name=name, state=latest.get("state") if latest else None,
                                 pending=pending, monitoring_status=monitoring_status(watch, latest)))
            data = dict(default=self.server.default_zone, zones=rows)
            return self.reply(200, "application/json", json.dumps(data).encode("utf-8"))
        if route in ("/api/watch", "/api/station"):
            zones = parse_qs(request.query, keep_blank_values=True).get("zone", [self.server.default_zone])
            if len(zones) != 1 or zones[0] not in self.server.zones:
                return self.reply(404, "application/json", b'{"error":"unknown zone"}')
            zone = zones[0]
            name, station = self.server.zones[zone]
            vision = getattr(self.server, "vision_manager", None)
            if vision is not None:
                vision.observe()
            data = (watch_response(zone, name, station, time.time(), vision) if route == "/api/watch" else
                    dict(station.reception(), zone=zone))
            return self.reply(200, "application/json", json.dumps(data).encode("utf-8"))
        if route == "/api/vision":
            zones = parse_qs(request.query, keep_blank_values=True).get("zone", [self.server.default_zone])
            keys = parse_qs(request.query, keep_blank_values=True).get("key", [])
            key = parse_key(keys[0]) if len(zones) == 1 and len(keys) == 1 else None
            vision = getattr(self.server, "vision_manager", None)
            if len(zones) != 1 or zones[0] not in self.server.zones or key is None or vision is None:
                return self.reply(400, "application/json", b'{"error":"zone, key=session:event and vision are required"}')
            vision.observe()
            record = vision.event_record(zones[0], key)
            return self.reply(200, "application/json", json.dumps(
                VisionManager.public_record(record) if record else {
                    "zone": zones[0], "session": key[0], "event_id": key[1], "status": "not_triggered"
                }, ensure_ascii=False).encode("utf-8"))
        if route.startswith("/api/vision/jobs/"):
            job_id = route.rsplit("/", 1)[-1]
            vision = getattr(self.server, "vision_manager", None)
            if vision is None or not job_id:
                return self.reply(404, "application/json", b'{"error":"vision is unavailable"}')
            record = vision.job_record(job_id)
            if record is None:
                return self.reply(404, "application/json", b'{"error":"unknown vision job"}')
            return self.reply(200, "application/json", json.dumps(
                VisionManager.public_record(record), ensure_ascii=False).encode("utf-8"))
        if route.startswith("/api/vision/keyframes/"):
            filename = route.rsplit("/", 1)[-1]
            vision = getattr(self.server, "vision_manager", None)
            if vision is None or "/" in filename or "\\" in filename or not filename.endswith((".jpg", ".jpeg", ".png")):
                return self.reply(404, "application/json", b'{"error":"unknown keyframe"}')
            path = None
            # Resolve the path only from a persisted job record, never from the URL.
            job_id = filename.rsplit(".", 1)[0]
            record = vision.job_record(job_id)
            if record and record.get("image_path"):
                candidate = Path(record["image_path"]).resolve()
                try:
                    candidate.relative_to(Path(vision.configs[record["zone"]]["evidence_dir"]).resolve())
                    path = candidate
                except (KeyError, ValueError):
                    path = None
            if path is None or not path.is_file():
                return self.reply(404, "application/json", b'{"error":"keyframe not ready"}')
            return self.reply(200, "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png",
                              path.read_bytes())
        if route == "/api/signoff":
            zones = parse_qs(request.query, keep_blank_values=True).get("zone", [self.server.default_zone])
            key = parse_event_key(parse_qs(request.query, keep_blank_values=True).get("key", []))
            if len(zones) != 1 or zones[0] not in self.server.zones or key is None:
                return self.reply(400, "application/json", json.dumps({"error": "zone and key=session:event are required"}).encode("utf-8"))
            zone = zones[0]
            name, station = self.server.zones[zone]
            vision = getattr(self.server, "vision_manager", None)
            if vision is not None:
                vision.observe()
            watch = watch_response(zone, name, station, time.time(), vision)
            status = station.signoff_status(watch, zone, key, time.time())
            return self.reply(200, "application/json", json.dumps(status, ensure_ascii=False).encode("utf-8"))
        return self.reply(404, "text/plain", b"Not found")

    def do_POST(self):
        request = urlsplit(self.path)
        if request.path != "/api/signoff":
            return self.reply(404, "text/plain", b"Not found")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 16384:
                raise ValueError("invalid body length")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            zone = payload.get("zone")
            key = (int(payload.get("session")), int(payload.get("event_id")))
            if not isinstance(zone, str) or zone not in self.server.zones:
                raise ValueError("unknown zone")
            if not all(0 < value <= 0xffffffff for value in key):
                raise ValueError("invalid event key")
        except (ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            return self.reply(400, "application/json", json.dumps({"error": str(exc)}).encode("utf-8"))
        name, station = self.server.zones[zone]
        vision = getattr(self.server, "vision_manager", None)
        if vision is not None:
            vision.observe()
        watch = watch_response(zone, name, station, time.time(), vision)
        before = station.signoff_status(watch, zone, key, time.time())
        try:
            record = station.submit_signoff(watch, zone, key, time.time())
        except ValueError:
            status = station.signoff_status(watch, zone, key, time.time())
            return self.reply(409, "application/json", json.dumps(status, ensure_ascii=False).encode("utf-8"))
        status = station.signoff_status(watch, zone, key, time.time())
        status.update(record=record, created=not before["signed"])
        return self.reply(200, "application/json", json.dumps(status, ensure_ascii=False).encode("utf-8"))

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
    parser.add_argument("--host", default="127.0.0.1",
                        help="listen address; use 0.0.0.0 only on a trusted LAN")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--station-port", default="auto", help="ESP32 serial port, auto, or off")
    parser.add_argument("--station-watch", type=Path, default=ROOT / "watch.json", help="watch snapshot path")
    parser.add_argument("--station-log", type=Path, default=ROOT / "site_confirmations.json", help="confirmation store path")
    parser.add_argument("--zones-config", type=Path, help="JSON file specifying monitoring zones")
    parser.add_argument("--atlas-url", default="", help="Atlas base URL, for example http://192.168.50.80:9000")
    parser.add_argument("--vision-db", type=Path, default=ROOT / "vision.sqlite3", help="Jetson vision job database")
    parser.add_argument("--vision-evidence-dir", type=Path, default=ROOT / "vision-evidence",
                        help="local key-frame directory for the single-zone mode")
    parser.add_argument("--vision-max-attempts", type=int, default=3,
                        help="maximum Atlas submit/download attempts")
    args = parser.parse_args()
    try:
        if args.zones_config:
            zones = load_zones(args.zones_config)
        else:
            station = SiteStation(args.station_watch, args.station_log, args.station_port,
                                  args.station_log.with_name(args.station_log.name + ".signoffs.sqlite3"))
            station.vision_config = _vision_config(ROOT, "default", {}, {
                "atlas_url": args.atlas_url,
                "evidence_dir": str(args.vision_evidence_dir),
                "max_attempts": args.vision_max_attempts
            })
            zones = {"default": ("监测通道", station)}
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    with Server((args.host, args.port), Handler) as server:
        server.zones = zones
        server.default_zone = next(iter(zones))
        configs = {zone: getattr(station, "vision_config", {}) for zone, (_name, station) in zones.items()}
        server.vision_manager = VisionManager(
            {zone: station for zone, (_name, station) in zones.items()}, configs, args.vision_db,
            max_attempts=max(int(config.get("max_attempts", args.vision_max_attempts)) for config in configs.values()))
        server.vision_manager.start()
        for _, station in zones.values():
            if station.port != "off":
                station.start()
        display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
        print("SLAM display at http://%s:%d" % (display_host, args.port), flush=True)
        try:
            server.serve_forever()
        finally:
            server.vision_manager.close()
            for _, station in zones.values():
                station.stop.set()


if __name__ == "__main__":
    main()
