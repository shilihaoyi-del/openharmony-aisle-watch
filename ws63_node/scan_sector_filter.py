#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Crop a raw LaserScan to a configurable forward sector for SLAM mapping.

Keeps the original array length and metadata; out-of-sector beams are set to
+inf so hector_mapping skips them without raycasting (no spurious obstacle and
no free-space clearing).  In-sector beams keep their original value, including
any original invalid returns (NaN/inf) so a missing return is not turned into a
range-maximum "clear".
"""
from __future__ import print_function

import argparse
import math

import rospy
from sensor_msgs.msg import LaserScan


def normalize(angle_deg):
    return ((angle_deg + 180.0) % 360.0) - 180.0


def filter_scan(msg, center_deg, half_deg):
    out = LaserScan()
    out.header = msg.header
    out.angle_min = msg.angle_min
    out.angle_max = msg.angle_max
    out.angle_increment = msg.angle_increment
    out.time_increment = msg.time_increment
    out.scan_time = msg.scan_time
    out.range_min = msg.range_min
    out.range_max = msg.range_max
    out.intensities = list(msg.intensities) if msg.intensities else []

    n = len(msg.ranges)
    out.ranges = [float("inf")] * n
    if msg.angle_increment == 0:
        return out, 0

    amin = math.degrees(msg.angle_min)
    ainc = math.degrees(msg.angle_increment)
    kept = 0
    for i in range(n):
        beam = amin + i * ainc
        delta = normalize(beam - center_deg)
        if abs(delta) <= half_deg:
            out.ranges[i] = msg.ranges[i]
            kept += 1
    return out, kept


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="/scan")
    parser.add_argument("--output", default="/scan_slam_front")
    parser.add_argument("--center", type=float, default=175.0)
    parser.add_argument("--width", type=float, default=150.0)
    args = parser.parse_args()

    center = normalize(args.center)
    half = args.width / 2.0
    lo = normalize(center - half)
    hi = normalize(center + half)

    rospy.init_node("scan_sector_filter", anonymous=True)
    rospy.loginfo("scan_sector_filter: %s -> %s center=%.2f deg width=%.1f deg "
                  "(sector %.1f .. %.1f deg)", args.input, args.output,
                  center, args.width, lo, hi)

    pub = rospy.Publisher(args.output, LaserScan, queue_size=2)
    stats = {"kept": 0, "total": 0}

    def callback(msg):
        filtered, kept = filter_scan(msg, center, half)
        stats["kept"] = kept
        stats["total"] = len(msg.ranges)
        pub.publish(filtered)

    sub = rospy.Subscriber(args.input, LaserScan, callback, queue_size=4)

    timer = rospy.Timer(rospy.Duration(5.0), lambda _e: rospy.loginfo(
        "scan_sector_filter: kept %d / %d beams (%.1f%%)",
        stats["kept"], stats["total"],
        100.0 * stats["kept"] / stats["total"] if stats["total"] else 0.0))

    rospy.spin()


if __name__ == "__main__":
    main()
