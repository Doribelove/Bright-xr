"""Regression checks for D4 start projection comparisons."""

from copy import deepcopy
from pathlib import Path
import json
import os
import unittest
from compare_start import compare, raw_dir, start_window


class StartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        evidence = Path(__file__).resolve().parent / "validation" / "start-comparison.json"
        cls.reference = json.loads(evidence.read_text(encoding="utf8"))["reference"]

    def test_identical_and_translated(self):
        a = self.reference
        self.assertGreaterEqual(a["frames"],6)
        same = compare(a, deepcopy(a))
        self.assertEqual(same["status"],"comparable_projection")
        self.assertEqual(set(same["differences"].values()),{0.})
        shifted = deepcopy(a)
        for p in shifted["coordinates_xy"].values():
            p[0] += a["widths"]["near"] * .3
        delta = compare(a,shifted)
        self.assertEqual(delta["status"],"different_projection")
        self.assertAlmostEqual(delta["differences"]["loop_widths"],.3)

    def test_missing_window_and_changed_view(self):
        self.assertEqual(compare(None,self.reference)["status"],"unknown")
        b = deepcopy(self.reference)
        b["table_edge_mid_y_and_degrees"][0] += .06
        self.assertEqual(compare(self.reference,b)["status"],"different_viewpoint")

    def test_real_far_left_loop_in_second_placement(self):
        root = Path(__file__).resolve().parent
        frames = Path(os.environ.get("D4_REFERENCE_FRAMES", root / "runs/20261127-224821-ethernet/observation/live-frames.jsonl"))
        if not frames.is_file():
            self.skipTest("连续两次摆布的 425 录像未安装")
        recordings = os.environ.get("D4_RECORDINGS")
        raw = Path(recordings) / "local-observation-20261127224821-wrBCX2" if recordings else raw_dir(frames,None)
        if raw is None or not raw.is_dir():
            self.skipTest("425 原始 JPEG 未安装")
        first = start_window(frames,raw,"22:50:40","22:52:04")
        second = start_window(frames,raw,"22:55:36.900","22:55:50")
        self.assertIsNotNone(second)
        self.assertLess(second["coordinates_xy"]["loop"][0], .43)
        self.assertGreater(first["coordinates_xy"]["loop"][0], .65)
        result = compare(first,second)
        self.assertEqual(result["status"],"different_projection")
        self.assertEqual(set(result["exceeds"]),{"corner_widths","loop_widths"})
