"""Check the annotated two-pass 425 run, historical controls and repeatability of a replay."""
import argparse
import hashlib
import json
from pathlib import Path

from detector import INSTRUCTION


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def event_times(folder):
    events = {}
    with (folder / "transitions.jsonl").open(encoding="utf8") as records:
        for line in records:
            row = json.loads(line)
            for event in row["events"]:
                events.setdefault(event, []).append((row["episode"], row["localTime"][11:23]))
    return events


def verify(root):
    windows = {
        "round1": {"side_grip": ("22:52:19", "22:52:21"), "uneven_pickup": ("22:52:21", "22:52:29"),
                   "bunched_release": ("22:53:09", "22:53:12"), "first_fold_candidate": ("22:54:00", "22:54:04")},
        "round2": {"observed_transfer": ("22:56:02", "22:56:08"), "observed_turn": ("22:56:04", "22:56:08"),
                   "observed_release": ("22:56:08", "22:56:09.026")},
        "previous": {"side_grip": ("20:15:08", "20:15:13"), "lift": ("20:15:08", "20:15:15.051"),
                     "turn": ("20:15:13", "20:15:18"), "release": ("20:15:18", "20:15:21.069"),
                     "settle": ("20:15:18", "20:15:23.073")},
    }
    failures = []
    times = {k: event_times(root / k) for k in (*windows, "both", "negative", "terminal")}
    for k, checks in windows.items():
        for event, (start, end) in checks.items():
            seen = times[k].get(event, [])
            if len(seen) != 1 or not start <= seen[0][1] <= end:
                failures.append(f"{k}/{event} outside reviewed window or count")
    for k in ("negative", "terminal"):
        if set(times[k]) - {"discontinuity"}:
            failures.append(f"{k} false action")
    for name, episode in (("round1", 1), ("round2", 2)):
        for event in windows[name]:
            standalone = [t for _, t in times[name].get(event, [])]
            continuous = [t for e, t in times["both"].get(event, []) if e == episode]
            if standalone != continuous:
                failures.append(f"{name}/{event} differs from continuous replay")
    hashes = {k: digest(root / k / "frames.jsonl") for k in ("round2", "round2-repeat")}
    if len(set(hashes.values())) != 1:
        failures.append("same-input frame decisions differ")
    for k in (*times, "round2-repeat"):
        summary = json.loads((root / k / "summary.json").read_text("utf8"))
        if summary["instruction"] != INSTRUCTION:
            failures.append(f"{k} unexpected instruction")
    return {"passed": not failures, "sameInputSha256": hashes, "events": times, "failures": failures}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="包含分段、整段和对照回放的 verified 目录")
    args = parser.parse_args()
    value = verify(args.results)
    (args.results / "verification.json").write_text(json.dumps(value, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
    print("PASS" if value["passed"] else value["failures"])
    raise SystemExit(0 if value["passed"] else 1)
