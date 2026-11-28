"""Case 3 regressions for the occupied bowls on 425."""

import unittest

import cv2
import numpy as np

from rsi_vision import inspect_front


class Case3Vision(unittest.TestCase):
    def setUp(self):
        self.frame = np.full((360, 640, 3), (0, 0, 198), dtype=np.uint8)
        cv2.ellipse(self.frame, (211, 212), (40, 36), 0, 0, 360, (27, 154, 205), -1)
        cv2.ellipse(self.frame, (367, 151), (33, 27), 0, 0, 360, (78, 20, 144), -1)

    def view(self):
        return inspect_front(cv2.cvtColor(self.frame, cv2.COLOR_HSV2BGR), occupied_bowls=True)

    def test_two_blue_in_shadowed_mint_bowl(self):
        cv2.ellipse(self.frame, (367, 151), (33, 27), 0, 180, 360, (78, 22, 84), -1)
        for x in (349, 369):
            cv2.rectangle(self.frame, (x, 140), (x+14, 157), (110, 206, 145), -1)
        bowl = self.view().mint
        self.assertIsNotNone(bowl)
        self.assertTrue(bowl.readable)
        self.assertGreaterEqual(bowl.coverage, .82)
        self.assertEqual(bowl.cubes, ("blue", "blue"))

    def test_overlapping_red_blocks_do_not_become_two(self):
        for x, y in ((191, 198), (203, 204), (215, 209)):
            cv2.rectangle(self.frame, (x, y), (x+17, y+18), (2, 200, 166), -1)
        cv2.rectangle(self.frame, (204, 184), (219, 197), (64, 200, 125), -1)
        bowl = self.view().yellow
        self.assertTrue(bowl.readable)
        self.assertGreaterEqual(bowl.coverage, .82)
        self.assertEqual(bowl.cubes, ("cluster", "green"))

    def test_gripper_crossing_rim_hides_release(self):
        cv2.rectangle(self.frame, (208, 204), (224, 222), (2, 200, 166), -1)
        cv2.rectangle(self.frame, (202, 160), (209, 210), (0, 8, 48), -1)
        bowl = self.view().yellow
        self.assertTrue(bowl is None or not bowl.readable)

    def test_block_straddling_rim_is_unconfirmed(self):
        cv2.rectangle(self.frame, (230, 205), (249, 220), (2, 200, 166), -1)
        bowl = self.view().yellow
        self.assertTrue(bowl is None or not bowl.readable)


if __name__ == "__main__":
    unittest.main()
