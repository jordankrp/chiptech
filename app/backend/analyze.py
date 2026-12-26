"""Offline diagnosis: replay a recording through oee.py.

    uv run python analyze.py recordings/baseline.jsonl [--line line8] [--window-min 5]
    uv run python analyze.py recordings/baseline.jsonl --compare

Default: compare one line against the fleet, using only the baseline (messages before the
first command sent). --compare: split the recording at every command sent ("out" line) and
show the line before and after each one, next to the rest of the fleet as a control group.

Safe to run while the recording is still being written.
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


def new_period(command: dict | None) -> dict:
    return {
        "command": command,  # the "out" record that started this period, None for the baseline
        "states": defaultdict(list),
        "samples": defaultdict(list),
        "sensors": defaultdict(list),
        "segments": [],  # (start, end) stretches without recording gaps
    }


def load(path: str) -> list[dict]:
    """Split the recording into periods: [baseline, after command 1, after command 2, ...]."""
    periods = [new_period(None)]
    seg_start = last_rx = last_at = None

    with open(path) as file:
        for line in file:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # half-written last line while recording
            if record["dir"] == "out":
                if seg_start is not None:
                    periods[-1]["segments"].append((seg_start, last_at))
                periods.append(new_period(record))
                seg_start = last_rx = last_at = None
                continue
            rx = datetime.fromisoformat(record["rx"])
            data = record["data"]
            at = datetime.fromisoformat(data["timestamp"].replace("Z", "+00:00"))

            if last_rx is None or rx - last_rx > GAP:
                if seg_start is not None:
                    periods[-1]["segments"].append((seg_start, last_at))
                seg_start = at
            last_rx, last_at = rx, max(at, last_at or at)

            key = (data["lineId"], data["machineType"])
            if record["topic"].endswith("/state"):
                periods[-1]["states"][key].append(StateEvent(at=at, state=data["state"]))
            else:
                sample = Sample(at=at, throughput=data["sensors"]["throughput"])
                periods[-1]["samples"][key].append(sample)
                periods[-1]["sensors"][key].append(data["sensors"])

    if seg_start is not None:
        periods[-1]["segments"].append((seg_start, last_at))
    for period in periods:
        for history in (*period["states"].values(), *period["samples"].values()):
            history.sort(key=lambda x: x.at)
    return periods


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
        "_maint n": len(episodes["maintenance"]),
        "_fault n": len(episodes["fault"]),
        "_hours": hours,
    }


def pooled_line(stats: dict, line: str) -> tuple:
    """Line (A, P, Q, OEE) from pooled machine stats: min A, average P, product Q."""
    a = [stats[(line, t)]["A"] for t in MACHINE_TYPES]
    p = [stats[(line, t)]["P"] for t in MACHINE_TYPES]
    q = [stats[(line, t)]["Q"] for t in MACHINE_TYPES]
    la = min(a) if None not in a else None
    lp = statistics.fmean(p) if None not in p else None
    lq = math.prod(q) if None not in q else None
    return la, lp, lq, (la * lp * lq if None not in (la, lp, lq) else None)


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
    parser.add_argument("--compare", action="store_true", help="before/after each command")
    args = parser.parse_args()
    window = timedelta(minutes=args.window_min)

    periods = load(args.path)
    if args.compare:
        compare(periods, args.line)
        return

    baseline = periods[0]
    states, samples, sensors = baseline["states"], baseline["samples"], baseline["sensors"]
    segments = [(s, e) for s, e in baseline["segments"] if e - s >= window]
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
        la, lp, lq, loee = pooled_line(stats, line)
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
        rows = [k for k in stats[(args.line, t)] if not k.startswith("_")]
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


def compare(periods: list[dict], target: str) -> None:
    """Target line before/after every command, with the other lines as a control group."""
    summaries = []
    for i, period in enumerate(periods):
        segments = [(s, e) for s, e in period["segments"] if e > s]
        minutes = sum((e - s).total_seconds() for s, e in segments) / 60
        if not segments:
            continue
        lines = sorted({line for line, _ in period["states"]}, key=lambda x: int(x[4:]))
        stats = {
            (line, t): machine_stats(t, period["states"][(line, t)], period["samples"][(line, t)],
                                     segments)
            for line in lines
            for t in MACHINE_TYPES
        }
        cmd = period["command"]
        label = "baseline" if cmd is None else (
            f"{cmd['rx'][11:16]} UTC {cmd['topic'].split('/')[2]} {json.dumps(cmd['data'])}"
        )
        fleet = [o for line in lines if line != target if (o := pooled_line(stats, line)[3])]
        summaries.append({
            "i": i, "label": label, "minutes": minutes, "stats": stats, "period": period,
            "line": pooled_line(stats, target) if target in lines else (None,) * 4,
            "fleet": statistics.fmean(fleet) if fleet else None,
        })

    print("Periods (split at every command sent):")
    for s in summaries:
        print(f"  [{s['i']}] {s['minutes']:5.0f} min  {s['label']}")

    print(f"\n1. {target} per period, with the other lines' average OEE as a control")
    print(f"  {'period':>6} {'min':>5} {'A':>7} {'P':>7} {'Q':>7} {'OEE':>7} {'fleet OEE':>10}")
    for s in summaries:
        a, p, q, o = s["line"]
        print(f"  {s['i']:>6} {s['minutes']:5.0f} {fmt(a, 7)} {fmt(p, 7)} {fmt(q, 7)} {fmt(o, 7)} "
              f"{fmt(s['fleet'], 10)}")

    print(f"\n2. {target} performance per machine (running throughput / ideal), fleet = other lines")
    print(f"  {'period':>6} " + " ".join(f"{t:>12}" for t in MACHINE_TYPES))
    for s in summaries:
        cells = []
        for t in MACHINE_TYPES:
            mine = s["stats"][(target, t)]["P"]
            fleet = [v for (line, mt), st in s["stats"].items()
                     if mt == t and line != target if (v := st["P"]) is not None]
            fleet_p = statistics.fmean(fleet) if fleet else None
            cells.append(f"{fmt(mine, 5)} ({fmt(fleet_p, 4).strip()})".rjust(12))
        print(f"  {s['i']:>6} " + " ".join(cells))

    print(f"\n3. {target} downtime per machine: count and start-to-start interval")
    print("   (a fixed interval means scheduled maintenance, independent of settings)")
    for t in MACHINE_TYPES:
        starts = sorted((
            e for s in summaries for e in s["period"]["states"][(target, t)]
            if e.state in DOWNTIME_STATES
        ), key=lambda e: e.at)
        if not starts:
            continue
        print(f"\n  {t}")
        print(f"  {'period':>6} {'A':>7} {'maint':>6} {'fault':>6}")
        for s in summaries:
            m = s["stats"][(target, t)]
            print(f"  {s['i']:>6} {fmt(m['A'], 7)} {m['_maint n']:>6} {m['_fault n']:>6}")
        for kind in sorted({e.state for e in starts}):
            times = [e.at for e in starts if e.state == kind]
            gaps = [round((b - a).total_seconds()) for a, b in zip(times, times[1:])
                    if b - a < timedelta(hours=1)]
            if gaps:
                print(f"  {kind} intervals (s): min {min(gaps)}, median "
                      f"{statistics.median(gaps):.0f}, max {max(gaps)}  (n={len(gaps)})")

    print(f"\n4. Sensor averages of each commanded {target} machine, per period")
    commanded = sorted({s["period"]["command"]["topic"].split("/")[2]
                        for s in summaries if s["period"]["command"]})
    for t in commanded:
        names = sorted({k for s in summaries for r in s["period"]["sensors"][(target, t)] for k in r})
        print(f"\n  {t}")
        print(f"  {'period':>6} " + " ".join(f"{n[:12]:>12}" for n in names))
        for s in summaries:
            readings = s["period"]["sensors"][(target, t)]
            means = [statistics.fmean(v) if (v := [r[n] for r in readings if n in r]) else None
                     for n in names]
            print(f"  {s['i']:>6} " + " ".join(fmt(m, 12) for m in means))


if __name__ == "__main__":
    main()
