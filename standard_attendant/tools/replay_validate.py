#!/usr/bin/env python3
"""Validate the standard-edition replay fixture without a device or network."""
import json
from pathlib import Path


def main() -> None:
    project = Path(__file__).resolve().parents[1]
    path = project / "entry/src/main/resources/rawfile/woodboard_replay.json"
    replay = json.loads(path.read_text(encoding="utf-8"))
    watch, station = replay["watch"], replay["station"]
    intrusion = next(event for event in watch["events"] if event["kind"] == "intrusion")
    restored = watch["latest"]
    receipt = station["last_ack"]
    identity = (replay["zone"]["id"], intrusion["session"], intrusion["event_id"])
    assert watch["zone"] == station["zone"] == identity[0]
    assert watch["monitoring_status"] == "replay"
    assert intrusion["kind"] == "intrusion" and intrusion["state"] == "occupied"
    assert len(intrusion["evidence_mm"]) == intrusion["count"]
    assert all(pair[0] > pair[1] for pair in intrusion["evidence_mm"])
    assert (receipt["session"], receipt["event_id"]) == identity[1:]
    assert receipt["protocol"] == "AW1" and receipt["accepted"] is True
    assert intrusion["site_confirmed"] is True
    assert intrusion["handover_eligible"] is True
    assert intrusion["handover_missing"] == []
    assert intrusion["handover_signed"] is False
    assert restored["kind"] == "restored" and restored["state"] == "clear"
    assert restored["session"] == intrusion["session"]
    assert restored["event_id"] == intrusion["recovery_event_id"] > intrusion["event_id"]
    assert restored["arrived_at"] > intrusion["arrived_at"]
    print(json.dumps(dict(status="pass", identity=identity, first_bin=intrusion["first"],
                          evidence_rows=intrusion["count"], receipt="AW1 accepted",
                          recovery_event_id=restored["event_id"]), ensure_ascii=False))


if __name__ == "__main__":
    main()
