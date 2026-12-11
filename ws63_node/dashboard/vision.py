#!/usr/bin/env python3
"""Atlas vision-review queue, persistence and HTTP contract client.

The module deliberately keeps the Atlas integration out of the radar and ESP32
threads.  A watcher creates one durable job for each new live intrusion and a
background worker performs the HTTP request, polling and key-frame download.
"""

from __future__ import print_function

from collections import deque
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
from contextlib import closing
from threading import Event, Lock, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen


JOB_ID_RE = re.compile(r"^atlas-[A-Za-z0-9_-]+-[0-9]+-[0-9]+$")
MAX_IMAGE_BYTES = 8 * 1024 * 1024


class VisionError(Exception):
    """A recoverable Atlas protocol or transport error."""


class VisionIdentityError(VisionError):
    """Atlas returned a result for a different event."""


def job_id_for(zone, session, event_id):
    """Return a stable, filesystem-safe ID for one event identity."""
    zone = str(zone)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", zone):
        raise ValueError("invalid zone for Atlas job")
    return "atlas-%s-%d-%d" % (zone, int(session), int(event_id))


def _json_request(url, method="GET", payload=None, timeout=3.0):
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with closing(urlopen(request, timeout=timeout)) as response:
            raw = response.read(512 * 1024)
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise VisionError("Atlas returned invalid JSON: %s" % exc)
    except HTTPError as exc:
        try:
            detail = exc.read(512).decode("utf-8", "replace")
        except Exception:
            detail = str(exc)
        raise VisionError("Atlas HTTP %s: %s" % (exc.code, detail))
    except (URLError, OSError, ValueError) as exc:
        raise VisionError("Atlas request failed: %s" % exc)


class VisionStore:
    """SQLite store for jobs, Atlas results and local key-frame paths."""

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()
        self._ensure()

    def _connect(self):
        db = sqlite3.connect(str(self.db_path), timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def _ensure(self):
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS vision_jobs (
                job_id TEXT PRIMARY KEY,
                zone TEXT NOT NULL,
                session INTEGER NOT NULL,
                event_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                sent_at REAL,
                received_at REAL,
                last_error TEXT,
                request_json TEXT NOT NULL,
                result_json TEXT,
                image_path TEXT,
                image_sha256 TEXT,
                UNIQUE(zone, session, event_id))""")
            db.commit()

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        result = dict(row)
        for field in ("request_json", "result_json"):
            try:
                result[field[:-5] if field.endswith("_json") else field] = (
                    json.loads(result[field]) if result[field] else None)
            except (TypeError, ValueError):
                result[field[:-5] if field.endswith("_json") else field] = None
            del result[field]
        return result

    def get(self, job_id):
        with closing(self._connect()) as db:
            return self._decode(db.execute("SELECT * FROM vision_jobs WHERE job_id = ?", (job_id,)).fetchone())

    def get_event(self, zone, session, event_id):
        with closing(self._connect()) as db:
            return self._decode(db.execute(
                "SELECT * FROM vision_jobs WHERE zone = ? AND session = ? AND event_id = ?",
                (zone, int(session), int(event_id))).fetchone())

    def ensure(self, job_id, zone, session, event_id, request_payload, now=None):
        now = time.time() if now is None else now
        with self.lock, closing(self._connect()) as db:
            db.execute("""INSERT OR IGNORE INTO vision_jobs
                (job_id, zone, session, event_id, status, created_at, request_json)
                VALUES (?, ?, ?, ?, 'queued', ?, ?)""",
                       (job_id, zone, int(session), int(event_id), now,
                        json.dumps(request_payload, ensure_ascii=False, sort_keys=True)))
            db.commit()
        return self.get(job_id)

    def update(self, job_id, **fields):
        allowed = {"status", "attempts", "sent_at", "received_at", "last_error",
                   "result_json", "image_path", "image_sha256"}
        values = {key: value for key, value in fields.items() if key in allowed}
        if not values:
            return self.get(job_id)
        assignments = ", ".join("%s = ?" % key for key in values)
        params = list(values.values()) + [job_id]
        encoded = []
        for key, value in values.items():
            encoded.append(json.dumps(value, ensure_ascii=False) if key == "result_json" and value is not None else value)
        params = encoded + [job_id]
        with self.lock, closing(self._connect()) as db:
            db.execute("UPDATE vision_jobs SET %s WHERE job_id = ?" % assignments, params)
            db.commit()
        return self.get(job_id)

    def pending(self):
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM vision_jobs WHERE status IN ('queued','submitted','running')").fetchall()
        return [self._decode(row) for row in rows]


class AtlasClient:
    """HTTP client for the proposed Atlas contract."""

    def __init__(self, base_url, timeout=3.0, max_image_bytes=MAX_IMAGE_BYTES):
        self.base_url = (base_url or "").rstrip("/")
        self.timeout = float(timeout)
        self.max_image_bytes = int(max_image_bytes)

    @property
    def enabled(self):
        return bool(self.base_url)

    def submit(self, payload):
        if not self.enabled:
            raise VisionError("Atlas URL is not configured")
        response = _json_request(self.base_url + "/api/vision/jobs", "POST", payload, self.timeout)
        self._check_identity(response, payload)
        return response

    def get(self, job_id, identity):
        response = _json_request(self.base_url + "/api/vision/jobs/" + job_id, timeout=self.timeout)
        self._check_identity(response, identity)
        return response

    @staticmethod
    def _check_identity(response, identity):
        if not isinstance(response, dict):
            raise VisionError("Atlas response must be an object")
        for field in ("job_id", "zone", "session", "event_id"):
            if field not in response or response[field] != identity[field]:
                raise VisionIdentityError("Atlas identity mismatch in %s" % field)

    def download_keyframe(self, result, destination):
        url = result.get("keyframe_url") if isinstance(result, dict) else None
        if not isinstance(url, str) or not url:
            raise VisionError("completed Atlas result has no keyframe_url")
        absolute = urljoin(self.base_url + "/", url)
        base = urlsplit(self.base_url)
        target = urlsplit(absolute)
        if (target.scheme, target.netloc) != (base.scheme, base.netloc):
            raise VisionError("keyframe URL is outside the configured Atlas origin")
        request = Request(absolute, headers={"Accept": "image/*"})
        try:
            with closing(urlopen(request, timeout=self.timeout)) as response:
                content_type = response.headers.get("Content-Type", "")
                if not content_type.lower().startswith("image/"):
                    raise VisionError("keyframe content type is not image")
                chunks = []
                total = 0
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_image_bytes:
                        raise VisionError("keyframe exceeds size limit")
                    chunks.append(chunk)
        except (HTTPError, URLError, OSError) as exc:
            raise VisionError("keyframe download failed: %s" % exc)
        content = b"".join(chunks)
        if not content:
            raise VisionError("keyframe download is empty")
        media = content_type.lower().split(";", 1)[0]
        if media == "image/png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise VisionError("keyframe failed verification: not a valid PNG")
        if media == "image/jpeg" and not content.startswith(b"\xff\xd8\xff"):
            raise VisionError("keyframe failed verification: not a valid JPEG")
        destination = Path(destination)
        extension = ".png" if content_type.lower().split(";", 1)[0] == "image/png" else ".jpg"
        if destination.suffix.lower() not in (".jpg", ".jpeg", ".png") or destination.suffix.lower() != extension:
            destination = destination.with_suffix(extension)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temp = destination.with_suffix(destination.suffix + ".tmp")
        temp.write_bytes(content)
        os.replace(str(temp), str(destination))
        return hashlib.sha256(content).hexdigest(), len(content), str(destination)


class VisionManager:
    """Observe station snapshots and process Atlas jobs in a worker thread."""

    def __init__(self, stations, configs, db_path, poll_interval=0.25, max_attempts=3):
        self.stations = stations
        self.configs = configs
        self.store = VisionStore(db_path)
        self.poll_interval = float(poll_interval)
        self.max_attempts = int(max_attempts)
        self.queue = queue.Queue()
        self.stop = Event()
        self.thread = None
        self.seen = set()
        self._seed_existing()
        for record in self.store.pending():
            self.queue.put(record["job_id"])

    def _seed_existing(self):
        for zone, station in self.stations.items():
            try:
                snapshot = station.read_watch()
            except Exception:
                snapshot = None
            for event in (snapshot or {}).get("events", ()):
                key = (zone, event.get("session"), event.get("event_id"))
                if event.get("kind") == "intrusion":
                    self.seen.add(key)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop.clear()
        self.thread = Thread(target=self._run, name="atlas-vision", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.queue.put(None)
        if self.thread:
            self.thread.join(timeout=2)

    def observe(self):
        """Create jobs for new live intrusion events without blocking on Atlas."""
        for zone, station in self.stations.items():
            snapshot = station.read_watch()
            if not isinstance(snapshot, dict) or not snapshot.get("running"):
                continue
            for event in snapshot.get("events", ()):
                if event.get("kind") != "intrusion" or event.get("test"):
                    continue
                key = (zone, event.get("session"), event.get("event_id"))
                if key in self.seen or not isinstance(key[1], int) or not isinstance(key[2], int):
                    continue
                self.seen.add(key)
                config = self.configs.get(zone, {})
                job_id = job_id_for(zone, key[1], key[2])
                payload = {
                    "job_id": job_id,
                    "zone": zone,
                    "session": key[1],
                    "event_id": key[2],
                    "alert_received_at": event.get("arrived_at"),
                    "camera_profile": config.get("camera_profile", "default"),
                    "first": event.get("first"),
                    "count": event.get("count"),
                    "measurement_summary": {"evidence_mm": event.get("evidence_mm", [])}
                }
                record = self.store.ensure(job_id, zone, key[1], key[2], payload)
                if record and record["status"] not in ("completed", "failed"):
                    self.queue.put(job_id)

    def event_record(self, zone, key):
        return self.store.get_event(zone, key[0], key[1])

    def job_record(self, job_id):
        return self.store.get(job_id)

    def attach(self, watch, zone):
        if not isinstance(watch, dict):
            return watch
        for event in watch.get("events", ()):
            if event.get("kind") != "intrusion":
                continue
            record = self.event_record(zone, (event.get("session"), event.get("event_id")))
            event["vision"] = self.public_record(record) if record else {
                "status": "not_triggered", "job_id": None, "zone": zone,
                "session": event.get("session"), "event_id": event.get("event_id")}
        return watch

    @staticmethod
    def public_record(record):
        if record is None:
            return None
        result = dict(record)
        if "request_json" in result:
            result["request"] = result.pop("request_json")
        if "result_json" in result:
            result["result"] = result.pop("result_json")
        image_path = result.get("image_path")
        if image_path:
            result["image_url"] = "/api/vision/keyframes/" + result["job_id"] + Path(image_path).suffix
            result.pop("image_path", None)
        return result

    def _run(self):
        next_observe = 0.0
        while not self.stop.is_set():
            now = time.monotonic()
            if now >= next_observe:
                try:
                    self.observe()
                except Exception as exc:
                    print("Atlas observer: %s" % exc, flush=True)
                next_observe = now + self.poll_interval
            try:
                job_id = self.queue.get(timeout=self.poll_interval)
            except queue.Empty:
                continue
            if job_id is None:
                continue
            try:
                self._process(job_id)
            except Exception as exc:
                self._fail_or_retry(job_id, str(exc))

    def _fail_or_retry(self, job_id, error):
        record = self.store.get(job_id)
        if record is None:
            return
        attempts = int(record.get("attempts") or 0) + 1
        status = "failed" if attempts >= self.max_attempts else "queued"
        self.store.update(job_id, attempts=attempts, status=status, last_error=error)
        if status == "queued" and not self.stop.is_set():
            # 退避重试：connection refused 等瞬时故障需给 Atlas 恢复时间；
            # 旧值 min(0.2*attempts,1.0) 三次重试合计不足 1 秒，无法覆盖 Atlas 重启。
            time.sleep(min(10.0 * attempts, 60.0))
            self.queue.put(job_id)

    def _process(self, job_id):
        record = self.store.get(job_id)
        if record is None or record["status"] == "completed":
            return
        config = self.configs.get(record["zone"], {})
        client = AtlasClient(config.get("atlas_url"), config.get("timeout_s", 3.0))
        if not client.enabled:
            self.store.update(job_id, status="disabled", last_error="Atlas URL is not configured")
            return
        payload = record["request"]
        sent_at = time.time()
        self.store.update(job_id, status="submitted", sent_at=sent_at, last_error=None)
        response = client.submit(payload)
        if response.get("status") in ("queued", "running", "submitted"):
            self.store.update(job_id, status=response["status"])
        latest = response
        deadline = time.monotonic() + float(config.get("job_wait_s", 30.0))
        while latest.get("status") in ("queued", "running", "submitted") and not self.stop.is_set():
            if time.monotonic() >= deadline:
                raise VisionError("Atlas task wait exceeded %.1f seconds" % float(config.get("job_wait_s", 30.0)))
            self.stop.wait(min(float(config.get("poll_interval_s", 0.5)), max(0.0, deadline - time.monotonic())))
            if self.stop.is_set():
                return
            latest = client.get(job_id, payload)
            # 只落库中间态；completed/failed 必须等关键帧下载并校验通过后才写入，
            # 避免 Atlas 一返回 completed 就把任务标为完成、但关键帧尚未归档。
            if latest.get("status") in ("queued", "running", "submitted"):
                self.store.update(job_id, status=latest["status"])
        status = latest.get("status")
        if status == "failed":
            raise VisionError(latest.get("error") or "Atlas task failed")
        if status != "completed":
            raise VisionError("Atlas task status is %s" % status)
        result = latest.get("result") or latest
        for field in ("captured_at", "conclusion", "image_width", "image_height", "detections", "keyframe_url"):
            if field not in result:
                raise VisionError("Atlas completed result missing %s" % field)
        evidence_dir = Path(config.get("evidence_dir", "vision-evidence"))
        image_path = evidence_dir / (job_id + ".jpg")
        sha256, _size, image_path = client.download_keyframe(result, image_path)
        self.store.update(job_id, status="completed", received_at=time.time(), result_json=result,
                          image_path=str(image_path), image_sha256=sha256, last_error=None)


def parse_key(value):
    try:
        session, event_id = (int(part) for part in value.split(":", 1))
        if not (0 < session <= 0xffffffff and 0 < event_id <= 0xffffffff):
            return None
        return session, event_id
    except (AttributeError, TypeError, ValueError):
        return None

