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
    latest = watch.get("latest") or {}
    updated = watch.get("latest_at")
    if not isinstance(updated, (int, float)) or not 0 <= now - updated < 3.5:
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


class SiteStation:
    def __init__(self, watch_path, confirmations_path, port="auto"):
        self.watch_path = watch_path
        self.path = confirmations_path
        self.port = port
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
            return json.loads(self.watch_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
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

    def decorate(self, watch):
        if not isinstance(watch, dict):
            return watch
        target = active_event(watch, fresh_state(watch, time.time()))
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
