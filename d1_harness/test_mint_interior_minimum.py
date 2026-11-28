import unittest
from pathlib import Path

import cv2
import numpy as np

from case3_counts import Case3Scene
from case3_wrist_bowls import _overlapping_blue, mint_interior_minimum
from rsi_vision import Inventory, inspect_front


class MintMinimum(unittest.TestCase):
    def frame(self):
        hsv = np.full((250,400,3),(0,0,205),np.uint8)
        cv2.ellipse(hsv,(210,135),(52,44),-12,0,360,(75,48,167),-1)
        return hsv

    def test_unresolved_join_and_detached_loose_block(self):
        hsv = self.frame()
        cv2.rectangle(hsv,(191,125),(224,143),(110,190,163),-1)
        cv2.rectangle(hsv,(133,125),(150,141),(110,190,163),-1)
        scene = Case3Scene.from_views(Inventory(None,None,0),correction_head=cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR))
        self.assertEqual((scene.bowls['mint'].lower,scene.bowls['mint'].exact),({'blue':1},False))

    def test_shadowed_face_and_orange_cube_are_not_two_blues_or_a_red(self):
        hsv = self.frame()
        cv2.rectangle(hsv,(178,133),(203,151),(110,210,146),-1)
        cv2.rectangle(hsv,(193,133),(203,151),(110,210,62),-1)
        cv2.rectangle(hsv,(211,117),(234,139),(13,212,171),-1)
        cv2.rectangle(hsv,(211,117),(220,139),(5,212,160),-1)
        self.assertEqual(mint_interior_minimum(cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR)),{'blue':1})

    def test_gripper_crosses_the_rim(self):
        hsv = self.frame()
        cv2.rectangle(hsv,(204,55),(216,140),(0,8,29),-1)
        cv2.rectangle(hsv,(196,138),(215,154),(109,210,149),-1)
        self.assertEqual(mint_interior_minimum(cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR)),{})

    def test_elongated_convex_projection_does_not_count_as_two(self):
        blob = np.zeros((75,85),np.uint8)
        cv2.fillConvexPoly(blob,np.array([[7,25],[35,9],[70,25],[58,54],[15,58]],np.int32),1)
        self.assertFalse(_overlapping_blue(blob,78))

    def test_previous_case4_does_not_confuse_the_held_block_with_a_placement(self):
        folder = Path(__file__).parent/'runs/20261128-195506-c4-retry'
        if not folder.is_dir():
            self.skipTest('earlier 425 recording unavailable')
        for file, minimum in (('head-1795866928473-2522.jpg',{}),
                              ('head-1795866934879-2554.jpg',{'red':1}),
                              ('head-1795866981926-2789.jpg',{'red':1})):
            with self.subTest(frame=file):
                frame = (folder/file).read_bytes()
                head = inspect_front(frame,occupied_bowls=True)
                current = Case3Scene.from_views(head,case4_head=frame,correction_head=frame)
                self.assertEqual(current.bowls['mint'].lower,minimum)

    def test_released_and_touching_blocks_in_425_recordings(self):
        base = Path(__file__).resolve().parents[1]/'field_pack/425_d4'
        samples = {
            'local-observation-20261128203202-07DxVq':{
                'head-1795869638107-1511.jpg':{},
                'head-1795869639107-1513.jpg':{'red':1},
                'head-1795869662136-1559.jpg':{'red':1,'green':1},
                'head-1795869687661-1610.jpg':{'red':1,'green':1,'blue':1},
                'head-1795869698672-1632.jpg':{},
                'head-1795869699673-1634.jpg':{'red':1,'green':1,'blue':2},
                'head-1795869700673-1636.jpg':{'red':1,'green':1,'blue':2}},
            'local-observation-20261128204228-JaFJMq':{
                'head-1795869750122-7.jpg':{'red':1,'green':1,'blue':2}}}
        for folder,probes in samples.items():
            if not (base/folder).is_dir():
                self.skipTest('425 recording unavailable')
            for name,expected in probes.items():
                with self.subTest(frame=name):
                    frame = (base/folder/name).read_bytes()
                    self.assertEqual(mint_interior_minimum(frame),expected)
        frame = (base/folder/name).read_bytes()
        view = inspect_front(frame,occupied_bowls=True)
        unchanged = Case3Scene.from_views(view)
        scene = Case3Scene.from_views(view,correction_head=frame)
        self.assertNotIn('head_mint_interior',unchanged.sources)
        self.assertEqual(scene.bowls['mint'].lower,{'red':1,'green':1,'blue':2})
        self.assertFalse(scene.bowls['mint'].exact)
