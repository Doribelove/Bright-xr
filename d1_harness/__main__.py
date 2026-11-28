import argparse
from collections import deque
from datetime import datetime
import json
from pathlib import Path
import sys

from work_order import CASES, Case2Start, Stable, grade, inventory, protected_match, steps


def case3_triplets(directory):
    """Use the same three-camera source-time and arrival-age limits as the live feed."""
    from field import triplet
    from work_order import CASE3_ACTIVE_FRAME_INTERVAL

    lanes = {name: deque(maxlen=12) for name in ("head", "left", "right")}
    last = float("-inf")
    state = last_state_at = idle_since = None
    with (directory / "samples.jsonl").open(encoding="utf-8") as samples:
        for raw in samples:
            sample = json.loads(raw)
            lane = sample["stream"]
            if lane == "inference":
                received = datetime.fromisoformat(sample["rxUtc"].replace("Z", "+00:00")).timestamp()
                state = sample["state"]
                if state not in (0, 5):
                    idle_since = None
                elif idle_since is None or received-last_state_at > 2:
                    idle_since = received
                last_state_at = received
                continue
            if lane not in lanes or not sample.get("sourceFresh"):
                continue
            source = sample["sourceStamp"]
            stamp = source["sec"] + source["nanosec"] * 1e-9
            lanes[lane].append((stamp, sample["file"]))
            received = stamp + sample["sourceAgeMs"] / 1000
            group = triplet(lanes, received, last)
            fresh_state = state if last_state_at is not None and received-last_state_at <= 2 else None
            interval = CASE3_ACTIVE_FRAME_INTERVAL if fresh_state == 3 else .2
            if group is None or min(member[0] for member in group) < last + interval:
                continue
            last = max(member[0] for member in group)
            stamp = min(member[0] for member in group)
            idle = (fresh_state in (0,5) and last_state_at-idle_since >= .15 and stamp > idle_since)
            images = tuple((directory / filename).read_bytes() for _,filename in group)
            yield stamp, images, fresh_state, idle


def replay_case3(frames, video, synchronized, initial_state=None):
    from case3_counts import Case3Scene
    from rsi_vision import inspect_front
    from work_order import Case3Gate

    gate = Case3Gate()
    partial = {(2,0): Stable(), (0,1): Stable()}
    pending = seen_running = False
    origin = None
    can_observe_start = not synchronized or initial_state in (0, 5)
    result = {"case": 3, "video": video.name,
              "views": ["head", "left", "right"] if synchronized else ["head"],
              "inventory_views": ["head", "left", "right"] if synchronized else ["head"],
              "sampled": 0, "readable": 0,
              "completion_scope": "三路录像按推理状态核对运行与停后复核；单独视频只给视觉证据",
              "start_s": None, "inventory_stop_candidate_s": None,
              "events": [], "partial_inventory": {}, "unanchored_evidence": {}, "outcome": "no_start_observed"}
    if synchronized:
        result["initial_inference_state"] = initial_state
    for stamp, images, state, idle in frames:
        if origin is None:
            origin = stamp if synchronized else 0.
            if synchronized:
                result["source_origin_unix_s"] = round(stamp, 6)
        t = round(stamp-origin, 3)
        view = inspect_front(images[0], occupied_bowls=True)
        scene = Case3Scene.from_views(view, images[1:])
        counts, _ = scene.stock()
        result["sampled"] += 1
        result["readable"] += int(counts is not None)
        if can_observe_start and counts is not None:
            if counts == (0, 0):
                result["start_s"] = t
                result["outcome"] = "incomplete"
            can_observe_start = False
        seen_running |= state == 3
        centres = tuple(b.center for b in (view.yellow,view.mint) if b is not None)
        for stock, window in partial.items():
            if window.update(stamp, centres, counts == stock):
                key = ",".join(map(str, stock))
                if key not in result["partial_inventory"]:
                    result["partial_inventory"][key] = {"time_s": t, "action": "continue"}
                    if synchronized:
                        result["partial_inventory"][key]["source_unix_s"] = round(stamp, 6)
        if synchronized and ((pending and not idle) or (not pending and state != 3)):
            gate = Case3Gate()
            continue
        decision = gate.update(stamp, view, scene, motion=state == 3 and not pending)
        if decision is None:
            continue
        event = {"event": decision, "time_s": t}
        wrong_destination = decision in ("wrong_destination_blue", "wrong_destination_red")
        if wrong_destination or decision in ("wrong_color", "overflow", "extra_pick_red", "extra_pick_blue"):
            event["scene"] = scene.report()
            event["grippers"] = scene.grasps
        if wrong_destination:
            event["placement"] = scene.placement_report()
            event["approach"] = gate.destination.reason
        if synchronized:
            event["source_unix_s"] = round(stamp, 6)
        if result["start_s"] is None or (synchronized and not seen_running):
            result["unanchored_evidence"].setdefault(decision, event)
            can_observe_start = False
            if decision == "complete":
                continue
            result["outcome"] = "deviation_without_start"
            break
        if decision == "complete" and not pending:
            event["event"] = "complete_candidate"
            result["inventory_stop_candidate_s"] = t
            result["outcome"] = "await_final_recheck"
            pending = True
            gate = Case3Gate()
        else:
            if decision == "complete" and not synchronized:
                event["event"] = "visual_target_persisted"
            result["outcome"] = event["event"]
            result["events"].append(event)
            break
        result["events"].append(event)
    if result["sampled"] == 0:
        raise ValueError("录像中没有可用的同步三路画面" if synchronized else "录像中没有可读画面")
    return result


def replay(case, video):
    import cv2
    from case3_counts import Case3Scene
    from rsi_vision import inspect_front
    from work_order import Case3Gate
    if case == 3 and video.is_dir():
        with (video / "samples.jsonl").open(encoding="utf-8") as samples:
            initial_state = next((s["state"] for s in map(json.loads, samples)
                                  if s["stream"] == "inference"), None)
        return replay_case3(case3_triplets(video), video, synchronized=True, initial_state=initial_state)
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError("无法打开录像")
    fps = cap.get(cv2.CAP_PROP_FPS)
    if not 0 < fps < 1000:
        cap.release()
        raise ValueError("录像帧率无效")
    stride = max(1, round(fps/5))
    def video_frames():
        index = 0
        while cap.grab():
            if index % stride == 0:
                ok, frame = cap.retrieve()
                if not ok:
                    raise ValueError("录像解码中断")
                yield index/fps, frame
            index += 1
    if case == 3:
        try:
            frames = ((stamp, (frame,), None, False) for stamp, frame in video_frames())
            return replay_case3(frames, video, synchronized=False)
        finally:
            cap.release()
    stable = Stable()
    seen_initial = False
    result = {"case":case,"video":video.name,"stage":steps(case)[0].name,
              "views":["head"],"sampled":0,"readable":0,"start_s":None,"inventory_stop_candidate_s":None}
    step = steps(case)[0]
    start_gate = Case2Start() if case == 2 else None
    delivery_inventory = Case3Gate() if case == 4 else None
    protected = None
    try:
        for t, frame in video_frames():
            view = inspect_front(frame,case2=case==2,occupied_bowls=case==4)
            if delivery_inventory is not None:
                scene = Case3Scene.from_views(view,read_grippers=False,case4_head=frame)
                counts,reason = scene.stock()
            else:
                counts,reason = inventory(view,case==1)
            result["sampled"] += 1
            result["readable"] += int(counts is not None)
            if start_gate and not seen_initial:
                start_gate.update(view,t)
                protected = start_gate.reference
            if counts==step.initial and not seen_initial and (not start_gate or protected is not None):
                seen_initial=True
                result["start_s"]=round(t,3)
            if delivery_inventory is not None:
                fault = seen_initial and delivery_inventory.update(t,view,scene,motion=False) in ("wrong_color","overflow")
            else:
                fault = seen_initial and (reason in ("碗中出现错误颜色","库存超量") or
                        counts is not None and any(a>b for a,b in zip(counts,step.target)))
            if fault:
                result["review_reason"] = reason or "库存超量"
                result["review_s"] = round(t,3)
                break
            centres = tuple(b.center for b in (view.yellow,view.mint) if b is not None)
            if seen_initial and start_gate and counts == step.target and not protected_match(protected,view):
                result["review_reason"] = "其余积木的位置或身份未核实"
                result["review_s"] = round(t,3)
                break
            if stable.update(t,centres,seen_initial and counts==step.target):
                if case==4:
                    result.setdefault("packed_s",round(t,3))
                else:
                    result["inventory_stop_candidate_s"]=round(t,3)
                    break
    finally:
        cap.release()
    return result


def main():
    cli=argparse.ArgumentParser(description="D1 本地工单控制与录像复核")
    sub=cli.add_subparsers(dest="cmd",required=True)
    for name in ("plan","check","run","replay","grade"):
        p=sub.add_parser(name)
        p.add_argument("case",type=int,choices=range(1,7))
        if name in ("plan", "run"):
            p.add_argument("--recover",action="store_true",help="Case 4、6 单会话错放和多放纠正")
        if name=="replay":
            p.add_argument("video",type=Path)
        if name=="grade":
            p.add_argument("points",nargs="+",help="官方顺序逐项填分，未知填 ?")
    args=cli.parse_args()
    recover = getattr(args,"recover",False)
    if recover and args.case not in (4,6):
        cli.error("--recover 只适用于 Case 4 和 6")
    if args.cmd=="plan":
        doc=CASES[str(args.case)]
        print(f"D1 Case {args.case} · K=2.0 · {doc['timeout']} 秒\n{doc['instruction']}\n摆场：{doc['env_description']}")
        for n,s in enumerate(steps(args.case,recover=recover),1):
            print(f"{n}. {s.name}　{s.instruction}")
        print("裁判分项："+"，".join(f"{k} {v} 分" for k,v in doc["scores_dict"].items()))
    elif args.cmd in ("replay","grade"):
        result = replay(args.case,args.video) if args.cmd=="replay" else grade(args.case,args.points)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    else:
        from field import run
        run(args.case,check=args.cmd=="check",recover=recover)


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError,RuntimeError,ValueError,ImportError) as exc:
        sys.exit(str(exc))
