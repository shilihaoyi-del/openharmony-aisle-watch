import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
import time
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
from site_station import SiteStation
from server import Handler, Server, load_zones, watch_response


class StationTests(unittest.TestCase):
    def test_acknowledgement_matches_event_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            watch = Path(directory) / "watch.json"
            log = Path(directory) / "confirmed.json"
            events = [dict(kind="restored", session=23, event_id=7),
                      dict(kind="intrusion", session=23, event_id=6)]
            snapshot = dict(running=True, latest=dict(session=23, state="clear"),
                            latest_at=time.time(), events=events)
            watch.write_text(json.dumps(snapshot), encoding="utf-8")
            station = SiteStation(watch, log)
            self.assertEqual(station.state_frame(), b"AW1 STATE 23 6 pending\n")
            self.assertTrue(station.decorate(station.read_watch())["events"][1]["site_pending"])
            station.handle_line(b"AW1 READY\r")
            station.handle_line(b"AW1 ACK 23 7")
            self.assertFalse(log.exists())
            self.assertFalse(station.reception()["last_ack"]["accepted"])
            station.handle_line(b"AW1 ACK 23 6")
            station.handle_line(b"AW1 ACK 23 6")
            self.assertEqual(json.loads(log.read_text(encoding="utf-8")), [[23, 6]])
            reception = station.reception()
            self.assertTrue(reception["online"])
            self.assertEqual(reception["received"], 4)
            self.assertEqual(reception["frames"][0], dict(number=4, line="AW1 ACK 23 6"))
            self.assertEqual(reception["last_ack"], dict(session=23, event_id=6, accepted=True))
            restored = SiteStation(watch, log)
            self.assertEqual(restored.state_frame(), b"AW1 STATE 23 6 confirmed\n")
            event = restored.decorate(restored.read_watch())["events"][1]
            self.assertTrue(event["site_confirmed"])
            self.assertFalse(event["site_pending"])

    def test_previous_session_and_stale_snapshot_cannot_receive_acknowledgements(self):
        with tempfile.TemporaryDirectory() as directory:
            watch = Path(directory) / "watch.json"
            log = Path(directory) / "confirmed.json"
            station = SiteStation(watch, log)
            snapshot = dict(running=True, latest=dict(session=25, state="occupied"),
                            latest_at=time.time(), events=[dict(kind="intrusion", session=24, event_id=2)])
            watch.write_text(json.dumps(snapshot), encoding="utf-8")
            station.handle_line(b"AW1 ACK 24 2")
            self.assertFalse(log.exists())
            snapshot["events"][0]["session"] = 25
            snapshot["latest_at"] -= 10
            watch.write_text(json.dumps(snapshot), encoding="utf-8")
            station.handle_line(b"AW1 ACK 25 2")
            self.assertFalse(log.exists())
            self.assertEqual(station.state_frame(), b"AW1 STATE 0 0 offline\n")
            self.assertFalse(station.decorate(station.read_watch())["events"][0]["site_pending"])

    def test_delayed_receipt_survives_gateway_restart_and_start_of_new_session(self):
        with tempfile.TemporaryDirectory() as directory:
            watch = Path(directory) / "watch.json"
            log = Path(directory) / "confirmed.json"
            event = dict(kind="intrusion", session=23, event_id=6)
            snapshot = dict(running=True, latest=dict(session=23, state="occupied"),
                            latest_at=time.time(), events=[event])
            watch.write_text(json.dumps(snapshot), encoding="utf-8")
            station = SiteStation(watch, log)
            self.assertEqual(station.state_frame(reliable=True), b"AW2 STATE 23 6 pending\n")
            snapshot["latest"]["session"] = 24
            snapshot["latest_at"] -= 10
            watch.write_text(json.dumps(snapshot), encoding="utf-8")
            resumed = SiteStation(watch, log)
            self.assertIsNone(resumed.handle_line(b"AW2 ACK 23 7"))
            self.assertEqual(resumed.handle_line(b"AW2 ACK 23 6"), b"AW2 OK 23 6\n")
            self.assertEqual(resumed.handle_line(b"AW2 ACK 23 6"), b"AW2 OK 23 6\n")
            self.assertTrue(SiteStation(watch, log).decorate(snapshot)["events"][0]["site_confirmed"])

    def test_watch_matches_each_intrusion_to_its_own_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "watch.json"
            station = SiteStation(path, Path(directory) / "confirmed.json")

            def event(kind, event_id, session=23):
                state = "occupied" if kind == "intrusion" else "clear"
                return dict(kind=kind, state=state, session=session, event_id=event_id)

            events = [event("restored", 2, session=24),
                      event("intrusion", 7), event("restored", 6),
                      event("intrusion", 5), event("baseline", 4),
                      event("intrusion", 3)]
            snapshot = dict(running=True, latest=events[0], latest_at=100, events=events)
            path.write_text(json.dumps(snapshot), encoding="utf-8")

            result = watch_response("east", "East", station, 101)
            self.assertEqual(result["monitoring_status"], "live")
            self.assertEqual([row["recovery_event_id"] for row in result["events"]
                              if row["kind"] == "intrusion"], [None, 6, None])
            self.assertEqual(watch_response("east", "East", station, 104)["monitoring_status"], "stale")

            snapshot["running"] = False
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            self.assertEqual(watch_response("east", "East", station, 101)["monitoring_status"], "stopped")
            path.write_text('{"running":true,"events":null}', encoding="utf-8")
            unavailable = watch_response("east", "East", station, 101)
            self.assertEqual(unavailable["monitoring_status"], "unavailable")
            self.assertEqual(unavailable["events"], [])

    def test_zone_http_routes_and_receipts_do_not_leak_between_zones(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "zones.json"
            config.write_text(json.dumps([
                dict(id=key, name=key.capitalize(), watch=key + ".json", confirmations=key + "-acks.json")
                for key in ("east", "west")]), encoding="utf-8")
            event = dict(kind="intrusion", session=9, event_id=4)
            for zone in ("east", "west"):
                state = dict(running=True, latest=dict(session=9, state="occupied"),
                             latest_at=time.time(), events=[event], zone_label=zone)
                (root / (zone + ".json")).write_text(json.dumps(state), encoding="utf-8")
            with Server(("127.0.0.1", 0), Handler) as server:
                server.zones = load_zones(config)
                server.default_zone = "east"
                _, east = server.zones["east"]
                _, west = server.zones["west"]
                east.state_frame(reliable=True)
                self.assertIsNone(west.handle_line(b"AW2 ACK 9 4"))
                self.assertEqual(east.handle_line(b"AW2 ACK 9 4"), b"AW2 OK 9 4\n")
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                base = "http://127.0.0.1:%d" % server.server_port
                try:
                    with urlopen(base + "/api/zones") as response:
                        names = json.load(response)
                    self.assertEqual(names["default"], "east")
                    self.assertEqual(names["zones"][0]["monitoring_status"], "live")
                    self.assertEqual([row["pending"] for row in names["zones"]], [False, True])
                    with urlopen(base + "/api/watch") as response:
                        east_watch = json.load(response)
                        self.assertEqual(east_watch["zone"], "east")
                        self.assertTrue(east_watch["events"][0]["site_confirmed"])
                    with urlopen(base + "/api/watch?zone=west") as response:
                        self.assertFalse(json.load(response)["events"][0]["site_confirmed"])
                    with urlopen(base + "/api/station?zone=west") as response:
                        self.assertEqual(json.load(response)["zone"], "west")
                    with self.assertRaises(HTTPError) as failure:
                        urlopen(base + "/api/watch?zone=unknown")
                    self.assertEqual(failure.exception.code, 404)
                finally:
                    server.shutdown()
                    worker.join()
