import unittest

import cv2
import numpy as np

from case3_wrist import read_grasp


def wrist(gap, cube=None, missing_pad=False):
    hsv = np.full((240,320,3), (0, 0, 180), np.uint8)
    lo, hi = 160-gap//2, 160+gap//2
    cv2.rectangle(hsv,(lo-24,129),(lo-1,205),(0,0,30),-1)
    if not missing_pad:
        cv2.rectangle(hsv,(hi,129),(hi+26,205),(0,0,38),-1)
    if cube:
        hue, x, y = cube
        cv2.rectangle(hsv,(x-17,y-17),(x+16,y+16),(hue,200,165),-1)
    return cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR)


class WristEvidence(unittest.TestCase):
    def test_cube_touches_both_pads(self):
        for hue, color in [(1,"red"), (111,"blue")]:
            with self.subTest(color=color):
                frame = wrist(34,(hue,160,131))
                self.assertEqual(read_grasp(frame),color)
                ok, jpeg = cv2.imencode(".jpg",frame)
                self.assertTrue(ok)
                self.assertEqual(read_grasp(jpeg.tobytes()),color)

    def test_approach_does_not_confirm_contact_or_empty(self):
        self.assertIsNone(read_grasp(wrist(72,(1,160,131))))
        self.assertIsNone(read_grasp(wrist(34,(1,154,117))))
        self.assertIsNone(read_grasp(wrist(34,(111,160,131),missing_pad=True)))

    def test_open_empty_pads_need_positive_image_evidence(self):
        self.assertEqual(read_grasp(wrist(72)), "empty")
        self.assertIsNone(read_grasp(wrist(72,missing_pad=True)))
        self.assertIsNone(read_grasp(wrist(34)))
        self.assertIsNone(read_grasp(np.zeros((240,320,3), np.uint8)))
        self.assertIsNone(read_grasp(np.zeros((180,320,3), np.uint8)))


if __name__=="__main__":
    unittest.main()
