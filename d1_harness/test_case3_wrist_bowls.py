import unittest
from pathlib import Path

import cv2
import numpy as np

from case3_wrist_bowls import wrist_counts, wrist_excess


class WristBowls(unittest.TestCase):
    def setUp(self):
        self.hsv = np.full((300, 400, 3), (0, 0, 207), np.uint8)
        cv2.ellipse(self.hsv, (130,130), (64,49), 5, 0,360,(27,155,210),-1)
        cv2.ellipse(self.hsv, (288,140), (53,43), 0, 0,360,(78,33,174),-1)

    def rgb_frame(self):
        return cv2.cvtColor(self.hsv, cv2.COLOR_HSV2BGR)

    def test_counts_do_not_include_loose_or_nearby_blocks(self):
        for x,y in ((103,114),(138,126),(119,150),(40,175)):
            cv2.rectangle(self.hsv, (x-10,y-9), (x+10,y+9), (2,200,155), -1)
        for x,y in ((270,135),(301,150)):
            cv2.rectangle(self.hsv, (x-10,y-9), (x+10,y+9), (112,180,185), -1)
        seen = wrist_counts(self.rgb_frame())
        self.assertTrue(seen["yellow"].exact and seen["mint"].exact)
        self.assertEqual(seen["yellow"].lower, {"red":3})
        self.assertEqual(seen["mint"].lower, {"blue":2})
        self.assertEqual(wrist_excess(self.rgb_frame()), {"yellow", "mint"})

    def test_gripper_through_rim_and_clipped_bowl_do_not_confirm_stock(self):
        cv2.rectangle(self.hsv, (123,35), (135,133), (0,5,35), -1)
        cv2.rectangle(self.hsv, (136,119), (155,138), (2,200,155), -1)
        self.assertNotIn("yellow", wrist_counts(self.rgb_frame()))
        self.assertNotIn("mint", wrist_counts(self.rgb_frame()[:, :302]))

    def test_ambiguous_join_without_seam_is_a_lower_bound(self):
        cv2.rectangle(self.hsv, (96,110), (145,138), (3,200,177), -1)
        cv2.rectangle(self.hsv, (145,148), (164,167), (3,200,177), -1)
        bowl = wrist_counts(self.rgb_frame())["yellow"]
        self.assertFalse(bowl.exact)
        self.assertLess(bowl.lower.get("red",0), 3)

    def test_recorded_partial_overlap_with_and_without_geometric_separation(self):
        run = Path(__file__).parent / "runs/local-observation-20261128183135-D9S04k"
        if not run.is_dir():
            self.skipTest("425 wrist recording is not present")
        def seen(name):
            return wrist_counts((run/name).read_bytes())["yellow"]
        resolved = seen("left-1795861910478-75.jpg")
        self.assertEqual((resolved.lower.get("red"),resolved.exact), (3,True))
        ambiguous = seen("left-1795861910074-73.jpg")
        self.assertEqual((ambiguous.lower.get("red"), ambiguous.exact), (2,False))


if __name__ == "__main__":
    unittest.main()
