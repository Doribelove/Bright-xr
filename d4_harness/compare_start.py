"""Compare two recorded pre-grasp D4 views, in normalized image coordinates."""

import argparse
from collections import deque
import json
import math
from pathlib import Path

import cv2
import numpy as np

CORNERS = ("near_left", "near_right", "far_left", "far_right")
LIMITS = {"corner_widths": .12, "loop_widths": .12, "width_change_fraction": .10, "edge_angle_deg": 6.0}
STABLE_SECONDS = 1.0
MAX_GAP = .45
MIN_GROUPS = 6


def raw_dir(frames, explicit):
    if explicit:
        return Path(explicit)
    status = frames.parent / "live-status.json"
    if status.is_file():
        return Path(json.loads(status.read_text("utf8"))["capture"])
    summary = frames.parent / "summary.json"
    if summary.is_file():
        name = Path(json.loads(summary.read_text("utf8"))["recording"]).name
        return Path(__file__).resolve().parents[1] / "field_pack" / "425_d4" / name
    return None


def table_edge(gray):
    # Sample the distant light tabletop/dark background boundary outside the towel.
    h, w = gray.shape
    blur = cv2.GaussianBlur(gray, (7, 7), 1.5).astype(float)
    pts = []
    for x in np.linspace(.2*w, .8*w, 25).astype(int):
        column = blur[:, x]
        ys = np.arange(max(6, round(h*.05)), round(h*.42))
        grad = column[ys + 4] - column[ys - 4]
        strong = ys[(grad > 45) & (column[ys - 4] < 115) & (column[ys + 4] > 115)]
        if strong.size:
            pts.append((x, strong[0]))
    if len(pts) < 12:
        return None
    xs, ys = np.array(pts).T
    # Robust line estimate to tolerate the fixed arm housings.
    slopes = [(ys[j]-ys[i])/(xs[j]-xs[i]) for i in range(len(xs)) for j in range(i+1,len(xs))]
    m = float(np.median(slopes))
    offset = float(np.median(ys - m*xs))
    good = np.abs(ys - m*xs - offset) < .012*h
    if good.sum() < 12 or np.ptp(xs[good]) < .35*w:
        return None
    return ((m*w/2 + offset)/h, math.degrees(math.atan(m)))


def flat_landmarks(image):
    """Fit four boundary lines to the outer fabric texture in the calibrated tabletop ROI."""
    h, w = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    residual = gray.astype(np.float32) - cv2.GaussianBlur(gray.astype(np.float32), (0,0), 1.5)
    energy = cv2.blur(residual*residual,(11,11))
    mask = ((energy > .90**2) & (gray > 140)).astype("uint8")*255
    mask[:round(.23*h)] = 0
    mask[round(.92*h):] = 0
    mask[:, :round(.17*w)] = 0
    mask[:, round(.83*w):] = 0
    for op, size in ((cv2.MORPH_OPEN,5),(cv2.MORPH_CLOSE,11)):
        mask = cv2.morphologyEx(mask,op,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(size,size)))
    # Remove the texture halo around the dark hardware so a bright jaw housing
    # cannot bridge the cloth component to the back edge of the table.
    hardware = cv2.dilate((gray<115).astype(np.uint8),np.ones((21,21),np.uint8))
    mask[hardware>0] = 0
    hsv = cv2.cvtColor(image,cv2.COLOR_BGR2HSV)
    color = cv2.inRange(hsv,(12,95,90),(42,255,255))
    tags = []
    for c in cv2.findContours(color,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]:
        x,y,ww,hh=cv2.boundingRect(c)
        if 8 < cv2.contourArea(c) < 360 and 3 <= min(ww,hh) and max(ww,hh) <= 45:
            tags.append(np.array([x+(ww-1)*.5,y+(hh-1)*.5]))
    if not tags:
        return None
    for contour in sorted(cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0],key=cv2.contourArea,reverse=True):
        if cv2.contourArea(contour) < .05*w*h:
            break
        x,y,ww,hh = cv2.boundingRect(contour)
        if not (.18*w < ww < .48*w and .52 < hh/ww < 1.15):
            continue
        region=np.zeros((hh,ww),np.uint8)
        cv2.drawContours(region,[(contour-[x,y]).astype(np.int32)],-1,255,cv2.FILLED)
        sides=[]
        for a,offset,base in ((region,x,y),(region.T,y,x)):
            length=a.shape[1]
            xs=np.linspace(.18*length,.82*length,31).astype(int)
            col=a[:,xs]>0
            if not np.all(np.any(col,axis=0)):
                break
            for bounds in (col.argmax(axis=0),len(a)-1-col[::-1,:].argmax(axis=0)):
                line = boundary_fit(xs+offset,bounds+base)
                if line is None:
                    break
                sides.append(line)
        if len(sides)!=4:
            continue
        far,near,left,right = sides
        def crossing(horiz,vert):
            m,b=horiz
            n,d=vert
            xx=(n*b+d)/(1-n*m)
            return np.array((xx,m*xx+b))
        xy=np.array([crossing(near,left),crossing(near,right),crossing(far,left),crossing(far,right)])
        # The texture filter reaches ~4 pixels beyond textile-to-table boundaries.
        mid=xy.mean(axis=0)
        xy+=np.sign(mid-xy)*3
        depth=(xy[0:2,1].mean()-xy[2:4,1].mean())
        width=np.linalg.norm(xy[1]-xy[0])
        if not (.55 < depth/width < 1.04 and .65 < np.linalg.norm(xy[3]-xy[2])/width < 1.25):
            continue
        near_tag=min(tags,key=lambda tag: np.linalg.norm(xy[2:]-tag,axis=1).min())
        if np.linalg.norm(xy[2:]-near_tag,axis=1).min() > .20*width:
            continue
        halo=np.zeros_like(gray)
        cv2.fillConvexPoly(halo,np.rint(xy[[0,1,3,2]]).astype(np.int32),255)
        halo=cv2.dilate(halo,np.ones((11,11),np.uint8))
        if np.count_nonzero((halo>0)&(gray<95)) > .0018*width**2:
            continue
        return np.vstack((xy,near_tag))
    return None


def boundary_fit(xs,ys):
    # Deterministic bounded-slope fit. Raised tags and care labels can locally
    # extend beyond the fabric; require support along most of each side.
    i,j=np.meshgrid(np.arange(len(xs)//2),np.arange(len(xs)//2,len(xs)),indexing="ij")
    i,j=i.ravel(),j.ravel()
    slopes=(ys[j]-ys[i])/(xs[j]-xs[i])
    keep=np.abs(slopes)<=.55
    if not np.any(keep):
        return None
    slopes,i=slopes[keep],i[keep]
    intercepts=ys[i]-slopes*xs[i]
    residual=np.abs(ys-slopes[:,None]*xs-intercepts[:,None])
    # The fabric energy support spans five pixels to each side of a seam.
    support=residual<=5
    counts=support.sum(axis=1)
    best=np.lexsort((np.median(residual,axis=1),-counts))[0]
    if counts[best]<.58*len(xs):
        return None
    return np.polyfit(xs[support[best]],ys[support[best]],1)


def measurement(row, raw):
    if row.get("events") or not all(row["evidence"].get(k,{}).get("valid") for k in ("left","right")):
        return None
    if any(row["views"].get(k, {}).get("quality") != "ok" for k in ("head", "left", "right")):
        return None
    f = row["views"]["head"]["file"]
    if Path(f).name != f or not (raw / f).is_file():
        return None
    source = cv2.imdecode(np.fromfile(raw / f, dtype=np.uint8), cv2.IMREAD_COLOR)
    if source is None:
        return None
    height = round(640 * source.shape[0] / source.shape[1])
    image = cv2.resize(source, (640,height), interpolation=cv2.INTER_AREA)
    p = flat_landmarks(image)
    if p is None or not np.all(np.isfinite(p)) or np.any(p < 0) or np.any(p > (640, height)):
        return None
    return (row["t"], row["localTime"], f, p/640., height,
            table_edge(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)))


def summarize(window):
    pts = np.median(np.stack([r[3] for r in window]),axis=0)
    h = window[0][4]
    near = pts[1]-pts[0]
    near_width = np.linalg.norm(near)
    max_jitter = max(np.linalg.norm(r[3]-pts,axis=1).max() for r in window)
    if near_width <= 0 or max_jitter > .08*near_width:
        return None
    landmarks = dict(zip((*CORNERS,"loop"), (pts*(1.,640./h)).round(5).tolist()))
    edges = dict(near=near, far=pts[3]-pts[2])
    taf = [r[-1] for r in window if r[-1] is not None]
    table = np.median(taf,axis=0).round(5).tolist() if len(taf) >= max(3,len(window)*.7) else None
    return {"start":window[0][1], "end":window[-1][1], "frames":len(window), "image_height_per_width":h/640.,
            "coordinates_xy":landmarks, "widths":{k:round(float(np.linalg.norm(v)),5) for k,v in edges.items()},
            "edge_degrees":{k:round(math.degrees(math.atan2(v[1],v[0])),3) for k,v in edges.items()},
            "table_edge_mid_y_and_degrees":table, "jitter_in_near_edge_widths":round(float(max_jitter/near_width),4),
            "evidence":[window[0][2], window[len(window)//2][2],window[-1][2]]}


def start_window(frames, raw, since=None, until=None):
    if raw is None or not raw.is_dir():
        return None
    win = deque()
    with frames.open(encoding="utf8") as fin:
        for line in fin:
            if not line.endswith("\n"):
                break  # Current live writer can be halfway through the final row.
            row = json.loads(line)
            clock = row["localTime"][11:23]
            if since and clock < since:
                continue
            if until and clock > until:
                break
            if row.get("events") and any(e not in ("discontinuity",) for e in row["events"]):
                break
            if not since and (row.get("stage") != "夹角" or row.get("motion_phase") not in ("等待平铺起点","已见平铺")):
                break
            rec = measurement(row,raw)
            if rec is None:
                win.clear()
                continue
            if win and (rec[4] != win[-1][4] or not 0 < rec[0]-win[-1][0] <= MAX_GAP
                        or any(old[2] == rec[2] for old in win)):
                win.clear()
            win.append(rec)
            while len(win) > MIN_GROUPS and win[-1][0]-win[1][0] >= STABLE_SECONDS:
                win.popleft()
            if len(win) >= MIN_GROUPS and win[-1][0]-win[0][0] >= STABLE_SECONDS:
                value = summarize(win)
                if value:
                    return value
    return None


def angle_difference(a,b):
    return abs((a-b+90.)%180.-90.)


def compare(a,b):
    report = {"reference":a,"candidate":b,"limits":LIMITS,"status":"unknown",
              "scope":"比较头图中的投影。坐标 x/y 分别除以图宽/高，挂环取色块包围框中心。角点和挂环位移除以参考平铺近边宽度，方向单位为度。投影差也可能来自相机视角。"}
    if not a or not b:
        report["reason"] = "至少一轮缺少连续 1 秒、6 组以上平铺且夹爪撤开的四角与挂环画面。"
        return report
    if abs(a["image_height_per_width"]-b["image_height_per_width"]) > .01:
        report["reason"] = "两个头图宽高比不同，无法直接按图像比较。"
        return report
    props = np.array([1.,a["image_height_per_width"]])
    width = a["widths"]["near"]
    def distance(k):
        return float(np.linalg.norm((np.array(a["coordinates_xy"][k])-b["coordinates_xy"][k])*props))/width
    metrics = {"corner_widths":max(distance(k) for k in CORNERS),"loop_widths":distance("loop"),
               "width_change_fraction":max(abs(b["widths"][k]/a["widths"][k]-1) for k in ("near","far")),
               "edge_angle_deg":max(angle_difference(a["edge_degrees"][k], b["edge_degrees"][k]) for k in ("near","far"))}
    bad = [k for k,v in metrics.items() if v > LIMITS[k]]
    report.update(differences={k:round(v,4) for k,v in metrics.items()},exceeds=bad,
                  status="different_projection" if bad else "comparable_projection", reason="使用图像工程容差。")
    ar,br = a["table_edge_mid_y_and_degrees"],b["table_edge_mid_y_and_degrees"]
    if ar and br:
        dy,da = abs(ar[0]-br[0]),angle_difference(ar[1],br[1])
        report["table_edge_delta"] = {"image_height":round(dy,4),"angle_deg":round(da,3)}
        if dy > .03 or da > 4.:
            report.update(status="different_viewpoint",reason="桌面远边的高度或方向明显变化。方巾投影差异也包含相机视角影响。")
    else:
        report["viewpoint_note"] = "桌面固定参照证据不足，不能把投影差异单独归因于摆布。"
    return report


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("reference",type=Path)
    cli.add_argument("candidate",type=Path)
    cli.add_argument("--reference-raw",type=Path)
    cli.add_argument("--candidate-raw",type=Path)
    cli.add_argument("--ref-start",help="参考轮北京时间 HH:MM:SS[.sss]")
    cli.add_argument("--trial-start",help="待比轮北京时间 HH:MM:SS[.sss]")
    cli.add_argument("--ref-end",help="参考轮北京时间 HH:MM:SS[.sss]")
    cli.add_argument("--trial-end",help="待比轮北京时间 HH:MM:SS[.sss]")
    cli.add_argument("--out",type=Path,help="可选 JSON 输出路径")
    args=cli.parse_args()
    a=start_window(args.reference,raw_dir(args.reference,args.reference_raw),args.ref_start,args.ref_end)
    b=start_window(args.candidate,raw_dir(args.candidate,args.candidate_raw),args.trial_start,args.trial_end)
    data=json.dumps(compare(a,b),ensure_ascii=False,indent=2)
    if args.out:
        args.out.write_text(data+"\n",encoding="utf8")
    print(data)


if __name__ == "__main__":
    main()
