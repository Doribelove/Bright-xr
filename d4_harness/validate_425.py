"""Compare replay results with the independently reviewed 425 frame sets."""

import argparse
from datetime import datetime
import json
from pathlib import Path

from detector import INSTRUCTION


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_events(folder):
    rows = [json.loads(line) for line in (folder / "transitions.jsonl").read_text(encoding="utf-8").splitlines()]
    return [(code, row["t"], row["localTime"]) for row in rows for code in row["events"]]


def verify_outputs(pack, outputs):
    annotations = pack / "harness-validation" / "ground-truth.json" if pack is not None else Path(__file__).resolve().parent / "validation" / "ground-truth.json"
    truth = load(annotations)
    annotated = {c["coverage"]: c for c in truth["clips"]}
    fold = annotated["complete_fold_sequence"]
    expected_ranges = {
        "side_grip": ("contact", "lift"),
        "lift": ("contact", "turn"),
        "turn": ("lift", "before_release"),
        "release": ("before_release", "after_release"),
        "settle": ("before_release", "settled"),
    }
    def ref(which):
        return datetime.fromisoformat(fold["frame_sets"][which]["head"]["received_at"]).timestamp()

    checks = []
    for name in ("fold", "full", "end-only", "no-run"):
        folder = outputs / name
        s = load(folder / "summary.json")
        events = read_events(folder)
        failures = []
        if name in ("fold", "full"):
            if s["recording"] != fold["clip_dir"]:
                failures.append("录像与人工标注不符")
            event_names = [event for event, _, _ in events]
            for code, (a, b) in expected_ranges.items():
                hits = [t for event, t, _ in events if event == code]
                if len(hits) != 1 or not ref(a) <= hits[0] <= ref(b):
                    failures.append(f"{code} 不在对应人工取证窗口内或出现次数异常")
            if [code for code in event_names if code in expected_ranges] != list(expected_ranges):
                failures.append("过程事件顺序与人工取证不符")
        else:
            if name == "end-only" and s["recording"] != annotated["terminal_state_only"]["clip_dir"]:
                failures.append("末态录像不匹配")
            if name == "no-run" and s["recording"] != "local-observation-20261127202145-1OjjPI":
                failures.append("人工铺布对照片不匹配")
            if any(event in (*expected_ranges, "to_flip", "to_place", "complete") for event, _, _ in events):
                failures.append("在对照片中报告了动作")
        if s["finalStage"] != "夹角" or any(e in ("to_flip", "to_place", "complete") for e, _, _ in events):
            failures.append("严格工单错误放行")
        if s["instruction"] != INSTRUCTION:
            failures.append("原始指令不匹配")
        if s["idleGroupsSkipped"] or s["idleFps"] != "all":
            failures.append("验证需要逐组分析")
        checks.append({"report": name, "recording": s["recording"], "groups": s["groupsProcessed"],
                       "events": [{"event": e, "time": t} for e, _, t in events],
                       "passed": not failures, "failures": failures})
    return {"case": "D4 Case 1", "instruction": INSTRUCTION, "recordings": len({c["recording"] for c in checks}),
            "checks": checks, "passed": all(c["passed"] for c in checks)}


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--pack", type=Path, help="读取原采集目录中的人工标注；默认使用仓库中的标注")
    cli.add_argument("--outputs", type=Path, default=here / "validation")
    args = cli.parse_args()
    result = verify_outputs(args.pack, args.outputs)
    (args.outputs / "comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for c in result["checks"]:
        print(f"{c['report']}  {c['groups']}  {'OK' if c['passed'] else c['failures']}")
    raise SystemExit(0 if result["passed"] else 1)
