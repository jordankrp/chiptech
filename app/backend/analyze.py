"""Offline diagnosis: replay a recording through oee.py and compare one line against the fleet.

    uv run python analyze.py recordings/baseline.jsonl [--line line8] [--window-min 5]

Safe to run while the recording is still being written. Only "in" messages before the first
command sent ("out") are used, so the result is always a clean pre-change baseline.
"""

import argparse
import json
import math
import statistics
from collections import defaultdict
from datetime import datetime, timedelta

from factory import DOWNTIME_STATES, IDEAL_THROUGHPUT, MACHINE_TYPES
from oee import (
    Sample,
    StateEvent,
    availability,
    cycle_counts,
    line_oee,
    machine_oee,
    state_durations,
)

GAP = timedelta(seconds=30)  # silence longer than this splits the recording into segments


def load(path: str):
    """Return per-machine states, samples, sensor readings, and the list of (start, end) segments."""
    states, samples, sensors = defaultdict(list), defaultdict(list), defaultdict(list)
    segments, seg_start, last_rx, last_at = [], None, None, None

    with open(path) as file:
        for line in file:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # half-written last line while recording
            if record["dir"] == "out":
                break
            rx = datetime.fromisoformat(record["rx"])
            data = record["data"]
            at = datetime.fromisoformat(data["timestamp"].replace("Z", "+00:00"))

            if last_rx is None or rx - last_rx > GAP:
                if seg_start is not None:
                    segments.append((seg_start, last_at))
                seg_start = at
            last_rx, last_at = rx, max(at, last_at or at)

            key = (data["lineId"], data["machineType"])
            if record["topic"].endswith("/state"):
                states[key].append(StateEvent(at=at, state=data["state"]))
            else:
                samples[key].append(Sample(at=at, throughput=data["sensors"]["throughput"]))
                sensors[key].append(data["sensors"])

    if seg_start is not None:
        segments.append((seg_start, last_at))
    for history in (*states.values(), *samples.values()):
        history.sort(key=lambda x: x.at)
    return states, samples, sensors, segments


def in_segment(items, start, end):
    return [x for x in items if start <= x.at <= end]


def machine_stats(machine_type, states, samples, segments) -> dict:
    """Pooled A/P/Q over all segments, plus downtime episode counts and durations."""
    durations, good, bad, hours = defaultdict(float), 0, 0, 0.0
    episodes = defaultdict(list)  # state -> list of episode lengths in seconds

    for start, end in segments:
        seg_states = in_segment(states, start, end)
        for state, seconds in state_durations(seg_states, start, end).items():
            durations[state] += seconds
        g, b = cycle_counts(seg_states, start, end)
        good, bad = good + g, bad + b
        hours += (end - start).total_seconds() / 3600
        for this, nxt in zip(seg_states, seg_states[1:]):
            if this.state in DOWNTIME_STATES:
                episodes[this.state].append((nxt.at - this.at).total_seconds())

    running = [s.throughput for s in samples if s.throughput > 0]
    a = availability(dict(durations))
    p = statistics.fmean(running) / IDEAL_THROUGHPUT[machine_type] if running else None
    q = good / (good + bad) if good + bad else None
    return {
        "A": a,
        "P": p,
        "Q": q,
        "OEE": a * p * q if None not in (a, p, q) else None,
        "fault/h": len(episodes["fault"]) / hours if hours else None,
        "maint/h": len(episodes["maintenance"]) / hours if hours else None,
        "fault s": statistics.fmean(episodes["fault"]) if episodes["fault"] else None,
        "maint s": statistics.fmean(episodes["maintenance"]) if episodes["maintenance"] else None,
        "cycles/h": (good + bad) / hours if hours else None,
    }


def line_windows(line_id, states, samples, segments, window):
    """Line OEE over consecutive non-overlapping windows: shows how noisy one window is."""
    values = []
    for start, end in segments:
        now = start + window
        while now <= end:
            machines = {
                t: machine_oee(t, states[(line_id, t)], samples[(line_id, t)], now, window)
                for t in MACHINE_TYPES
                if (line_id, t) in states
            }
            result = line_oee(machines)
            if result.oee is not None:
                values.append(result.oee)
            now += window
    return values


def fmt(value, width=8):
    if value is None:
        return "—".rjust(width)
    return f"{value:{width}.3f}" if abs(value) < 100 else f"{value:{width}.0f}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path")
    parser.add_argument("--line", default="line8")
    parser.add_argument("--window-min", type=float, default=5)
    args = parser.parse_args()
    window = timedelta(minutes=args.window_min)

    states, samples, sensors, segments = load(args.path)
    segments = [(s, e) for s, e in segments if e - s >= window]
    total_min = sum((e - s).total_seconds() for s, e in segments) / 60
    lines = sorted({line for line, _ in states}, key=lambda x: int(x.removeprefix("line")))

    print(f"Recording: {len(segments)} segment(s) of >= {args.window_min:g} min, {total_min:.0f} min total")
    for s, e in segments:
        print(f"  {s:%Y-%m-%d %H:%M} -> {e:%H:%M} UTC  ({(e - s).total_seconds() / 60:.0f} min)")

    # --- 1. Line ranking (pooled over the whole recording) -----------------------------------
    stats = {
        (line, t): machine_stats(t, states[(line, t)], samples[(line, t)], segments)
        for line in lines
        for t in MACHINE_TYPES
    }
    print(f"\n1. Line OEE, pooled over the recording   (window spread = {args.window_min:g}-min windows)")
    print(f"{'line':>7} {'A':>8} {'P':>8} {'Q':>8} {'OEE':>8}   window mean ± sd  (n)")
    ranking = []
    for line in lines:
        ms = [stats[(line, t)] for t in MACHINE_TYPES]
        a = [m["A"] for m in ms]
        p = [m["P"] for m in ms]
        q = [m["Q"] for m in ms]
        la = min(a) if None not in a else None
        lp = statistics.fmean(p) if None not in p else None
        lq = math.prod(q) if None not in q else None
        loee = la * lp * lq if None not in (la, lp, lq) else None
        ranking.append((loee if loee is not None else -1, line, la, lp, lq, loee))
    for _, line, la, lp, lq, loee in sorted(ranking):
        w = line_windows(line, states, samples, segments, window)
        spread = f"{statistics.fmean(w):.3f} ± {statistics.pstdev(w):.3f}  ({len(w)})" if w else "—"
        mark = "  <==" if line == args.line else ""
        print(f"{line:>7} {fmt(la)} {fmt(lp)} {fmt(lq)} {fmt(loee)}   {spread}{mark}")

    # --- 2. Per machine: target line vs the other lines -------------------------------------
    print(f"\n2. {args.line} vs the other {len(lines) - 1} lines, per machine")
    print("   flag: '!!' outside the others' min..max, '!' more than 2 sd from their mean")
    for t in MACHINE_TYPES:
        print(f"\n  {t}")
        print(f"  {'metric':<18} {args.line:>9} {'others':>9} {'sd':>8} {'min':>9} {'max':>9}")
        rows = list(stats[(args.line, t)].keys())
        sensor_names = sorted({k for r in sensors[(args.line, t)] for k in r})
        for metric in rows + sensor_names:
            def value(line):
                if metric in rows:
                    return stats[(line, t)][metric]
                readings = [r[metric] for r in sensors[(line, t)] if metric in r]
                return statistics.fmean(readings) if readings else None

            mine = value(args.line)
            others = [v for line in lines if line != args.line if (v := value(line)) is not None]
            if mine is None or len(others) < 2:
                print(f"  {metric:<18} {fmt(mine, 9)}")
                continue
            mean, sd = statistics.fmean(others), statistics.pstdev(others)
            flag = ""
            if not min(others) <= mine <= max(others):
                flag = " !!"
            elif sd and abs(mine - mean) > 2 * sd:
                flag = " !"
            print(
                f"  {metric:<18} {fmt(mine, 9)} {fmt(mean, 9)} {fmt(sd, 8)} "
                f"{fmt(min(others), 9)} {fmt(max(others), 9)}{flag}"
            )


if __name__ == "__main__":
    main()
