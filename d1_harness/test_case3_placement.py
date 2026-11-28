import unittest
from pathlib import Path

import cv2
import numpy as np

from case3_placement import placement_reading


def wrist_scene(cube, bowl, open_jaws=False, center=(163,119)):
    hsv = np.full((240,320,3), (0,0,200), np.uint8)
    bowls = {"yellow":(27,180,200), "mint":(75,36,175)}
    blocks = {"blue":(112,185,185), "red":(2,215,190)}
    cv2.ellipse(hsv, center, (65,59), 0, 0, 360, bowls[bowl], -1)
    left,right = (124,203) if open_jaws else (143,181)
    cv2.rectangle(hsv, (left-30,126), (left-1,229), (0,0,30), -1)
    cv2.rectangle(hsv, (right,126), (right+30,229), (0,0,30), -1)
    cv2.rectangle(hsv, (143,132), (180,168), blocks[cube], -1)
    return cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR)


class PlacementVision(unittest.TestCase):
    def get_image(self, run_name, name):
        path = Path(__file__).parent/"runs"/run_name/name
        if not path.is_file():
            self.skipTest("425 wrist recording is not available")
        return path.read_bytes()

    def test_both_cube_colors_and_both_destinations(self):
        for cube in ("red","blue"):
            for bowl in ("yellow","mint"):
                with self.subTest(cube=cube, bowl=bowl):
                    evidence = placement_reading(wrist_scene(cube,bowl))
                    self.assertEqual((evidence.cube,evidence.bowl), (cube,bowl))
                    self.assertLess(evidence.distance,1.)

    def test_loose_cube_between_open_jaws_is_not_a_placement(self):
        image = wrist_scene("blue","yellow",open_jaws=True)
        self.assertIsNone(placement_reading(image))

    def test_bowl_far_to_the_side_is_not_an_inside_projection(self):
        evidence = placement_reading(wrist_scene("blue","yellow",center=(58,109)))
        self.assertTrue(evidence is None or evidence.distance > 1.)

    def test_recorded_approach_and_release(self):
        run = "local-observation-20261128190914-VcaEFL"
        names = ("left-1795864377264-1112.jpg", "left-1795864377664-1114.jpg",
                 "left-1795864378065-1116.jpg", "left-1795864378465-1118.jpg")
        observed = [placement_reading(self.get_image(run,n)) for n in names]
        self.assertTrue(all((r.cube,r.bowl) == ("blue","yellow") for r in observed))
        self.assertGreater(observed[0].distance,1.)
        self.assertLess(observed[-1].distance,.5)
        for previous, following in zip(observed,observed[1:]):
            self.assertLess(following.distance,previous.distance)
            self.assertGreater(following.diameter,previous.diameter)
        self.assertIsNone(placement_reading(self.get_image(run,"left-1795864378866-1120.jpg")))

    def test_projecting_over_a_bystander_bowl_while_moving_away(self):
        run = "local-observation-20261128184834-juvH0L"
        names = ("left-1795862987892-364.jpg", "left-1795862988293-366.jpg",
                 "left-1795862988693-368.jpg")
        observed = [placement_reading(self.get_image(run,n)) for n in names]
        self.assertTrue(all((r.cube,r.bowl) == ("blue","yellow") for r in observed))
        self.assertLess(observed[0].distance,1.)
        self.assertGreater(observed[2].distance,1.)
        self.assertLess(observed[0].distance,observed[1].distance)
        self.assertLess(observed[1].distance,observed[2].distance)


if __name__ == "__main__":
    unittest.main()
