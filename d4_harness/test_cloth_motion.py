from pathlib import Path
import json
import os
import unittest
from unittest.mock import patch

import cv2

from cloth_motion import ClothMotion


class MotionDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.observer = ClothMotion()
        self.time = 0
        self.flat = ((140, 80, 160, 130), .85, .95, .03, (.94, .15, .12))
        self.open = {"valid": True, "jaw_state": "open", "cloth_near": True}
        self.closed = {"valid": True, "jaw_state": "closed", "cloth_near": True}

    def sample(self, shape, wrist, seconds=1):
        with patch.object(self.observer, "_shape", return_value=(*shape, (None, None))):
            for _ in range(round(seconds * 5)):
                self.time += .2
                result = self.observer.update(self.time, None, wrist, wrist)
        return result

    def test_side_requires_shape_motion_and_wrist_contact(self):
        self.sample(self.flat, self.open)
        tilted = ((120, 82, 140, 120), .61, .8, .18, (.63, .25, .83))
        self.assertFalse(self.sample(tilted, self.open)["partial_lift"])
        self.assertEqual(self.sample(tilted, self.closed)["side"], "right")
        bunched = ((116, 80, 135, 112), .70, .88, .04, (.87, .76, .94))
        result = self.sample(bunched, self.open)
        self.assertTrue(result["bunched"])
        self.assertFalse(result["compact_fold_like"])
        compact = ((100, 70, 150, 83), .85, .95, .035, None)
        self.assertTrue(self.sample(compact, self.open)["compact_fold_like"])

    def test_crop_translation_and_static_terminal_are_not_actions(self):
        self.assertIsNone(self.observer.update(.1, None, {}, {})["clear"])
        self.sample(self.flat, self.open)
        moved = ((100, 56, 160, 130), .85, .95, .12, (.94, .15, .12))
        self.assertFalse(self.sample(moved, self.closed)["asymmetric"])
        self.time += 5
        self.assertFalse(self.sample(moved, self.closed)["compact_fold_like"])

    def observed_clip(self, start, end):
        root = Path(__file__).resolve().parent
        recordings = Path(os.environ.get("D4_RECORDINGS", root.parent / "field_pack" / "425_d4"))
        raw = recordings / "local-observation-20261127224821-wrBCX2"
        records = Path(os.environ.get("D4_REFERENCE_FRAMES", root / "runs" / "20261127-224821-ethernet" / "observation" / "live-frames.jsonl"))
        if not raw.is_dir() or not records.is_file():
            self.skipTest("local 425 recording unavailable")
        with records.open(encoding="utf8") as source:
            for line in source:
                row = json.loads(line)
                clock = row["localTime"][11:23]
                if clock < start:
                    continue
                if clock > end:
                    break
                view = row["views"]["head"]
                image = cv2.imread(str(raw / view["file"])) if view["quality"] == "ok" else None
                yield clock, self.observer.update(row["t"], image, row["evidence"]["left"], row["evidence"]["right"])

    def test_425_unilateral_gather_and_retry(self):
        events = {}
        for clock, obs in self.observed_clip("22:52:03", "22:54:04"):
            for key in ("partial_lift", "bunched", "compact_fold_like"):
                if obs[key]:
                    events.setdefault(key, (clock, obs["side"]))
        self.assertEqual(events["partial_lift"][1], "right")
        for key, low, high in (("partial_lift", "22:52:20", "22:52:29"),
                               ("bunched", "22:53:08", "22:53:13"),
                               ("compact_fold_like", "22:54:01", "22:54:03")):
            self.assertTrue(low <= events[key][0] <= high, events)

    def test_425_near_edge_transfer_with_loop_on_far_left(self):
        events = {}
        for clock, obs in self.observed_clip("22:55:30", "22:56:11"):
            for key in ("workspace_empty", "flat_reference", "bilateral_transfer", "bilateral_turn"):
                if obs[key]:
                    events.setdefault(key, clock)
            if obs["bilateral_turn"]:
                self.assertEqual(obs["transfer_direction"], "near_to_far")
        self.assertEqual(list(events), ["workspace_empty", "flat_reference", "bilateral_transfer", "bilateral_turn"])
        self.assertTrue("22:56:04" < events["bilateral_transfer"] < "22:56:09")
