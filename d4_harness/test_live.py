import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO

import cv2
import numpy as np

from detector import INSTRUCTION
from live import Monitor, PAIR_WAIT, FRESH


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.raw = Path(self.temp.name) / "capture"
        self.out = Path(self.temp.name) / "analysis"
        self.raw.mkdir()
        self.t0 = 1_800_000_000.
        self.monitor = Monitor(self.raw, self.out, self.t0)
        self.addCleanup(self.monitor.close)
        ok, data = cv2.imencode(".jpg", np.full((160, 240, 3), 190, dtype=np.uint8))
        self.assertTrue(ok)
        self.jpeg = data.tobytes()

    def row(self, camera, rx, stamp, ident=None):
        ns = round(stamp*1e9)
        rid = str(round(stamp*1000)) if ident is None else ident
        return {"stream": camera,
                "file": f"{camera}-{rid}.jpg",
                "rxUtc": datetime.fromtimestamp(self.t0+rx, timezone.utc).isoformat(),
                "sourceStamp": {"sec": 15+ns//10**9, "nanosec": ns%10**9}}

    def append_bytes(self, data):
        with (self.raw / "samples.jsonl").open("ab") as f:
            f.write(data)

    def publish(self, row, jpeg=None):
        self.append_bytes(json.dumps(row).encode()+b"\n")
        if jpeg is not None:
            (self.raw / row["file"]).write_bytes(jpeg)

    def poll(self, seconds):
        with redirect_stdout(StringIO()):
            return self.monitor.poll(self.t0+seconds, seconds)

    def test_journal_races_and_jpeg_completion(self):
        self.poll(0)
        rows = [self.row(n, .04*i, .015*i) for i,n in enumerate(("head", "left", "right"))]
        self.publish(rows[0], self.jpeg+b"\0"*7)
        self.publish(rows[1], self.jpeg[:-28])
        last = json.dumps(rows[2]).encode()+b"\n"
        self.append_bytes(last[:19])
        self.poll(.08)
        self.append_bytes(last[19:])
        self.poll(.16)
        self.poll(PAIR_WAIT+.1)
        self.assertIsNone(self.monitor.latest)
        (self.raw/rows[1]["file"]).write_bytes(self.jpeg)
        (self.raw/rows[2]["file"]).write_bytes(self.jpeg)
        self.poll(.65)
        r = self.monitor.latest
        self.assertEqual(r["instruction"], INSTRUCTION)
        self.assertEqual(r["maxSourceSkewMs"], 30)
        self.assertTrue(all(v["quality"]=="ok" for v in r["views"].values()))
        persisted = json.loads((self.out/"live-events.jsonl").read_text("utf-8"))
        self.assertEqual(persisted["stage"], "夹角")
        self.assertEqual(self.monitor.stats["triplets"], 1)

    def test_camera_ready_expires_and_source_wins_over_receive_clock(self):
        for group in range(3):
            for i,n in enumerate(("head", "left", "right")):
                later = group*.32
                self.publish(self.row(n, later+.13*i, later+.012*i), self.jpeg)
            self.poll(later+.27)
        self.poll(1.35)
        status = self.monitor.snapshot(self.t0+1.35, "observing")
        self.assertTrue(status["cameraReady"])
        self.assertEqual(status["counts"]["triplets"], 3)
        self.assertFalse(self.monitor.snapshot(self.t0+FRESH+2, "observing")["cameraReady"])
        # A duplicate source stamp with a new filename or reception cannot establish readiness.
        self.publish(self.row("right", 4, .664, "duplicate"), self.jpeg)
        self.poll(4.1)
        self.assertEqual(self.monitor.stats["repeatedOrLateSource"], 1)

    def test_three_way_span_not_anchor_distance_and_missing_clock(self):
        # Head-left and head-right distances each pass, but left-right is 140 ms.
        for name, stamp in (("head", 1), ("left", .93), ("right", 1.07)):
            self.publish(self.row(name, 0, stamp), self.jpeg)
        no_clock = self.row("right", .1, 1.01, "invalid_clock")
        no_clock["sourceStamp"] = None
        self.publish(no_clock, self.jpeg)
        self.poll(.12)
        self.poll(.8)
        self.assertEqual(self.monitor.stats["triplets"], 0)
        self.assertEqual(self.monitor.stats["missingSourceStamp"], 1)
        self.assertFalse(self.monitor.snapshot(self.t0+.9, "observing")["cameraReady"])

    def test_finished_capture_drains_and_refuses_history(self):
        for i,n in enumerate(("head","left","right")):
            self.publish(self.row(n,-3600,.017*i), self.jpeg)
        (self.raw/"summary.json").write_text('{"endUtc":"2026-11-27T12:00:00Z"}')
        self.assertFalse(self.poll(0))
        self.assertTrue(self.poll(2))
        status = json.loads((self.out/"live-status.json").read_text("utf-8"))
        self.assertEqual(status["status"], "finished")
        self.assertFalse(status["cameraReady"])
        self.assertEqual(status["counts"]["beforeLiveWindow"], 3)
        self.assertFalse((self.out/"live-frames.jsonl").read_text("utf-8"))
