from pathlib import Path
import unittest

import cv2
import numpy as np

from case3_wrist_bowls import case4_mint_red_visible


def tabletop(block=(314,202), color=(2,211,195), jaw=False, bowl=(68,28,165)):
    scene = np.full((360,640,3), (150,12,220), np.uint8)
    cv2.ellipse(scene,(314,203),(34,30),0,0,360,bowl,-1)
    cv2.rectangle(scene,(block[0]-8,block[1]-7),(block[0]+8,block[1]+7),color,-1)
    if jaw:
        for offset in (-13,9):
            cv2.rectangle(scene,(block[0]+offset,161),(block[0]+offset+4,block[1]+5),(0,0,36),-1)
    return cv2.cvtColor(scene,cv2.COLOR_HSV2BGR)


class MintBowlRedEvidence(unittest.TestCase):
    def test_enclosed_red_and_common_distractors(self):
        self.assertTrue(case4_mint_red_visible(tabletop()))
        for label,image in (
                ("blue in mint",tabletop(color=(110,210,160))),
                ("red beside mint",tabletop(block=(357,200))),
                ("red on rim",tabletop(block=(347,201))),
                ("red in yellow",tabletop(bowl=(29,190,220))),
                ("red between jaws",tabletop(jaw=True)),
                ("invalid JPEG",b"x")):
            with self.subTest(label=label):
                self.assertFalse(case4_mint_red_visible(image))

    def test_recorded_gripper_occlusion_and_released_red(self):
        run = Path(__file__).resolve().parents[1]/"field_pack/425_d4/local-observation-20261128194703-CiquiR"
        if not run.is_dir():
            self.skipTest("425 Case 4 recording is not installed")
        for name,expected in (("head-1795866929876-2529.jpg",False),
                              ("head-1795866934879-2554.jpg",True),
                              ("head-1795866959705-2678.jpg",True)):
            with self.subTest(frame=name):
                self.assertEqual(case4_mint_red_visible((run/name).read_bytes()),expected)

    def test_correct_blue_in_recorded_mint_bowl(self):
        run=Path(__file__).parent/"runs/local-observation-20261128194151-tjRdT2"
        file=run/"head-1795866260460-743.jpg"
        if not file.exists():
            self.skipTest("425 Case 3 successful trial is not installed")
        self.assertFalse(case4_mint_red_visible(file.read_bytes()))


if __name__ == "__main__":
    unittest.main()
