"""Regression checks for the warm-cast mint bowl on the blue-grey mat."""

import unittest
from pathlib import Path

import cv2
import numpy as np

from rsi_vision import inspect_front


class MintOnMat(unittest.TestCase):
    def setUp(self):
        self.image = np.full((360,640,3), (112,38,183), np.uint8)
        cv2.ellipse(self.image, (280,125), (36,30), 0, 0, 360, (51,29,150), -1)
        cv2.ellipse(self.image, (280,134), (25,15), 0, 0, 360, (38,24,198), -1)

    def mint(self):
        return inspect_front(cv2.cvtColor(self.image, cv2.COLOR_HSV2BGR),occupied_bowls=True).mint

    def test_empty_and_blue_in_bowl(self):
        self.assertEqual(self.mint().cubes, ())
        cv2.rectangle(self.image,(275,120),(288,133),(109,225,140),-1)
        self.assertEqual(self.mint().cubes, ("blue",))

    def test_gripper_crossing_rim(self):
        cv2.rectangle(self.image,(274,90),(284,124),(23,5,38),-1)
        candidate = self.mint()
        self.assertTrue(candidate is None or not candidate.readable)

    def test_mat_or_single_flat_glare_does_not_become_empty_bowl(self):
        self.image[:] = (112,38,183)
        self.assertIsNone(self.mint())
        cv2.ellipse(self.image,(320,200),(40,32),0,0,360,(38,24,201),-1)
        self.assertIsNone(self.mint())

    def test_recorded_empty_bowls(self):
        file = Path(__file__).parent / "runs/local-observation-20261128190914-VcaEFL/head-1795864210695-280.jpg"
        if not file.exists():
            self.skipTest("425 field recording is not installed")
        view = inspect_front(file.read_bytes(), occupied_bowls=True)
        for b in (view.yellow, view.mint):
            self.assertTrue(b.readable)
            self.assertGreaterEqual(b.coverage, .82)
            self.assertEqual(b.cubes, ())


if __name__ == "__main__":
    unittest.main()
