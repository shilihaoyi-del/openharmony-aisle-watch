import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ws63_node" / "dashboard"))
from site_station import SiteStation
from server import watch_response


class HandoverSignoffTests(unittest.TestCase):
    def make_station(self, directory, zone="east"):
        root = Path(directory)
        watch = root / (zone + ".json")
        confirmations = root / (zone + "-acks.json")
        confirmations.write_text(json.dumps([[469414747, 2]]), encoding="utf-8")
        now = time.time()
        events = [
            {"kind": "restored", "state": "clear", "session": 469414747, "event_id": 3,
             "arrived_at": now, "capture_ms": 900},
            {"kind": "intrusion", "state": "occupied", "session": 469414747, "event_id": 2,
             "arrived_at": now - 1, "capture_ms": 800, "first": 42, "count": 3,
             "evidence_mm": [[2460, 1668], [2472, 1634], [2488, 1644]]},
        ]
        watch.write_text(json.dumps({"running": True, "latest_at": now,
                                     "latest": events[0], "events": events}), encoding="utf-8")
        return SiteStation(watch, confirmations), watch

    def test_complete_event_is_signed_and_survives_restart(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT / "tmp")) as directory:
            station, watch = self.make_station(directory)
            now = time.time()
            decorated = watch_response("east", "East", station, now)
            status = station.signoff_status(decorated, "east", (469414747, 2), now)
            self.assertTrue(status["eligible"])
            first = station.submit_signoff(decorated, "east", (469414747, 2), now)
            duplicate = station.submit_signoff(decorated, "east", (469414747, 2), now + 1)
            self.assertEqual(first, duplicate)
            restarted = SiteStation(station.watch_path, station.path)
            result = restarted.signoff_status(watch_response("east", "East", restarted, now),
                                               "east", (469414747, 2), now)
            self.assertTrue(result["signed"])
            self.assertEqual(result["record"]["measurement"]["evidence_mm"][1], [2472, 1634])

    def test_missing_confirmation_blocks_signoff(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT / "tmp")) as directory:
            station, watch = self.make_station(directory)
            station.path.write_text("[]", encoding="utf-8")
            station.confirmations = []
            now = time.time()
            decorated = watch_response("east", "East", station, now)
            status = station.signoff_status(decorated, "east", (469414747, 2), now)
            self.assertFalse(status["eligible"])
            self.assertIn("confirmation", status["missing"])
            with self.assertRaises(ValueError):
                station.submit_signoff(decorated, "east", (469414747, 2), now)

    def test_old_recovery_does_not_complete_new_alert(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT / "tmp")) as directory:
            root = Path(directory)
            watch_path = root / "watch.json"
            confirmations = root / "acks.json"
            confirmations.write_text(json.dumps([[55, 4], [55, 2]]), encoding="utf-8")
            now = time.time()
            events = [
                {"kind": "intrusion", "state": "occupied", "session": 55, "event_id": 4,
                 "evidence_mm": [[2000, 1000]], "arrived_at": now},
                {"kind": "restored", "state": "clear", "session": 55, "event_id": 3,
                 "arrived_at": now - 1},
                {"kind": "intrusion", "state": "occupied", "session": 55, "event_id": 2,
                 "evidence_mm": [[2000, 1000]], "arrived_at": now - 2},
            ]
            watch_path.write_text(json.dumps({"running": True, "latest_at": now,
                                               "latest": events[0], "events": events}), encoding="utf-8")
            station = SiteStation(watch_path, confirmations)
            result = watch_response("east", "East", station, now)
            current = next(event for event in result["events"] if event["event_id"] == 4)
            old = next(event for event in result["events"] if event["event_id"] == 2)
            self.assertIsNone(current["recovery_event_id"])
            self.assertEqual(old["recovery_event_id"], 3)
            self.assertIn("recovery", station.signoff_status(result, "east", (55, 4), now)["missing"])

    def test_signoff_store_isolated_by_zone(self):
        with tempfile.TemporaryDirectory(dir=str(ROOT / "tmp")) as directory:
            east, east_watch = self.make_station(directory, "east")
            west, west_watch = self.make_station(directory, "west")
            now = time.time()
            east_view = watch_response("east", "East", east, now)
            east.submit_signoff(east_view, "east", (469414747, 2), now)
            west_view = watch_response("west", "West", west, now)
            self.assertFalse(west.signoff_status(west_view, "west", (469414747, 2), now)["signed"])


if __name__ == "__main__":
    unittest.main()
