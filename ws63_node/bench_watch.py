#!/usr/bin/env python3
"""Measure alarm performance against independently labelled monitoring intervals."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import statistics
import struct
import subprocess
import tempfile
import time

from change_gateway import CONFIG, REPORT, WatchStream, decode_change
from fusion_gateway import Decoder, RESET, encode, scan_frame, source_header

ROOT = Path(__file__).resolve().parent


def score(trials, events):
    intervals = sorted(trials, key=lambda trial: trial["start"])
    if not intervals:
        raise ValueError("at least one labelled trial is required")
    keys = set()
    previous_end = -math.inf
    for trial in intervals:
        start, end = trial["start"], trial["end"]
        if (not math.isfinite(start) or not math.isfinite(end) or
                start < previous_end or end <= start or not isinstance(trial["occupied"], bool) or
                not isinstance(trial["condition"], str) or not trial["condition"].strip()):
            raise ValueError("invalid or overlapping trial")
        previous_end = end
    alarms, blind_times = [], []
    for event in sorted(events, key=lambda row: row["arrived_at"]):
        kind = event.get("kind")
        if event.get("test") or kind not in ("intrusion", "blind"):
            continue
        key = (event["session"], event["event_id"])
        if key in keys:
            continue
        keys.add(key)
        if kind == "intrusion":
            alarms.append(event["arrived_at"])
        else:
            blind_times.append(event["arrived_at"])
    assigned = set()
    rows, groups = [], defaultdict(list)
    for trial in intervals:
        start, end = trial["start"], trial["end"]
        indices = [index for index, stamp in enumerate(alarms) if start <= stamp < end]
        assigned.update(indices)
        count = len(indices)
        row = dict(trial, alarm_events=count,
                   false_alarm_events=count if not trial["occupied"] else 0,
                   missed=bool(trial["occupied"] and not count),
                   duplicate_alarm_events=max(0, count - 1) if trial["occupied"] else 0,
                   blind_events=sum(start <= stamp < end for stamp in blind_times),
                   response_ms=round((alarms[indices[0]] - start) * 1000, 1)
                   if trial["occupied"] and count else None)
        rows.append(row)
        groups[trial["condition"]].append(row)
    return dict(total=summarize(rows),
                by_condition={name: summarize(group) for name, group in groups.items()},
                alarms_outside_trials=len(alarms) - len(assigned), trials=rows)


def summarize(rows):
    positives = sum(row["occupied"] for row in rows)
    negatives = len(rows) - positives
    false_trials = sum(row["false_alarm_events"] > 0 for row in rows)
    misses = sum(row["missed"] for row in rows)
    delay = sorted(row["response_ms"] for row in rows if row["response_ms"] is not None)
    return dict(positive_trials=positives, negative_trials=negatives,
                false_alarm_events=sum(row["false_alarm_events"] for row in rows),
                false_alarm_trial_rate=false_trials / negatives if negatives else None,
                missed_trials=misses, miss_rate=misses / positives if positives else None,
                duplicate_alarm_events=sum(row["duplicate_alarm_events"] for row in rows),
                trials_with_blind_event=sum(row["blind_events"] > 0 for row in rows),
                response_median_ms=statistics.median(delay) if delay else None,
                response_p95_ms=delay[math.ceil(.95 * len(delay)) - 1] if delay else None)


def gateway_events(path):
    events = []
    with path.open(encoding="utf-8") as source:
        for line in source:
            if not line.lstrip().startswith("{"):
                continue
            event = json.loads(line)
            if "arrived_at" in event:
                events.append(event)
    return events


@contextmanager
def replay_executable():
    with tempfile.TemporaryDirectory() as folder:
        executable = Path(folder) / ("watch-replay.exe" if os.name == "nt" else "watch-replay")
        subprocess.run([os.environ.get("CC", "cc"), "-std=c99", "-Wall", "-Wextra", "-Werror",
                        "-I", str(ROOT), "-o", str(executable), str(ROOT / "tests/watch_harness.c"),
                        str(ROOT / "fusion.c"), str(ROOT / "change_watch.c")], check=True)
        yield executable


def simulated_trace(executable, session, width, height, behavior, offset):
    # Synthetic 2D ray model. Targets below the horizontal scan plane return no hit.
    scan_height = .4
    angles = [math.radians(-55 + (index + .5) * 110 / 72) for index in range(72)]
    baseline = [round(min(5 / math.cos(angle), width / 2 / abs(math.sin(angle))) * 1000)
                for angle in angles]
    trace, now = [], 0

    def write(frame):
        nonlocal now
        now += 250
        trace.append(struct.pack("<IH", now, len(frame)) + frame)

    def scan(target=None):
        ranges = baseline.copy()
        if target is not None and height >= scan_height:
            for index in range(target - 4, target + 4):
                ranges[index] = min(ranges[index], 900)
        write(scan_frame(False, now + 250, -959931, 26665, 100, 400, 10000, ranges))

    source = source_header(False, session)
    write(encode(RESET, source))
    write(encode(CONFIG, source + struct.pack("<BBH", 12, 48, 3000)))
    for _ in range(10):
        scan()
    start = offset + (now + 250) / 1000
    targets = {"parked": [36] * 8, "brief_walk": [35, 38],
               "stopped_person": [34, 36, 38, 40, 41, 41, 41, 41]}[behavior]
    for target in targets:
        scan(target)
    for _ in range(8):
        scan()
    stream = WatchStream(session)
    result = subprocess.run([str(executable)], input=b"".join(trace), stdout=subprocess.PIPE, check=True)
    reports = []
    for kind, payload in Decoder().feed(result.stdout):
        if kind == REPORT:
            event = stream.accept(payload, offset + decode_change(payload)["uptime_ms"] / 1000)
            if event:
                reports.append(event)
    trial = dict(start=start, end=offset + (now + 250) / 1000, occupied=behavior != "brief_walk",
                 condition="%s/%gm/%gm" % (behavior, width, height), width_m=width,
                 height_m=height, behavior=behavior)
    return trial, reports


def simulate_matrix():
    trials, events = [], []
    with replay_executable() as executable:
        for width in (1.2, 2.4):
            cases = [(.2, "parked"), (.45, "parked"), (.9, "parked"),
                     (1.7, "brief_walk"), (1.7, "stopped_person")]
            for height, behavior in cases:
                case = len(trials)
                trial, reports = simulated_trace(executable, case + 1, width, height, behavior, case * 30)
                trials.append(trial)
                events.extend(reports)
    return dict(score(trials, events), input_kind="synthetic C firmware replay", scan_height_m=.4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command")
    replay = sub.add_parser("simulate", help="run labelled synthetic layouts through the production C detector")
    replay.add_argument("--output", type=Path)
    field = sub.add_parser("score", help="score a recorded gateway session")
    field.add_argument("labels", type=Path)
    field.add_argument("gateway_log", type=Path)
    field.add_argument("--output", type=Path)
    mark = sub.add_parser("mark", help="label one interval using the same clock as the Jetson gateway")
    mark.add_argument("labels", type=Path)
    mark.add_argument("condition")
    mark.add_argument("--occupied", action="store_true")
    args = parser.parse_args()
    if args.command == "mark":
        input("Press Enter at the start of the labelled condition: ")
        start = time.time()
        input("Press Enter after the condition ends: ")
        trial = dict(start=start, end=time.time(), occupied=args.occupied, condition=args.condition)
        with args.labels.open("a", encoding="utf-8") as out:
            print(json.dumps(trial, ensure_ascii=False), file=out)
        return
    if args.command == "simulate":
        report = simulate_matrix()
    elif args.command == "score":
        labels = [json.loads(line) for line in args.labels.read_text(encoding="utf-8").splitlines() if line]
        report = dict(score(labels, gateway_events(args.gateway_log)), input_kind="manually labelled recording")
    else:
        parser.error("choose simulate, score, or mark")
    payload = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
