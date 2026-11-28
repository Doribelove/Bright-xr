"""Reproduce the 20:40 Case 4 recovery decisions in mint-replay.json from three camera streams.

Run python d1_harness/replay_case4_recovery.py from a checkout with the D1 recordings.
The optional --data-root is the directory containing field_pack and d1_harness.
Results are written to stdout. The published report supplies comparison values after replay.
"""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path

from case3_counts import Case3Scene
from delivery_recovery import DeliveryRecovery
from dual_replay import groups, iso
from return_surface import ReturnSurface
from rsi_vision import inspect_front
from work_order import Case3Gate


CAPTURES = ("local-observation-20261128203202-07DxVq", "local-observation-20261128204228-JaFJMq")
REPORT = Path("d1_harness/runs/20261128-203912-c4-8f5tjmb5/mint-replay.json")
START = datetime.fromisoformat("2026-11-28T20:39:52+08:00").timestamp()
END = datetime.fromisoformat("2026-11-28T20:45:30.236+08:00").timestamp()


def replay(root):
    gate = Case3Gate()
    recovery = DeliveryRecovery(4)
    surface = ReturnSurface()
    counts = Counter()
    active = free_groups = 0
    initial = first_plan = None
    blue_start = last_blue = stable_blue = None
    for name in CAPTURES:
        folder = root / "field_pack/425_d4" / name
        with (folder / "samples.jsonl").open(encoding="utf-8") as samples:
            for received, state, group in groups(json.loads(line) for line in samples):
                stamp = min(t for t, _ in group)
                if not START <= stamp <= END or state not in (0, 3, 5):
                    continue
                if active and state != 3:
                    continue
                paths = [folder / row["file"] for _, row in group]
                images = [path.read_bytes() for path in paths]
                head = inspect_front(images[0], occupied_bowls=True)
                scene = Case3Scene.from_views(head, images[1:], read_grippers=True,
                                              case4_head=images[0], correction_head=images[0])
                if state != 3:
                    if scene.stock()[0] == (0, 0):
                        initial = head, images[0]
                    continue
                if not active and initial is not None:
                    surface.learn(*initial)
                active += 1
                if scene.bowls["mint"].lower.get("blue", 0) >= 2:
                    if last_blue is None or stamp - last_blue > .65:
                        blue_start = stamp
                    if stable_blue is None and stamp - blue_start >= 1:
                        stable_blue = {"source": iso(stamp), "received": iso(received)}
                    last_blue = stamp
                else:
                    last_blue = None
                fault = gate.update(stamp, head, scene, motion=False)
                free, released = surface.observe(head, images[0], scene.grasps, recovery.plan)
                free_groups += bool(free)
                event = recovery.update(stamp, scene.report(), fault=fault,
                                        table_available=bool(free), table_released=released)
                if event:
                    counts[event["event"]] += 1
                    if event["event"] == "plan":
                        surface.reserved = free
                        if first_plan is None:
                            first_plan = {"source_time": iso(stamp), "received_time": iso(received),
                                          "policy_event": event,
                                          "frames": [path.relative_to(root).as_posix() for path in paths]}
    return {"active_triplets": active, "triplets_with_observed_return_site": free_groups,
            "stable_mint_blue_minimum_2": stable_blue, "first_plan": first_plan,
            "events_count": dict(counts), "verified_transfers": counts["verified"]}


def matches_report(result, report):
    recovery = report["recovery"]
    expected_blue = report["second_blue_comparison"]
    blue = result["stable_mint_blue_minimum_2"]
    plan = result["first_plan"]
    expected_plan = recovery["first_plan"]
    return {
        "active_triplets": result["active_triplets"] == recovery["active_triplets"],
        "return_sites": result["triplets_with_observed_return_site"] == recovery["triplets_with_observed_return_site"],
        "two_blue_source": bool(blue and blue["source"][11:23] == expected_blue["revised_first_stable_source"]),
        "two_blue_received": bool(blue and blue["received"][11:23] == expected_blue["revised_first_stable_received"]),
        "first_plan": bool(plan and plan["source_time"] == expected_plan["source_time"]
                           and plan["policy_event"] == expected_plan["policy_event"]),
        "event_counts": result["events_count"] == recovery["events_count"],
        "verified_transfers": result["verified_transfers"] == recovery["recorded_verified_transfers"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    root = args.data_root.resolve()
    try:
        result = replay(root)
        report = json.loads((root / REPORT).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Cannot read Case 4 evidence: {exc}\n")
    result["matches_report"] = matches_report(result, report)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if all(result["matches_report"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
