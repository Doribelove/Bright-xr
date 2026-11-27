"""Follow a newly recording, local 425 samples.jsonl and journal D4 visual decisions."""

import argparse
from collections import Counter, deque
from datetime import datetime
import json
import math
import os
from pathlib import Path, PureWindowsPath
import time

import cv2

from detector import INSTRUCTION, Observer
from replay import CAMERAS, Frame, decode_jpeg, json_text, local_string, source_seconds, sync_groups


SKEW = .080
PAIR_WAIT = .32
JPEG_WAIT = 1.2
FRESH = 2.0
ARTIFACTS = ("live-status.json", "live-events.jsonl", "live-frames.jsonl")


class Tail:
    """Only consume newline-terminated records. A producer can split a UTF-8 character."""

    def __init__(self, path):
        self.path = path
        self.offset = 0

    def lines(self):
        if not self.path.exists():
            return
        with self.path.open("rb") as f:
            if os.fstat(f.fileno()).st_size < self.offset:
                raise ValueError("采集索引被截短，请为新试次使用新的采集目录。")
            f.seek(self.offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break
                self.offset += len(line)
                yield line


def jpeg_complete(path):
    """A truncated JPEG may decode successfully with grey padding."""
    try:
        with path.open("rb") as f:
            if f.read(2) != b"\xff\xd8":
                return False
            # The 425 head encoder pads complete JPEG buffers to an 8-byte boundary.
            f.seek(max(0, os.fstat(f.fileno()).st_size - 32))
            return f.read().rstrip(b"\0").endswith(b"\xff\xd9")
    except (OSError, ValueError):
        return False


class Monitor:
    def __init__(self, source, out, started=None):
        self.source, self.out = Path(source).resolve(), Path(out).resolve()
        if self.out == self.source or self.source in self.out.parents:
            raise ValueError("观察输出目录须位于原始录像目录之外。")
        self.out.mkdir(parents=True, exist_ok=True)
        if any((self.out / name).exists() for name in ARTIFACTS):
            raise ValueError("观察输出已存在，请为本试次选择全新的输出目录。")
        self.started = time.time() if started is None else started
        self.tail = Tail(self.source / "samples.jsonl")
        self.pending = {k: {} for k in CAMERAS}
        self.seen = set()
        self.last_source = {}
        self.seen_rx = {}
        self.recent = deque(maxlen=3)
        self.stats = Counter()
        self.state = {}
        self.latest = None
        self.last_t = None
        self.observer = Observer()
        self.next_snapshot = 0
        self.finished_at = None
        self.status_path = self.out / ARTIFACTS[0]
        self.events = (self.out / ARTIFACTS[1]).open("x", encoding="utf-8", buffering=1)
        self.frames = (self.out / ARTIFACTS[2]).open("x", encoding="utf-8", buffering=1)

    def close(self):
        self.frames.close()
        self.events.close()

    def collect(self, mono):
        for line in self.tail.lines():
            try:
                data = json.loads(line)
                name = data["stream"]
                if name not in (*CAMERAS, "inference", "recording"):
                    continue
                when = datetime.fromisoformat(data["rxUtc"])
                if when.tzinfo is None:
                    raise ValueError("timezone missing")
                rx = when.timestamp()
                if rx < self.started - FRESH:
                    self.stats["beforeLiveWindow"] += 1
                    continue
                if name not in CAMERAS:
                    if type(data.get("state")) is int:
                        self.state[name] = {"state": data["state"], "rxEpoch": rx}
                    continue
                file = data["file"]
                if not isinstance(file, str) or PureWindowsPath(file).name != file or Path(file).suffix.lower() not in (".jpg", ".jpeg"):
                    raise ValueError("invalid JPEG filename")
                self.seen_rx[name] = max(rx, self.seen_rx.get(name, rx))
                stamp = source_seconds(data.get("sourceStamp"))
                if stamp is None:
                    self.stats["missingSourceStamp"] += 1
                    continue
                key = (name, stamp)
                if key in self.seen or stamp <= self.last_source.get(name, -math.inf):
                    self.stats["repeatedOrLateSource"] += 1
                    continue
                self.seen.add(key)
                self.pending[name][file] = (Frame(name, file, rx, stamp), mono)
            except (KeyError, ValueError, TypeError, OverflowError, OSError):
                self.stats["invalidRows"] += 1

    def process(self, mono):
        cameras = {name: sorted((f for f, _ in values.values()), key=lambda f: f.rx)
                   for name, values in self.pending.items()}
        for rx, views in sync_groups(cameras, SKEW):
            arrival = min(self.pending[n][f.file][1] for n, (f, _, _) in views.items())
            age = mono - arrival
            if age < PAIR_WAIT:
                break
            # Keep ordering, so a slower JPEG can still contribute to its original group.
            written = {n: jpeg_complete(self.source / f.file) for n, (f, _, _) in views.items()}
            if not all(written.values()) and age < JPEG_WAIT:
                break
            images, refs, source_times = [], {}, []
            for name in CAMERAS:
                if name not in views:
                    images.append(None)
                    refs[name] = {"quality": "missing_or_stale"}
                    continue
                f, _, _ = views[name]
                del self.pending[name][f.file]
                source_times.append(f.source)
                late = f.source <= self.last_source.get(name, -math.inf)
                self.last_source[name] = max(f.source, self.last_source.get(name, -math.inf))
                if late:
                    image, quality = None, "out_of_order_source"
                elif not written[name]:
                    image, quality = None, "incomplete_jpeg"
                else:
                    image, quality = decode_jpeg(self.source, f)
                images.append(image)
                refs[name] = {"file": f.file, "quality": quality, "rxEpoch": f.rx, "sourceEpoch": f.source}
                if quality != "ok":
                    self.stats[quality] += 1
            # A late group may arrive after an otherwise healthy three-camera observation.
            # Reordering time with nextafter would give that stale image a fresh timestamp.
            if self.last_t is not None and rx <= self.last_t:
                self.stats["lateGroups"] += 1
                continue
            complete = all(img is not None for img in images)
            if complete:
                self.recent.append(min(ref["rxEpoch"] for ref in refs.values()))
            self.stats["groups"] += 1
            self.stats["triplets"] += int(complete)
            result = self.observer.update(rx, *images)
            result.update({"t": rx, "localTime": local_string(rx), "views": refs,
                           "maxSourceSkewMs": round((max(source_times)-min(source_times))*1000, 3)})
            self.frames.write(json_text(result) + "\n")
            if (self.latest is None or result["events"] or
                    any(result[k] != self.latest[k] for k in ("stage", "motion_phase"))):
                event = {k: result[k] for k in ("localTime", "stage", "motion_phase", "events", "event", "decision", "views")}
                event.update(work_order=result.get("work_order"), episode=result.get("episode"))
                self.events.write(json_text(event) + "\n")
                print(json_text(event), flush=True)
            self.last_t = rx
            self.latest = result

    def snapshot(self, now, state):
        recent = len(self.recent) == 3 and all(-.2 <= now - rx <= FRESH for rx in self.recent)
        ready = state == "observing" and recent
        if state == "observing" and not ready:
            state = "camera_stale" if self.recent and now - self.recent[-1] > FRESH else "waiting_for_sync"
        return {
            "instruction": INSTRUCTION, "started": local_string(self.started), "updated": local_string(now),
            "capture": str(self.source), "status": state, "cameraReady": ready,
            "stage": self.latest["stage"] if self.latest else None,
            "work_order": self.latest.get("work_order") if self.latest else None,
            "episode": self.latest.get("episode") if self.latest else None,
            "motion_phase": self.latest["motion_phase"] if self.latest else None,
            "decision": self.latest["decision"] if self.latest else None,
            "latestFrame": local_string(self.last_t) if self.last_t is not None else None,
            "lastTriplet": local_string(self.recent[-1]) if self.recent else None,
            "sourceLimitMs": int(SKEW * 1000), "cameraLastRx": {k: local_string(v) for k, v in self.seen_rx.items()},
            "robotState": {k: {**v, "fresh": 0 <= now-v["rxEpoch"] <= FRESH} for k,v in self.state.items()},
            "counts": dict(self.stats),
        }

    def poll(self, now, mono):
        self.collect(mono)
        self.process(mono)
        summary = self.source / "summary.json"
        if self.finished_at is None and summary.is_file():
            try:
                ended = json.loads(summary.read_text(encoding="utf-8")).get("endUtc")
            except (OSError, ValueError):
                ended = None
            if ended:
                self.finished_at = mono
        done = self.finished_at is not None and mono-self.finished_at >= JPEG_WAIT and not any(self.pending.values())
        state = "finished" if done else "observing" if self.seen_rx else "waiting_for_cameras"
        if mono >= self.next_snapshot or done:
            self.write_status(now, state)
            self.next_snapshot = mono + .25
        return done

    def write_status(self, now, state):
        temp = self.status_path.with_suffix(".tmp")
        temp.write_text(json_text(self.snapshot(now, state)) + "\n", encoding="utf-8")
        # Windows preview/readers can briefly hold a non-delete-sharing handle.
        for attempt in range(5):
            try:
                temp.replace(self.status_path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(.025)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path, help="本次采集目录，可在采集写入前启动观察")
    parser.add_argument("--out", type=Path, required=True, help="新的本机分析输出目录")
    args = parser.parse_args()
    cv2.setNumThreads(1)
    mon = Monitor(args.recording, args.out)
    try:
        while not mon.poll(time.time(), time.monotonic()):
            time.sleep(.05)
    except KeyboardInterrupt:
        mon.write_status(time.time(), "observer_stopped")
    finally:
        mon.close()


if __name__ == "__main__":
    main()
