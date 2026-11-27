"""Offline, source-clock-aligned replay of a Lenovo106 D4 recording."""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import html
from itertools import combinations, product
import json
import math
import os
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from detector import INSTRUCTION, Observer

CAMERAS = ("head", "left", "right")
LOCAL = timezone(timedelta(hours=8))
ALL_STALE_SECONDS = 1.2
ARTIFACTS = ("frames.jsonl", "transitions.jsonl", "summary.json", "report.html", "contact-sheet.jpg")


@dataclass(frozen=True, slots=True)
class Frame:
    camera: str
    file: str
    rx: float
    source: float | None


def json_text(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def source_seconds(stamp):
    if not isinstance(stamp, dict):
        return None
    sec, ns = stamp.get("sec"), stamp.get("nanosec")
    if type(sec) is int and type(ns) is int and sec >= 0 and 0 <= ns < 1_000_000_000 and (sec or ns):
        return sec + ns / 1e9
    return None


def read_index(folder):
    cameras = {name: [] for name in CAMERAS}
    inference = []
    bad = Counter()
    seen = {key: set() for key in CAMERAS}
    with (folder / "samples.jsonl").open("rb") as source:
        for line in source:
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("invalid row")
                stream = row.get("stream")
                if stream not in (*CAMERAS, "inference"):
                    continue
                dt = datetime.fromisoformat(row["rxUtc"])
                if dt.tzinfo is None:
                    raise ValueError("missing timezone")
                rx = dt.timestamp()
                if stream == "inference":
                    if type(row.get("state")) is int:
                        inference.append((rx, row["state"]))
                    continue
                file = row["file"]
                if not isinstance(file, str) or PureWindowsPath(file).name != file or Path(file).suffix.lower() not in (".jpg", ".jpeg"):
                    raise ValueError("invalid JPEG filename")
                if file in seen[stream]:
                    bad["duplicate_frame"] += 1
                    continue
                seen[stream].add(file)
                cameras[stream].append(Frame(stream, file, rx, source_seconds(row.get("sourceStamp"))))
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                bad["invalid_row"] += 1
    for frames in cameras.values():
        frames.sort(key=lambda frame: frame.rx)
    inference.sort(key=lambda state: state[0])
    return cameras, inference, bad


def local_string(t):
    return datetime.fromtimestamp(t, LOCAL).isoformat(timespec="milliseconds")


def local_bound(value, first, last):
    if value is None:
        return None
    try:
        clock = time.fromisoformat(value)
    except ValueError:
        stamp = datetime.fromisoformat(value)
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=LOCAL)).timestamp()
    start = datetime.fromtimestamp(first, LOCAL)
    end = datetime.fromtimestamp(last, LOCAL)
    stamp = datetime.combine(start.date(), clock, LOCAL)
    if start.date() != end.date() and stamp.timestamp() < first and (stamp + timedelta(days=1)).timestamp() <= last:
        stamp += timedelta(days=1)
    return stamp.timestamp()


def sync_groups(cameras, skew):
    """Match each frame at most once. A surviving wrist becomes the anchor on head dropout."""
    axes = {name: [f.rx for f in frames] for name, frames in cameras.items()}
    used = {name: set() for name in CAMERAS}
    groups = []
    # Source and receive clocks can have a constant offset. Only subtract like clocks.
    # Arrival bound also avoids matching an old frame after a robot clock reset.
    arrival_bound = max(1.0, skew)
    for anchor_name in CAMERAS:
        for index, anchor in enumerate(cameras[anchor_name]):
            if index in used[anchor_name]:
                continue
            used[anchor_name].add(index)
            names = [name for name in CAMERAS if name != anchor_name]
            options = []
            for name in names:
                times = axes[name]
                choices = []
                for idx in range(bisect_left(times, anchor.rx - arrival_bound), bisect_right(times, anchor.rx + arrival_bound)):
                    if idx in used[name]:
                        continue
                    f = cameras[name][idx]
                    source_pair = anchor.source is not None and f.source is not None
                    delta = (f.source - anchor.source) if source_pair else (f.rx - anchor.rx)
                    if abs(delta) > skew:
                        continue
                    choices.append((idx, f, "source" if source_pair else "rx", delta))
                options.append([None, *choices])
            best_key = None
            best_selection = ()
            for selection in product(*options):
                peers = [s for s in selection if s is not None]
                pair_delta = [abs(s[3]) for s in peers]
                rx_pairs = sum(s[2] == "rx" for s in peers)
                for (_, a, _, _), (_, b, _, _) in combinations(peers, 2):
                    if a.source is not None and b.source is not None:
                        pair_delta.append(abs(a.source - b.source))
                    else:
                        pair_delta.append(abs(a.rx - b.rx))
                        rx_pairs += 1
                span = max(pair_delta, default=0)
                if span > skew:
                    continue
                key = (-len(peers), rx_pairs, span, sum(pair_delta))
                if best_key is None or key < best_key:
                    best_key, best_selection = key, peers
            views = {anchor_name: (anchor, "anchor", 0.0)}
            for idx, frame, clock, delta in best_selection:
                used[frame.camera].add(idx)
                views[frame.camera] = (frame, clock, delta)
            groups.append((anchor.rx, views))
    groups.sort(key=lambda group: group[0])
    return groups


def decode_jpeg(folder, frame):
    try:
        data = np.fromfile(folder / frame.file, dtype=np.uint8)
        if data.size:
            image = cv2.imdecode(data, cv2.IMREAD_COLOR)
            if image is not None:
                return image, "ok"
    except (OSError, ValueError, cv2.error):
        pass
    return None, "unreadable"


def relative_url(source, out):
    try:
        return quote(Path(os.path.relpath(source, out)).as_posix(), safe="/:")
    except ValueError:  # Another Windows drive.
        return source.as_uri()


def label(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json_text(value)


def contact_sheet(out, source, rows):
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"
    font = ImageFont.truetype(str(font_path), 15) if font_path.is_file() else ImageFont.load_default()
    width, height = 880, 172
    sheet = Image.new("RGB", (width, max(1, len(rows)) * height), "#141a24")
    draw = ImageDraw.Draw(sheet)
    for n, row in enumerate(rows):
        labels = (row["localTime"][11:23], label(row["stage"]), label(row.get("motion_phase")), label(row["event"]))
        line = "  ".join(dict.fromkeys(filter(None, labels)))
        top = n * height
        draw.text((6, top), line[:90], font=font, fill="white")
        for key, x, w in zip(CAMERAS, [4, 404, 642], [396, 234, 234]):
            view = row["views"][key]
            if view["quality"] != "ok":
                draw.text((x + 5, top + 64), "缺帧", font=font, fill="silver")
                continue
            try:
                with Image.open(source / view["file"]) as pic:
                    tile = ImageOps.contain(pic.convert("RGB"), (w, height - 25))
                sheet.paste(tile, (x + (w - tile.width) // 2, top + 23))
            except (OSError, ValueError):
                draw.text((x + 5, top + 64), "缺帧", font=font, fill="silver")
    sheet.save(out / "contact-sheet.jpg", quality=87)


def report(out, source, summary, transitions, selected):
    contact_sheet(out, source, selected)
    safe = lambda value: html.escape(label(value))
    columns = ("head", "left", "right")
    base = relative_url(source, out).rstrip("/") + "/"
    with (out / "report.html").open("w", encoding="utf-8") as report_file:
        w = report_file.write
        w("""<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>D4 Case 1 离线回放</title><style>body{max-width:1160px;margin:1.5rem auto;padding:0 1rem;background:#151b22;color:#eef1f5;font:16px system-ui,sans-serif}h1{font-size:1.55rem}h2{font-size:1.2rem}button,input{font:inherit}input{width:min(64vw,650px)}a{color:#97d7ff}.views{display:grid;grid-template-columns:1.6fr 1fr 1fr;gap:8px}figure{margin:0;min-width:0}.frame{height:clamp(110px,28vw,320px);background:#090c12;display:grid;place-items:center}.frame img{width:100%;height:100%;object-fit:contain;min-height:0}.frame img[hidden]{display:none}figcaption,.status{margin:.5rem 0}output{font-variant-numeric:tabular-nums}.sheet{max-width:100%}table{border-collapse:collapse;width:100%}td,th{text-align:left;border-bottom:1px solid #47525b;padding:.4rem}tr{vertical-align:top}@media(max-width:620px){body{padding:0 .5rem}.views{grid-template-columns:1fr 1fr}.views figure:first-child{grid-column:1/3}}</style>
<h1>D4 Case 1 离线回放</h1>""")
        idle_policy = "空闲段逐组分析" if summary["idleFps"] == "all" else f'空闲段最高 {summary["idleFps"]:g} 组/秒'
        w(f'<p>{INSTRUCTION}</p><p>{safe(summary["firstLocal"])} 至 {safe(summary["lastLocal"])}　处理 {summary["groupsProcessed"]} 组　{idle_policy}</p>')
        w('<p><button id="play">播放</button> <input id="seek" type="range" min="0" value="0" aria-label="回放位置"> <output id="time"></output></p><div class="views">')
        for key, name in zip(columns, ("主视角", "左腕", "右腕")):
            w(f'<figure><figcaption>{name}</figcaption><div class="frame"><img id="{key}" alt="" hidden><span id="{key}gap">缺帧</span></div></figure>')
        w('</div><p class="status" id="status"></p><p><a href="frames.jsonl">逐组结果</a> · <a href="transitions.jsonl">状态转换</a> · <a href="summary.json">统计</a></p>')
        w('<h2>阶段与取证</h2><table><tr><th>北京时间</th><th>画面阶段</th><th>已放行工单</th><th>物理观察</th><th>事件</th><th>判定依据</th></tr>')
        for row in transitions:
            observed = (row.get("work_order") or {}).get("observed_stage", "")
            w(f'<tr><td><button data-jump="{row["t"]}">{safe(row["localTime"][11:23])}</button></td><td>{safe(observed)}</td><td>{safe(row["stage"])}</td><td>{safe(row.get("motion_phase"))}</td><td>{safe(row["event"])}</td><td>{safe(row.get("decision"))}</td></tr>')
        w('</table><h2>关键帧</h2><img class="sheet" alt="关键帧三路画面" src="contact-sheet.jpg"><script>\nconst timeline=[\n')
        with (out / "frames.jsonl").open(encoding="utf-8") as records:
            for line in records:
                row = json.loads(line)
                images = [row["views"][key].get("file") if row["views"][key]["quality"] == "ok" else None for key in columns]
                entry = [round(row["t"] * 1000), images, label(row["stage"]), label(row["event"]),
                         label(row.get("motion_phase")), label(row.get("decision")),
                         label((row.get("work_order") or {}).get("observed_stage"))]
                w(json_text(entry).replace("<", r"\u003c") + ",\n")
        w("];\nconst base=" + json_text(base).replace("<", r"\u003c") + ";\n")
        w("""const el=k=>document.getElementById(k), seek=el("seek"), start=timeline[0][0], end=timeline.at(-1)[0];seek.max=end-start;let playing=false,origin=0;
function draw(){const t=start+Number(seek.value);let lo=0,hi=timeline.length;while(lo<hi){const m=(lo+hi)>>>1;if(timeline[m][0]<=t)lo=m+1;else hi=m;}const row=timeline[Math.max(0,lo-1)],fresh=t-row[0]<=1200;["head","left","right"].forEach((k,i)=>{const f=fresh&&row[1][i],img=el(k);img.hidden=!f;el(k+"gap").hidden=!!f;if(f){const u=base+encodeURIComponent(f);if(img.getAttribute("src")!==u)img.src=u;}else img.removeAttribute("src");});el("time").textContent=new Date(t).toLocaleTimeString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false,hour:"2-digit",minute:"2-digit",second:"2-digit",fractionalSecondDigits:3});el("status").textContent=fresh?["画面阶段　"+(row[6]||"—"),"已放行工单　"+(row[2]||"—"),"物理观察　"+(row[4]||"—"),"事件　"+(row[3]||"—"),"判定依据　"+(row[5]||"—")].join("　|　"):"此处没有分析帧";}
function pause(){playing=false;el("play").textContent="播放";}function tick(){if(!playing)return;seek.value=Math.min(end-start,performance.now()-origin);draw();if(Number(seek.value)>=end-start)pause();else requestAnimationFrame(tick);}el("play").onclick=()=>{if(playing){pause();return;}if(Number(seek.value)>=end-start)seek.value=0;playing=true;el("play").textContent="暂停";origin=performance.now()-Number(seek.value);tick();};seek.oninput=()=>{origin=performance.now()-Number(seek.value);draw();};for(const b of document.querySelectorAll("[data-jump]"))b.onclick=()=>{pause();seek.value=Math.round(Number(b.dataset.jump)*1000)-start;draw();};draw();</script></html>""")


def run(args):
    source, out = args.recording.resolve(), args.out.resolve()
    if out == source or source in out.parents:
        raise ValueError("输出目录必须位于原始录像目录之外。")
    if not args.overwrite and any((out / f).exists() for f in ARTIFACTS):
        raise ValueError("输出目录已有分析结果。请换目录，或使用 --overwrite 重建。")
    cameras, inference, index_issues = read_index(source)
    records = [f for lane in cameras.values() for f in lane]
    if not records:
        raise ValueError("索引中没有有效的相机记录。")
    first, last = min(f.rx for f in records), max(f.rx for f in records)
    low, high = local_bound(args.start, first, last), local_bound(args.end, first, last)
    if low is not None and high is not None and low > high:
        raise ValueError("开始时间晚于结束时间。")
    # Crop before matching so a clip never borrows an exposure outside the clip.
    for name in CAMERAS:
        cameras[name] = [f for f in cameras[name] if (low is None or low <= f.rx) and (high is None or f.rx <= high)]
    camera_groups = sync_groups(cameras, args.max_skew_ms / 1000)
    if not camera_groups:
        raise ValueError("所选的北京时间范围没有相机记录。")
    groups = []
    for rx, views in camera_groups:
        if groups and rx - groups[-1][0] > ALL_STALE_SECONDS:
            groups.append((groups[-1][0] + ALL_STALE_SECONDS, {}))
        groups.append((rx, views))
    out.mkdir(parents=True, exist_ok=True)
    obs = Observer()
    cv2.setNumThreads(1)
    state_times = [r[0] for r in inference]
    previous_stage, previous_event, previous_motion = None, None, None
    previous_t, last_idle = -math.inf, -math.inf
    transitions, milestones = [], []
    qualities = {key: Counter() for key in CAMERAS}
    clocks = Counter()
    count, idle_skips = 0, 0
    first_row = last_row = None
    idle_rate = None if args.idle_fps == "all" else float(args.idle_fps)
    with (out / "frames.jsonl").open("w", encoding="utf-8") as frames_file, (out / "transitions.jsonl").open("w", encoding="utf-8") as changes:
        for i, (rx, views) in enumerate(groups):
            k = bisect_right(state_times, rx) - 1
            state = inference[k][1] if k >= 0 and rx - state_times[k] <= 2.2 else None
            if views and state in (0, 5) and idle_rate is not None:
                if i != len(groups) - 1 and rx - last_idle < 1 / idle_rate:
                    idle_skips += 1
                    continue
                last_idle = rx
            else:
                last_idle = -math.inf
            t = max(rx, math.nextafter(previous_t, math.inf))
            images, details = [], {}
            for name in CAMERAS:
                if name in views:
                    frame, clock, delta = views[name]
                    image, quality = decode_jpeg(source, frame)
                    details[name] = {"quality": quality, "file": frame.file, "rxEpoch": frame.rx, "sourceEpoch": frame.source,
                                     "syncClock": clock, "deltaMs": round(delta * 1000, 3)}
                    clocks[clock] += 1
                else:
                    image, quality = None, "missing_or_stale" if views else "all_cameras_stale"
                    details[name] = {"quality": quality}
                images.append(image)
                qualities[name][quality] += 1
            pair_skews = [
                abs(a.source - b.source) if a.source is not None and b.source is not None else abs(a.rx - b.rx)
                for (a, _, _), (b, _, _) in combinations(views.values(), 2)
            ]
            result = obs.update(t, *images)
            if not isinstance(result, dict) or not all(key in result for key in ("stage", "event", "evidence")):
                raise ValueError("Observer.update 必须返回包含 stage、event、evidence 的字典。")
            row = dict(result)
            row.update({"t": t, "localTime": local_string(rx), "inferenceState": state, "views": details,
                        "maxPairDeltaMs": round(max(pair_skews, default=0) * 1000, 3),
                        "gapBeforeMs": None if not math.isfinite(previous_t) else round((t - previous_t) * 1000, 3)})
            frames_file.write(json_text(row) + "\n")
            stage, event = row["stage"], row["event"]
            motion = row.get("motion_phase")
            if count == 0 or stage != previous_stage or motion != previous_motion or (event and event != previous_event):
                changes.write(json_text(row) + "\n")
                transitions.append(row)
                milestones.append(row)
            if first_row is None:
                first_row = row
            last_row, previous_t, previous_stage, previous_event = row, t, stage, event
            previous_motion = motion
            count += 1
    if milestones[-1]["t"] != last_row["t"]:
        milestones.append(last_row)
    if len(milestones) > 12:
        milestones = [milestones[round(i * (len(milestones) - 1) / 11)] for i in range(12)]
    summary = {"instruction": INSTRUCTION, "recording": source.name, "firstLocal": first_row["localTime"],
               "lastLocal": last_row["localTime"], "groupsAvailable": len(camera_groups), "groupsProcessed": count,
               "insertedGapMarkers": len(groups) - len(camera_groups),
               "idleGroupsSkipped": idle_skips, "idleFps": "all" if idle_rate is None else idle_rate, "maxSkewMs": args.max_skew_ms,
               "qualities": qualities, "syncClocks": clocks, "indexIssues": index_issues,
               "transitions": len(transitions), "finalStage": last_row["stage"]}
    (out / "summary.json").write_text(json_text(summary) + "\n", encoding="utf-8")
    report(out, source, summary, transitions, milestones)
    print(json_text(summary))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path, help="包含 samples.jsonl 和三路 JPEG 的本地录像目录")
    parser.add_argument("--out", required=True, type=Path, help="录像目录外的分析输出目录")
    parser.add_argument("--start", help="北京时间 HH:MM:SS[.sss] 或 ISO 时间")
    parser.add_argument("--end", help="北京时间 HH:MM:SS[.sss] 或 ISO 时间，含此时刻")
    parser.add_argument("--max-skew-ms", type=float, default=80, help="相机最大配对时差，默认 80ms")
    parser.add_argument("--idle-fps", default="all", help="默认 all，空闲也分析每组；设置正数可限制空闲采样率，例如 4")
    parser.add_argument("--overwrite", action="store_true", help="重建已有分析文件")
    args = parser.parse_args()
    try:
        if not math.isfinite(args.max_skew_ms) or not 0 < args.max_skew_ms <= 1000:
            raise ValueError("--max-skew-ms 应在 0 至 1000 毫秒之间。")
        if args.idle_fps != "all" and (not math.isfinite(float(args.idle_fps)) or float(args.idle_fps) <= 0):
            raise ValueError("--idle-fps 需要正数或 all。")
        run(args)
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
