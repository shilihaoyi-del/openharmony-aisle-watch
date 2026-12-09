"""Workspace-safe smoke test for the Jetson handover signoff workflow."""
import json
from pathlib import Path
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ws63_node" / "dashboard"))
from site_station import SiteStation
from server import watch_response


def case_dir(name):
    path = ROOT / "tmp" / "handover-smoke" / name
    path.mkdir(parents=True, exist_ok=True)
    for child in path.iterdir():
        if child.is_file():
            child.unlink()
        elif child.is_dir():
            shutil.rmtree(child)
    return path


def make_complete(path, zone):
    now = time.time()
    events = [
        {"kind": "restored", "state": "clear", "session": 469414747, "event_id": 3,
         "arrived_at": now, "capture_ms": 900},
        {"kind": "intrusion", "state": "occupied", "session": 469414747, "event_id": 2,
         "arrived_at": now - 1, "capture_ms": 800, "first": 42, "count": 3,
         "evidence_mm": [[2460, 1668], [2472, 1634], [2488, 1644]]},
    ]
    watch = path / (zone + ".json")
    confirmations = path / (zone + "-acks.json")
    watch.write_text(json.dumps({"running": True, "latest_at": now,
                                 "latest": events[0], "events": events}), encoding="utf-8")
    confirmations.write_text(json.dumps([[469414747, 2]]), encoding="utf-8")
    return watch, confirmations, now


def main():
    path = case_dir("complete")
    watch, confirmations, now = make_complete(path, "east")
    station = SiteStation(watch, confirmations)
    view = watch_response("east", "East", station, now)
    status = station.signoff_status(view, "east", (469414747, 2), now)
    assert status["eligible"] and not status["signed"]
    first = station.submit_signoff(view, "east", (469414747, 2), now)
    duplicate = station.submit_signoff(view, "east", (469414747, 2), now + 1)
    assert first == duplicate
    restarted = SiteStation(watch, confirmations)
    assert restarted.signoff_status(watch_response("east", "East", restarted, now),
                                     "east", (469414747, 2), now)["signed"]

    missing = case_dir("missing-confirmation")
    watch, confirmations, now = make_complete(missing, "east")
    confirmations.write_text("[]", encoding="utf-8")
    station = SiteStation(watch, confirmations)
    status = station.signoff_status(watch_response("east", "East", station, now),
                                     "east", (469414747, 2), now)
    assert not status["eligible"] and "confirmation" in status["missing"]

    old = case_dir("old-recovery")
    now = time.time()
    events = [
        {"kind": "intrusion", "state": "occupied", "session": 55, "event_id": 4,
         "evidence_mm": [[2000, 1000]], "arrived_at": now},
        {"kind": "restored", "state": "clear", "session": 55, "event_id": 3,
         "arrived_at": now - 1},
        {"kind": "intrusion", "state": "occupied", "session": 55, "event_id": 2,
         "evidence_mm": [[2000, 1000]], "arrived_at": now - 2},
    ]
    watch = old / "watch.json"
    confirmations = old / "acks.json"
    watch.write_text(json.dumps({"running": True, "latest_at": now,
                                 "latest": events[0], "events": events}), encoding="utf-8")
    confirmations.write_text(json.dumps([[55, 4], [55, 2]]), encoding="utf-8")
    station = SiteStation(watch, confirmations)
    view = watch_response("east", "East", station, now)
    current = next(event for event in view["events"] if event["event_id"] == 4)
    previous = next(event for event in view["events"] if event["event_id"] == 2)
    assert current["recovery_event_id"] is None and previous["recovery_event_id"] == 3
    assert "recovery" in station.signoff_status(view, "east", (55, 4), now)["missing"]

    east = case_dir("east")
    west = case_dir("west")
    ew, ea, now = make_complete(east, "east")
    ww, wa, _ = make_complete(west, "west")
    east_station = SiteStation(ew, ea)
    west_station = SiteStation(ww, wa)
    east_view = watch_response("east", "East", east_station, now)
    east_station.submit_signoff(east_view, "east", (469414747, 2), now)
    west_view = watch_response("west", "West", west_station, now)
    assert not west_station.signoff_status(west_view, "west", (469414747, 2), now)["signed"]
    print(json.dumps({"status": "pass", "complete": True, "duplicate": True,
                      "restart": True, "missing_confirmation": True,
                      "old_recovery_blocked": True, "cross_zone_isolated": True}, ensure_ascii=False))


if __name__ == "__main__":
    main()
