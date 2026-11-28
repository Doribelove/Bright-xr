"""Preview or send one synchronized D1 Case 4/6 replay snapshot for visual review."""
import argparse
import base64
from datetime import datetime
from itertools import product
import json
import os
from pathlib import Path
import re
import sys
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, Request

import cv2
import numpy as np


CAMERAS = ("head", "left", "right")
COLORS = {"red", "blue", "green", "orange"}
ENDPOINT = re.compile(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.cn-beijing\.maas\.aliyuncs\.com/compatible-mode/v1/chat/completions")
PROMPT = """请盲读这组三路同步照片。同一物体在多个视角中只计一次。
观察黄碗、薄荷绿碗各自的内部，区分碗内、夹持中、在碗外或从碗口经过的积木。
被遮挡、叠放层数不明、红橙难辨时，对应颜色数量填 null。仅在足够看清时填 0。
返回一个 JSON 对象，yellow、mint 各含 red、blue、green、orange 四个数量（整数或 null）。
left_grip、right_grip 各填 red/blue/green/orange/yellow_bowl/mint_bowl/empty/unknown；
mint_in_box 报告整只薄荷绿碗与胶带框的位置关系（inside/outside/partial/unknown）；
mint_released 表示画面中两爪均与薄荷绿碗脱离（true/false/null）。
evidence 含 head、left、right 三个键，各用一句话描述可见的颜色、碗沿、夹爪或遮挡依据。
单帧只能描述当时的可见状态。不要推测持续时长、先前动作或得分。"""


class ReviewError(ValueError):
    pass


def safe_file(root, name):
    path = (root / name).resolve()
    if path.parent != root or path.name != name or not path.is_file():
        raise ReviewError("录像索引引用的文件缺失或位于本次录像目录外")
    return path


def pick_frames(folder, at):
    target = datetime.fromisoformat(at.replace("Z", "+00:00"))
    if target.utcoffset() is None:
        raise ReviewError("--at 需含时区，例如 2026-11-28T19:55:30+08:00")
    requested = target.timestamp()
    root = Path(folder).resolve()
    near = {cam: [] for cam in CAMERAS}
    with safe_file(root, "samples.jsonl").open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            cam = row.get("stream")
            if cam not in near or row.get("sourceFresh") is not True:
                continue
            t = row["sourceStamp"]
            stamp = t["sec"] + t["nanosec"] * 1e-9
            if abs(stamp - requested) > .35 or not -.1 <= row["sourceAgeMs"] / 1000 <= 1.2:
                continue
            if not re.fullmatch(cam + r"-[0-9]+-[0-9]+\.jpg", row["file"]):
                raise ReviewError("图像文件名与机位不匹配")
            near[cam].append((stamp, row))
    best, best_offset = None, float("inf")
    for group in product(*(near[c] for c in CAMERAS)):
        stamps = [t for t, _ in group]
        offset = max(abs(t - requested) for t in stamps)
        received = max(t + row["sourceAgeMs"]/1000 for t,row in group)
        if (offset >= best_offset or max(stamps)-min(stamps) > .080 or
                received-min(stamps) > 1.2 or
                len({r.get("cameraEpoch") for _, r in group}) != 1):
            continue
        best, best_offset = group, offset
    if best is None:
        raise ReviewError("所选时刻附近没有三路新鲜、时差在 80 毫秒以内的录像帧")
    return [(safe_file(root,r["file"]), t) for t,r in best]


def image_block(jpeg_bytes):
    if not isinstance(jpeg_bytes, bytes) or not 0 < len(jpeg_bytes) <= 4_000_000:
        raise ReviewError("录像单帧超过读取上限")
    frame = cv2.imdecode(np.frombuffer(jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ReviewError("录像图像无法解码")
    ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise ReviewError("图像编码失败")
    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    return {"type": "image_url", "image_url": {"url": url}}


def validate(obs):
    grips = COLORS | {"yellow_bowl", "mint_bowl", "empty", "unknown"}
    if not isinstance(obs, dict) or set(obs) != {"yellow","mint","left_grip","right_grip","mint_in_box","mint_released","evidence"}:
        raise ReviewError("模型返回的观察字段不完整")
    for bowl in ("yellow", "mint"):
        values = obs[bowl]
        if (not isinstance(values, dict) or set(values) != COLORS or
                any(v is not None and (type(v) is not int or v < 0) for v in values.values())):
            raise ReviewError("碗内计数格式错误")
    for field, allowed in (("left_grip", grips), ("right_grip", grips),
                           ("mint_in_box", {"inside","outside","partial","unknown"})):
        if not isinstance(obs[field], str) or obs[field] not in allowed:
            raise ReviewError("夹持或入框结果格式错误")
    if obs["mint_released"] is not None and type(obs["mint_released"]) is not bool:
        raise ReviewError("松爪结果格式错误")
    evidence = obs["evidence"]
    if (not isinstance(evidence, dict) or set(evidence) != set(CAMERAS) or
            any(not isinstance(v, str) or not v.strip() or len(v) > 500 for v in evidence.values())):
        raise ReviewError("模型缺少三路可见证据")
    return obs


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def env_value(name):
    value = os.getenv(name)
    if value or os.name != "nt":
        return value or ""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
            value, _ = winreg.QueryValueEx(env, name)
            return value if isinstance(value, str) else ""
    except OSError:
        return ""


def model_id():
    model = env_value("AGENT_MODEL") or "qwen3.8-flash"
    if not re.fullmatch(r"qwen[0-9a-z._-]{1,64}", model):
        raise ReviewError("AGENT_MODEL 应为千问模型 ID")
    return model


def cloud_config():
    url, key = env_value("AGENT_CHAT_URL"), env_value("AGENT_API_KEY")
    if not ENDPOINT.fullmatch(url) or not key.strip() or any(c.isspace() for c in key):
        raise ReviewError("请在本机配置实际北京业务空间的 AGENT_CHAT_URL 和 AGENT_API_KEY")
    return model_id(), url, key


def observe_jpegs(case, images):
    if case not in (4, 6) or len(images) != len(CAMERAS):
        raise ReviewError("百炼仅复核 D1 Case 4 或 6 的三路图像")
    model,url,key = cloud_config()
    prompt = PROMPT + (" 本轮有相似颜色干扰，请逐视角核对红色与橙色。" if case == 6 else "")
    content = [{"type":"text", "text":prompt}]
    for cam,image in zip(CAMERAS, images):
        content.extend([{"type":"text","text":cam}, image_block(image)])
    body = {"model":model,"messages":[{"role":"user","content":content}],
            "enable_thinking":False,"response_format":{"type":"json_object"},"max_tokens":800}
    req = Request(url, data=json.dumps(body).encode(), headers={
        "Authorization":"Bearer "+key, "Content-Type":"application/json"})
    try:
        with build_opener(NoRedirect()).open(req, timeout=20) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ReviewError("百炼响应超出读取上限")
        choice = json.loads(raw)["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ReviewError("模型未完整返回观察")
        observation = validate(json.loads(choice["message"]["content"]))
        if key in json.dumps(observation, ensure_ascii=False):
            raise ReviewError("模型回复含凭据信息，已丢弃")
    except HTTPError as e:
        raise ReviewError(f"百炼请求失败，HTTP {e.code}") from None
    except (TimeoutError, URLError):
        raise ReviewError("百炼请求超时或网络不可用") from None
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        raise ReviewError("百炼响应格式错误") from None
    return observation


def review(case, folder, at, send=False):
    if case not in (4, 6):
        raise ReviewError("该视觉复核只用于 D1 Case 4 和 Case 6")
    frames = pick_frames(folder, at)
    report = {"case":case, "model":model_id(), "mode":"preview", "requested_time":at,
              "source_frames":{cam:{"file":p.name,"source_unix_s":round(t,6)}
                               for cam,(p,t) in zip(CAMERAS,frames)}}
    if send:
        start = monotonic()
        if any(p.stat().st_size > 4_000_000 for p,_ in frames):
            raise ReviewError("录像单帧超过读取上限")
        report["observation"] = observe_jpegs(case, tuple(p.read_bytes() for p,_ in frames))
        report.update(mode="api_review", latency_s=round(monotonic()-start,3))
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("case", type=int, choices=[4,6])
    cli.add_argument("capture", type=Path)
    cli.add_argument("--at", required=True, help="含时区的相机源时间")
    cli.add_argument("--send", action="store_true", help="发送这组三路录像帧到百炼")
    args = cli.parse_args()
    try:
        print(json.dumps(review(args.case,args.capture,args.at,args.send), ensure_ascii=False,indent=2))
    except (ValueError, OSError, KeyError, TypeError) as error:
        sys.exit(str(error) if isinstance(error,ReviewError) else "无法读取录像或配置，请检查输入格式")
