"""Bind confirmations from the ESP32 USB station to WS63 intrusion reports."""

from collections import deque
from contextlib import closing
import json
import os
import sqlite3
import tempfile
from threading import Event, Lock, Thread
import time


def fresh_state(watch, now):
    if not isinstance(watch, dict) or not watch.get("running"):
        return None
    latest = watch.get("latest")
    updated = watch.get("latest_at")
    if (not isinstance(latest, dict) or not latest or
            not isinstance(updated, (int, float)) or not 0 <= now - updated < 3.5):
        return None
    return latest


def active_event(watch, latest):
    if not latest or latest.get("state") not in ("clear", "occupied", "unknown"):
        return None
    for event in watch.get("events", ()):
        if event.get("session") != latest.get("session"):
            continue
        if event.get("kind") == "baseline":
            break
        if event.get("kind") == "intrusion":
            return event["session"], event["event_id"]
    return None


def _event_for(watch, key, kind=None):
    if not isinstance(watch, dict):
        return None
    session, event_id = key
    for event in watch.get("events", ()):
        if (event.get("session"), event.get("event_id")) == (session, event_id):
            if kind is None or event.get("kind") == kind:
                return event
    return None


def _valid_measurement(event):
    evidence = event.get("evidence_mm") if isinstance(event, dict) else None
    if not isinstance(evidence, list) or not evidence:
        return False
    return all(isinstance(pair, (list, tuple)) and len(pair) == 2 and
               all(isinstance(value, (int, float)) and value > 0 for value in pair) and
               pair[0] > pair[1]
               for pair in evidence)


class SiteStation:
    def __init__(self, watch_path, confirmations_path, port="auto", signoffs_path=None):
        self.watch_path = watch_path
        self.path = confirmations_path
        self.port = port
        self.signoffs_path = signoffs_path or self.path.with_name(self.path.name + ".signoffs.sqlite3")
        self.lock = Lock()
        self.stop = Event()
        self.last_seen = None
        self.connected_port = None
        self.received = 0
        self.frames = deque(maxlen=5)
        self.last_ack = None
        self.offers_path = self.path.with_name(self.path.name + ".offers.sqlite3")
        self.last_offer = None
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            self.confirmations = [tuple(item) for item in stored if len(item) == 2]
        except (OSError, ValueError, TypeError):
            self.confirmations = []
        self.reliable_confirmations = set()
        if self.offers_path.exists():
            with closing(self.open_offers()) as db:
                self.reliable_confirmations.update(db.execute(
                    "SELECT session, event FROM offers WHERE confirmed = 1"))
        self._ensure_signoffs()

    def _ensure_signoffs(self):
        self.signoffs_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(self.signoffs_path))) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS handover_signoffs (
                zone TEXT NOT NULL, session INTEGER NOT NULL, event INTEGER NOT NULL,
                signed_at REAL NOT NULL, record TEXT NOT NULL,
                PRIMARY KEY (zone, session, event))""")
            db.commit()

    def _signoff_record(self, zone, key):
        with closing(sqlite3.connect(str(self.signoffs_path))) as db:
            row = db.execute(
                "SELECT signed_at, record FROM handover_signoffs WHERE zone = ? AND session = ? AND event = ?",
                (zone, key[0], key[1])).fetchone()
        if not row:
            return None
        try:
            record = json.loads(row[1])
        except (TypeError, ValueError):
            return None
        record.setdefault("signed_at", row[0])
        return record

    def signoff_status(self, watch, zone, key, now=None):
        """Return evidence readiness and the durable handover signature for one alert."""
        now = time.time() if now is None else now
        watch = self.decorate(watch, now)
        intrusion = _event_for(watch, key, "intrusion")
        missing = []
        recovery = None
        if intrusion is None:
            missing.append("alert")
        else:
            if not _valid_measurement(intrusion):
                missing.append("measurement")
            if not intrusion.get("site_confirmed"):
                missing.append("confirmation")
            recovery_id = intrusion.get("recovery_event_id")
            if recovery_id is not None:
                recovery = _event_for(watch, (intrusion.get("session"), recovery_id), "restored")
            if not recovery or recovery.get("state") != "clear":
                missing.append("recovery")
        record = self._signoff_record(zone, key)
        return dict(zone=zone, session=key[0], event_id=key[1], eligible=not missing,
                    missing=missing, signed=record is not None, record=record)

    def submit_signoff(self, watch, zone, key, now=None):
        """Persist a complete handover signature, or return the original duplicate."""
        status = self.signoff_status(watch, zone, key, now)
        if status["signed"]:
            return status["record"]
        if not status["eligible"]:
            raise ValueError("missing evidence: " + ",".join(status["missing"]))
        intrusion = _event_for(watch, key, "intrusion")
        recovery = _event_for(watch, (intrusion.get("session"), intrusion.get("recovery_event_id")), "restored")
        with self.lock:
            last_ack = self.last_ack
        if not isinstance(last_ack, dict) or (last_ack.get("session"), last_ack.get("event_id")) != key:
            last_ack = None
        with self.lock:
            existing = self._signoff_record(zone, key)
            if existing is not None:
                return existing
            signed_at = time.time() if now is None else now
            record = {
                "zone": zone,
                "session": key[0],
                "event_id": key[1],
                "signed_at": signed_at,
                "alert": {field: intrusion.get(field) for field in
                           ("kind", "state", "event_id", "session", "first", "count", "arrived_at", "capture_ms")},
                "measurement": {"evidence_mm": intrusion.get("evidence_mm")},
                "confirmation": {"site_confirmed": True,
                                  "stored_confirmation": key in self.confirmations or key in self.reliable_confirmations,
                                  "last_ack": last_ack},
                "recovery": {field: recovery.get(field) for field in
                             ("kind", "state", "event_id", "session", "arrived_at", "capture_ms")},
            }
            with closing(sqlite3.connect(str(self.signoffs_path))) as db:
                db.execute("""INSERT OR IGNORE INTO handover_signoffs
                    (zone, session, event, signed_at, record) VALUES (?, ?, ?, ?, ?)""",
                           (zone, key[0], key[1], signed_at, json.dumps(record, ensure_ascii=False)))
                db.commit()
        return self._signoff_record(zone, key) or record

    def open_offers(self):
        db = sqlite3.connect(str(self.offers_path))
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS offers (
                session INTEGER NOT NULL, event INTEGER NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (session, event))""")
            db.commit()
            return db
        except Exception:
            db.close()
            raise

    def read_watch(self):
        try:
            watch = json.loads(self.watch_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(watch, dict):
            events = watch.get("events", [])
            if isinstance(events, list) and all(isinstance(event, dict) for event in events):
                return watch
        return None

    def confirm(self, key):
        watch = self.read_watch()
        if key != active_event(watch, fresh_state(watch, time.time())):
            return False
        with self.lock:
            if key in self.confirmations:
                return True
            records = (self.confirmations + [key])[-512:]
            with tempfile.NamedTemporaryFile(mode="w", dir=str(self.path.parent), delete=False) as output:
                temp = output.name
                try:
                    json.dump(records, output)
                    output.flush()
                    os.fsync(output.fileno())
                except BaseException:
                    output.close()
                    os.unlink(temp)
                    raise
            try:
                os.replace(temp, str(self.path))
                self.confirmations = records
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)
        return True

    def confirm_offered(self, key):
        """Accept delayed acknowledgements solely for offers previously issued by this station."""
        with self.lock:
            if key in self.reliable_confirmations:
                return True
            if not self.offers_path.exists():
                return False
            with closing(self.open_offers()) as db, db:
                accepted = db.execute(
                    "UPDATE offers SET confirmed = 1 WHERE session = ? AND event = ?", key
                ).rowcount == 1
            if accepted:
                self.reliable_confirmations.add(key)
            return accepted

    def decorate(self, watch, now=None):
        if not isinstance(watch, dict):
            return watch
        target = active_event(watch, fresh_state(watch, time.time() if now is None else now))
        with self.lock:
            confirmed = {
                (event.get("session"), event.get("event_id"))
                for event in watch.get("events", ())
                if (event.get("session"), event.get("event_id")) in self.reliable_confirmations
                or (event.get("session"), event.get("event_id")) in self.confirmations
            }
            online = self.last_seen is not None and time.monotonic() - self.last_seen < 2.0
        watch["site_station_online"] = online
        for event in watch.get("events", ()):
            if event.get("kind") == "intrusion":
                key = (event.get("session"), event.get("event_id"))
                event["site_confirmed"] = key in confirmed
                event["site_pending"] = key == target and key not in confirmed
        return watch

    def state_frame(self, reliable=False):
        watch = self.read_watch()
        latest = fresh_state(watch, time.time())
        target = active_event(watch, latest)
        protocol = "AW2" if reliable else "AW1"
        if target is None:
            mode = "idle" if latest and latest.get("state") == "clear" else "offline"
            return ("%s STATE 0 0 %s\n" % (protocol, mode)).encode("ascii")
        with self.lock:
            confirmed = target in self.reliable_confirmations or target in self.confirmations
            if reliable and not confirmed and target != self.last_offer:
                with closing(self.open_offers()) as db, db:
                    db.execute("INSERT OR IGNORE INTO offers (session, event) VALUES (?, ?)", target)
                self.last_offer = target
        return ("%s STATE %d %d %s\n" % (protocol, *target, "confirmed" if confirmed else "pending")).encode("ascii")

    def reception(self):
        with self.lock:
            return dict(online=self.last_seen is not None and time.monotonic() - self.last_seen < 2.0,
                        port=self.connected_port, received=self.received,
                        frames=list(reversed(self.frames)), last_ack=self.last_ack)

    def handle_line(self, line):
        line = line.rstrip(b"\r")
        acknowledgement = None
        receipt = None
        if line not in (b"AW1 READY", b"AW2 READY"):
            words = line.split()
            if (len(words) != 4 or words[0] not in (b"AW1", b"AW2") or words[1] != b"ACK"
                    or not all(word.isdigit() and len(word) <= 10 for word in words[2:])):
                return
            session, event_id = map(int, words[2:])
            if not all(0 < value <= 0xffffffff for value in (session, event_id)):
                return
            reliable = words[0] == b"AW2"
            accepted = (self.confirm_offered if reliable else self.confirm)((session, event_id))
            acknowledgement = dict(session=session, event_id=event_id, accepted=accepted)
            if reliable and accepted:
                receipt = ("AW2 OK %d %d\n" % (session, event_id)).encode("ascii")
        with self.lock:
            self.last_seen = time.monotonic()
            self.received += 1
            self.frames.append(dict(number=self.received, line=line.decode("ascii")))
            if acknowledgement is not None:
                self.last_ack = acknowledgement
        return receipt

    def start(self):
        worker = Thread(target=self.run, name="site-confirmation", daemon=True)
        worker.start()

    def run(self):
        try:
            import serial
            from serial.tools.list_ports import comports
        except ImportError:
            print("Site station unavailable: pyserial is missing", flush=True)
            return
        while not self.stop.is_set():
            port_name = self.port
            if port_name == "auto":
                ports = [p.device for p in comports() if (p.vid, p.pid) == (0x303a, 0x1001)]
                port_name = ports[0] if len(ports) == 1 else None
            if port_name:
                try:
                    serial_port = serial.Serial(baudrate=115200, timeout=.1, write_timeout=.3, exclusive=True)
                    serial_port.dtr = serial_port.rts = False
                    serial_port.port = port_name
                    with serial_port:
                        with self.lock:
                            self.connected_port = port_name
                        self.exchange(serial_port)
                except (OSError, ValueError, sqlite3.Error) as error:
                    print("Site station USB: %s" % error, flush=True)
                finally:
                    with self.lock:
                        self.connected_port = None
                        self.last_seen = None
            self.stop.wait(1)

    def exchange(self, port):
        buffer = b""
        next_status = 0
        reliable = False
        while not self.stop.is_set():
            now = time.monotonic()
            if now >= next_status:
                port.write(self.state_frame(reliable))
                next_status = now + .35
            buffer += port.read(port.in_waiting or 1)
            lines = buffer.split(b"\n")
            buffer = lines.pop()
            if len(buffer) > 128:
                buffer = b""
            for line in lines:
                if len(line) <= 96:
                    if line.rstrip(b"\r") == b"AW2 READY" and not reliable:
                        reliable = True
                        next_status = 0
                    receipt = self.handle_line(line)
                    if receipt is not None:
                        port.write(receipt)
