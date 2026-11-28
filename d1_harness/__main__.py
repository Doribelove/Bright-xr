import argparse
import json
from pathlib import Path
import sys

from work_order import CASES, Case2Start, Stable, grade, inventory, protected_match, steps


def replay(case, video):
    import cv2
    from rsi_vision import inspect_front
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError("无法打开录像")
    fps = cap.get(cv2.CAP_PROP_FPS)
    if not 0 < fps < 1000:
        cap.release()
        raise ValueError("录像帧率无效")
    idx = -1
    stride = max(1, round(fps/5))
    stable = Stable()
    seen_initial = False
    result = {"case":case,"video":video.name,"stage":steps(case)[0].name,
              "views":["head"],"sampled":0,"readable":0,"start_s":None,"inventory_stop_candidate_s":None}
    step = steps(case)[0]
    start_gate = Case2Start() if case == 2 else None
    protected = None
    try:
        while cap.grab():
            idx += 1
            if idx % stride:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError("录像解码中断")
            view = inspect_front(frame,case2=case==2)
            t = idx/fps
            counts,reason = inventory(view,case==1)
            result["sampled"] += 1
            result["readable"] += int(counts is not None)
            if start_gate and not seen_initial:
                start_gate.update(view,t)
                protected = start_gate.reference
            if counts==step.initial and not seen_initial and (not start_gate or protected is not None):
                seen_initial=True
                result["start_s"]=round(t,3)
            if seen_initial and (reason=="碗中出现错误颜色" or
                    counts is not None and any(a>b for a,b in zip(counts,step.target))):
                result["review_reason"] = reason or "库存超量"
                result["review_s"] = round(t,3)
                break
            centres = tuple(b.center for b in (view.yellow,view.mint) if b is not None)
            if seen_initial and start_gate and counts == step.target and not protected_match(protected,view):
                result["review_reason"] = "其余积木的位置或身份未核实"
                result["review_s"] = round(t,3)
                break
            if stable.update(t,centres,seen_initial and counts==step.target):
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
        if name=="replay":
            p.add_argument("video",type=Path)
        if name=="grade":
            p.add_argument("points",nargs="+",help="官方顺序逐项填分，未知填 ?")
    args=cli.parse_args()
    if args.cmd=="plan":
        doc=CASES[str(args.case)]
        print(f"D1 Case {args.case} · K=2.0 · {doc['timeout']} 秒\n{doc['instruction']}\n摆场：{doc['env_description']}")
        for n,s in enumerate(steps(args.case),1):
            print(f"{n}. {s.name}　{s.instruction}")
        print("裁判分项："+"，".join(f"{k} {v} 分" for k,v in doc["scores_dict"].items()))
    elif args.cmd in ("replay","grade"):
        result = replay(args.case,args.video) if args.cmd=="replay" else grade(args.case,args.points)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    else:
        from field import run
        run(args.case,check=args.cmd=="check")


if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError,RuntimeError,ValueError,ImportError) as exc:
        sys.exit(str(exc))
