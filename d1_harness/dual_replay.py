"""Blind, source-time evaluation of synchronized D1 bowl-vision snapshots on 106."""

import argparse
from collections import Counter, deque
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
from statistics import median
import time

from bailian_review import CAMERAS, ReviewError, pick_frames, review, safe_file
from case3_counts import Case3Scene
from dual_review import ALLOWED, DualReview, merged_inventory
from field import triplet
from rsi_vision import inspect_front
from work_order import Case3Gate


LOCAL_TZ = timezone(timedelta(hours=8))


def iso(stamp):
    return datetime.fromtimestamp(stamp, LOCAL_TZ).isoformat(timespec="milliseconds")


def groups(rows):
    lanes = {cam: deque(maxlen=12) for cam in CAMERAS}
    last, state, state_at = 0, None, 0
    for row in rows:
        rx = datetime.fromisoformat(row["rxUtc"].replace("Z", "+00:00")).timestamp()
        cam = row["stream"]
        if cam == "inference":
            state, state_at = row["state"], rx
            continue
        if cam not in lanes or row.get("sourceFresh") is not True:
            continue
        stamp = row["sourceStamp"]["sec"] + row["sourceStamp"]["nanosec"]*1e-9
        lanes[cam].append((stamp, row))
        group = triplet(lanes, rx, last)
        if not group or min(t for t, _ in group) < last + .2:
            continue
        last = max(t for t, _ in group)
        if len({r.get("cameraEpoch") for _,r in group}) == 1:
            yield rx, state if rx-state_at <= 2 else None, group


def local_scene(images):
    head = inspect_front(images[0], include_mint=True, occupied_bowls=True)
    return head, Case3Scene.from_views(head, images[1:], read_grippers=False, case4_head=images[0])


def live_path(folder, frames, truth):
    gate = Case3Gate()
    event = None
    costs = []
    for rx, state, group in frames:
        if state != 3:
            gate = Case3Gate()
            continue
        start = time.perf_counter()
        images = [safe_file(folder.resolve(),row["file"]).read_bytes() for _, row in group]
        head, scene = local_scene(images)
        stamp = min(t for t, _ in group)
        decision = gate.update(stamp, head, scene, motion=False)
        costs.append(time.perf_counter()-start)
        if decision == "wrong_color" and event is None:
            event = {"source": iso(stamp), "received": iso(rx), "per_bowl": scene.report()}
            wrong = scene.bowls[truth["bowl"]].lower.get(truth["color"], 0)
            if wrong:
                physical = datetime.fromisoformat(truth["first_released_source"]).timestamp()
                event["delay_from_verified_release_source_s"] = round(stamp - physical,3)
                event["delay_until_triplet_received_s"] = round(rx - physical,3)
    return {"active_triplets":len(costs),"first_wrong_color":event,
            "local_processing_ms_median":round(median(costs)*1000,2) if costs else None}


def read_value(field, scene=None, observation=None):
    parts = field.split(".")
    if len(parts)==1:
        return observation.get(field) if observation else None
    bowl, color = parts[:2]
    if scene is not None:
        reading = scene.bowls[bowl]
        minimum = reading.lower.get(color, 0)
        if len(parts)==3 and minimum:
            return True
        value = minimum if reading.exact else None
    else:
        value = observation[bowl][color]
    return (value>0 if len(parts)==3 else value) if value is not None else None


def evaluate(expected, *, scene=None, observation=None):
    checks = {}
    for key, target in expected.items():
        observed = read_value(key, scene=scene, observation=observation)
        missing = observed is None or observed == "unknown"
        outcome = "unknown" if missing else ("correct" if observed == target else "wrong")
        checks[key] = {"expected":target,"observed":observed,"result":outcome}
    return checks


def summarize(checks):
    counts = Counter(v["result"] for c in checks for v in c.values())
    total = sum(counts.values())
    return {"labelled":total,"correct":counts["correct"],"wrong":counts["wrong"],"unknown":counts["unknown"],
            "correct_over_all":round(counts["correct"]/total,3) if total else None}


def claimed_faults(obs):
    grips = (obs["left_grip"],obs["right_grip"])
    if "unknown" in grips:
        return set()
    return {(b,c) for b,colors in ALLOWED.items() for c in colors if obs[b][c] and c not in grips}


def call_probe(case, folder, at, recorded_rx, selected, call):
    begin = time.perf_counter()
    response = call(case,folder,at,send=True)
    wall = time.perf_counter()-begin
    done = recorded_rx + wall
    stamps = [t for _,t in selected]
    return {"observation":response["observation"],"http_s":response["latency_s"],
            "total_review_s":round(wall,3),"simulated_response_time":iso(done),
            "source_age_at_response_s":round(done-min(stamps),3)}, done


def followup(case, folder, frames, after, original, by_file, call, last_first_stamp):
    for rx,state,group in frames:
        stamps = [t for t,_ in group]
        if min(stamps)<=after:
            continue
        if state!=3 or min(stamps)-after > 15:
            break
        at = iso(stamps[0])
        selected = pick_frames(folder,at)
        if min(t for _,t in selected)<=after or min(t for _,t in selected) - last_first_stamp < 1.:
            continue
        receipt = max(by_file[p.name] for p,_ in selected)
        response,done = call_probe(case,folder,at,receipt,selected,call)
        overlap = original & claimed_faults(response["observation"])
        response.update(source_frames={c:p.name for c,(p,_) in zip(CAMERAS,selected)},
                        source_times=[iso(t) for _,t in selected],
                        repeated_visual_claims=[list(x) for x in sorted(overlap)],
                        second_response_within_6s=response["source_age_at_response_s"] <= 6.,
                        elapsed_from_first_latest_source_s=round(done-last_first_stamp,3))
        return response
    return {"status":"no_later_active_triplet"}


def recheck_truth(intervals, recheck):
    stamps = [datetime.fromisoformat(s).timestamp() for s in recheck["source_times"]]
    expected = {}
    for interval in intervals:
        start = datetime.fromisoformat(interval["from"]).timestamp()
        end = datetime.fromisoformat(interval["through"]).timestamp()
        if start <= min(stamps) and max(stamps) <= end:
            expected.update(interval["expected"])
    return evaluate(expected, observation=recheck["observation"])


def check_arbitration(folder, frames, start):
    """Exercise the deployed adjudicator on recorded images with hand-labelled replies."""
    begin = datetime.fromisoformat(start).timestamp()
    clock = [begin]
    notices = []
    color_counts = dict.fromkeys(("red","blue","green","orange"),0)
    def labelled_reply(images):
        return {"yellow":dict(color_counts),"mint":dict(color_counts,red=1),
                "left_grip":"empty","right_grip":"mint_bowl","mint_in_box":"outside","mint_released":False,
                "evidence":dict.fromkeys(CAMERAS,"人工对照：已脱离左爪的红块位于薄荷绿碗内")}
    session = "recorded-case4-manual-response-fixture"
    arb = DualReview(4,session,labelled_reply,clock=lambda:clock[0])
    merged = None
    try:
        for rx,state,group in frames:
            stamps = tuple(t for t,_ in group)
            if min(stamps)<begin or state!=3: continue
            if min(stamps)>begin+3.0: break
            clock[0] = rx
            images = tuple(safe_file(folder.resolve(),r["file"]).read_bytes() for _,r in group)
            head,scene = local_scene(images)
            centers = {k:b.center for k,b in (("mint",head.mint),("yellow",head.yellow)) if b is not None}
            arb.offer(stamps, images, scene.report(), centers=centers)
            events = arb.drain()
            if any(e["event"]=="requested" for e in events):
                until = time.monotonic()+2
                while not any(e["event"]!="requested" for e in events) and time.monotonic()<until:
                    time.sleep(.001)
                    events.extend(arb.drain())
            for event in events:
                notices.append({k:event[k] for k in ("event","phase","bowl","color","source_stamps",
                                "first_source_stamps","first_returned_at","returned_at","reason") if k in event})
                if event["event"]=="confirmed":
                    new_scene = merged_inventory(scene,event,4,session,rx,stamps,centers,images=images)
                    merged = {"before":scene.report(),"after":new_scene.report()}
            if merged: break
    finally:
        arb.close()
    return {"type":"injected_manual_labels_no_api","model_calls":0,
            "no_accuracy_or_latency_claim":True,"events":notices,"inventory":merged}


def evaluate_run(folder, labels, send=False, call=review):
    case = labels["case"]
    if case != 4:
        raise ValueError("此定点测试使用 Case 4 已逐帧标注的录像")
    rows = [json.loads(line) for line in (folder/"samples.jsonl").read_bytes().splitlines() if line]
    by_file = {r["file"]:datetime.fromisoformat(r["rxUtc"].replace("Z","+00:00")).timestamp()
               for r in rows if r["stream"] in CAMERAS}
    frames = list(groups(rows))
    metrics = live_path(folder,frames,labels["verified_error"])
    probes = []
    for row in labels["probes"]:
        at, expected = row["at"],row["expected"]
        selected = pick_frames(folder,at)
        _,scene = local_scene([p.read_bytes() for p,_ in selected])
        item = {"at":at,"name":row["name"],"source_frames":{c:p.name for c,(p,_) in zip(CAMERAS,selected)},
                "span_ms":round(1000*(max(t for _,t in selected)-min(t for _,t in selected)),1),
                "local":evaluate(expected,scene=scene)}
        probes.append(item)
        if send:
            rx = max(by_file[p.name] for p,_ in selected)
            try:
                primary,returned = call_probe(case,folder,at,rx,selected,call)
                item["api_first"] = primary
                item["api_checks"] = evaluate(expected,observation=primary["observation"])
                claims = claimed_faults(primary["observation"])
                if claims:
                    if primary["source_age_at_response_s"] <= 6.:
                        item["api_recheck"] = followup(case,folder,frames,returned,claims,by_file,call,
                                                       max(t for _,t in selected))
                        if "observation" in item["api_recheck"]:
                            item["api_recheck"]["checks"] = recheck_truth(labels["recheck_intervals"],
                                                                         item["api_recheck"])
                    else:
                        item["api_recheck"] = {"status":"first_response_expired"}
            except ReviewError as error:
                item["api_error"] = str(error)
    local_all = [p["local"] for p in probes]
    cloud_checks = [p["api_checks"] for p in probes if "api_checks" in p]
    cloud = summarize(cloud_checks)
    planned_fields=sum(len(c) for c in local_all)
    cloud.update(status="attempted" if send else "not_run", planned_probes=len(probes),
                 planned_labelled_fields=planned_fields, unscored_fields=planned_fields-cloud["labelled"],
                 correct_over_planned_fields=round(cloud["correct"]/planned_fields,3) if send and planned_fields else None,
                 successful_first_responses=len(cloud_checks),
                 failed_first_requests=sum("api_error" in p and "api_first" not in p for p in probes),
                 successful_rechecks=sum("observation" in p.get("api_recheck",{}) for p in probes))
    http = [p[k]["http_s"] for p in probes for k in ("api_first","api_recheck")
            if k in p and "http_s" in p[k]]
    cloud["median_http_s"] = median(http) if http else None
    cloud["fresh_recheck_labels"] = summarize([p["api_recheck"]["checks"] for p in probes
                                               if "checks" in p.get("api_recheck",{})])
    cloud["scope"] = "按预先选定的6组画面及后续新帧盲测。复核的一致性和准确性逐项记录；两次视觉答复一致还须通过现场的源时间和本地变化检查才能纠正库存。"
    return {"case":case,"run":folder.name,"ground_truth":labels["annotation"],"live_local_gate":metrics,
            "local_labeled_inventory":summarize([{k:v for k,v in c.items() if "." in k} for c in local_all]),
            "cloud":cloud,"probes":probes,
            "arbitration_fixture":check_arbitration(folder,frames,labels["arbitration_fixture_first_source"])}


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("capture",type=Path)
    cli.add_argument("--send",action="store_true",help="向百炼发送标注时刻的三路图片及新帧复核，发生 API 用量")
    args=cli.parse_args()
    label_file=args.capture/"dual-review-labels.json"
    result=evaluate_run(args.capture,json.loads(label_file.read_bytes()),args.send)
    out=args.capture/("dual-review-bailian.json" if args.send else "dual-review-offline.json")
    out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"report":str(out),"local":result["local_labeled_inventory"],
                      "cloud":result["cloud"]},ensure_ascii=False))
