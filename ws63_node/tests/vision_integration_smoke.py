#!/usr/bin/env python3
"""Local Jetson↔Atlas contract and persistence smoke test."""

import json
from pathlib import Path
import sys
import tempfile
from threading import Thread
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "tests"))
from server import Handler, Server, load_zones, watch_response
from site_station import SiteStation
from vision import VisionManager, job_id_for
from atlas_mock import Handler as AtlasHandler, MockServer


def wait_for(predicate, timeout=4):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.05)
    raise AssertionError("timed out waiting for condition")


def write_watch(path, events, session=42):
    path.write_text(json.dumps({
        "running": True,
        "latest": {"kind": "intrusion", "state": "occupied", "session": session,
                    "event_id": events[0]["event_id"] if events else 0, "evidence_mm": [[2500, 1200]]},
        "latest_at": time.time(), "events": events
    }), encoding="utf-8")


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        atlas = MockServer(("127.0.0.1", 0), AtlasHandler)
        atlas.jobs, atlas.mode = {}, "success"
        atlas.created = {}
        atlas_thread = Thread(target=atlas.serve_forever, daemon=True)
        atlas_thread.start()
        base_url = "http://127.0.0.1:%d" % atlas.server_port
        watch = root / "east.json"
        log = root / "east-acks.json"
        west_watch = root / "west.json"
        west_log = root / "west-acks.json"
        initial = [{"kind": "intrusion", "state": "occupied", "session": 41, "event_id": 1,
                    "evidence_mm": [[2500, 1200]], "arrived_at": time.time()}]
        write_watch(watch, initial, 41)
        write_watch(west_watch, initial, 41)
        station = SiteStation(watch, log, "off")
        west_station = SiteStation(west_watch, west_log, "off")
        station.vision_config = {"atlas_url": base_url, "camera_profile": "corridor-east",
                                 "evidence_dir": str(root / "evidence"), "timeout_s": 2.0,
                                 "poll_interval_s": .05}
        west_station.vision_config = {"atlas_url": base_url, "camera_profile": "corridor-west",
                                     "evidence_dir": str(root / "west-evidence"), "timeout_s": 2.0,
                                     "poll_interval_s": .05}
        manager = VisionManager({"east": station, "west": west_station},
                                {"east": station.vision_config, "west": west_station.vision_config}, root / "vision.sqlite3",
                                poll_interval=.05, max_attempts=1)
        # Startup history is seeded and must not be submitted.
        manager.start()
        time.sleep(.2)
        assert not atlas.jobs
        event = {"kind": "intrusion", "state": "occupied", "session": 42, "event_id": 7,
                 "first": 12, "count": 3, "evidence_mm": [[2500, 1200]], "arrived_at": time.time()}
        write_watch(watch, [event], 42)
        job = wait_for(lambda: manager.job_record(job_id_for("east", 42, 7)))
        completed = wait_for(lambda: manager.job_record(job["job_id"]) if manager.job_record(job["job_id"])["status"] == "completed" else None)
        assert completed["result"]["conclusion"] == "物品持续占用"
        assert Path(completed["image_path"]).is_file()
        assert len(atlas.jobs) == 1

        # The Jetson HTTP response exposes the same visual result on the original event.
        with Server(("127.0.0.1", 0), Handler) as jetson:
            jetson.zones = {"east": ("East", station)}
            jetson.default_zone = "east"
            jetson.vision_manager = manager
            thread = Thread(target=jetson.serve_forever, daemon=True)
            thread.start()
            base = "http://127.0.0.1:%d" % jetson.server_port
            with urlopen(base + "/api/watch?zone=east") as response:
                payload = json.load(response)
            visual = payload["events"][0]["vision"]
            assert visual["status"] == "completed" and visual["image_url"]
            with urlopen(base + "/api/vision?zone=east&key=42:7") as response:
                assert json.load(response)["job_id"] == job["job_id"]
            with urlopen(base + visual["image_url"]) as response:
                assert response.headers.get("Content-Type", "").startswith("image/")
            jetson.shutdown()
            thread.join()

        # Same event is idempotent; two zones with the same numbers would be separate IDs.
        write_watch(watch, [event, event], 42)
        write_watch(west_watch, [event], 42)
        manager.observe()
        wait_for(lambda: job_id_for("west", 42, 7) in atlas.jobs)
        assert len(atlas.jobs) == 2
        mismatch = {"kind": "intrusion", "state": "occupied", "session": 43, "event_id": 8,
                    "first": 12, "count": 3, "evidence_mm": [[2500, 1200]], "arrived_at": time.time()}
        atlas.mode = "mismatch"
        write_watch(watch, [mismatch], 43)
        mismatch_job = wait_for(lambda: manager.job_record(job_id_for("east", 43, 8)))
        mismatch_done = wait_for(lambda: manager.job_record(mismatch_job["job_id"])
                                 if manager.job_record(mismatch_job["job_id"])["status"] == "failed" else None)
        assert "identity mismatch" in mismatch_done["last_error"]
        image_fail = {"kind": "intrusion", "state": "occupied", "session": 44, "event_id": 9,
                      "first": 12, "count": 3, "evidence_mm": [[2500, 1200]], "arrived_at": time.time()}
        atlas.mode = "image-fail"
        write_watch(watch, [image_fail], 44)
        image_job = wait_for(lambda: manager.job_record(job_id_for("east", 44, 9)))
        image_done = wait_for(lambda: manager.job_record(image_job["job_id"])
                              if manager.job_record(image_job["job_id"])["status"] == "failed" else None)
        assert "keyframe download failed" in image_done["last_error"]
        delayed = {"kind": "intrusion", "state": "occupied", "session": 45, "event_id": 10,
                   "first": 12, "count": 3, "evidence_mm": [[2500, 1200]], "arrived_at": time.time()}
        atlas.mode = "delayed"
        write_watch(watch, [delayed], 45)
        delayed_id = job_id_for("east", 45, 10)
        delayed_done = wait_for(lambda: manager.job_record(delayed_id)
                                if manager.job_record(delayed_id) and manager.job_record(delayed_id)["status"] == "completed"
                                else None, timeout=6)
        assert delayed_done["attempts"] == 0
        manager.close()
        restarted = VisionManager({"east": station, "west": west_station},
                                  {"east": station.vision_config, "west": west_station.vision_config}, root / "vision.sqlite3",
                                  poll_interval=.05)
        assert restarted.job_record(job["job_id"])["status"] == "completed"
        restarted.close()
        atlas.shutdown()
        atlas_thread.join()
        print(json.dumps({"status": "pass", "startup_history_not_replayed": True,
                          "completed_with_keyframe": True, "same_event_idempotent": True,
                          "restart_persistence": True, "identity": ["east", 42, 7],
                          "cross_zone_same_numbers_isolated": True, "mismatched_result_rejected": True,
                          "image_failure_isolated": True, "delayed_running_completed": True}, ensure_ascii=False))


if __name__ == "__main__":
    main()

