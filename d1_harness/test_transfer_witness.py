import unittest

import cv2
import numpy as np

from case3_placement import Placement
from case3_wrist import read_grasp
from transfer_witness import TransferWitness, open_rim


def opened(name):
    hsv=np.full((240,320,3),(0,0,180),np.uint8)
    if name:
        fill=(28,160,195) if name=="yellow" else (75,38,178)
        cv2.ellipse(hsv,(160,139),(72,64),0,0,360,fill,-1)
        cv2.rectangle(hsv,(143,113),(177,146),(0,0,183),-1)
    for left,right in ((81,115),(205,239)):
        cv2.rectangle(hsv,(left,143),(right,229),(0,0,23),-1)
    return cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR)


S = ("mint",.35,.45)
EXIT = ("mint",1.30,.37)
FAR = ("yellow",1.40,.29)
NEAR = ("yellow",.45,.38)


class WitnessTests(unittest.TestCase):
    def setUp(self):
        self.w=TransferWitness()
        self.plan=dict(source_s=90.,source="mint",color="red",destination="yellow")
        self.stamp=100.
        self.images = {name:opened(name) for name in ("yellow","mint",None)}

    def feed(self,grasp,rim=None,*,open_above=None,step=.2,left=True,other="empty",table=False):
        self.stamp+=step
        which,second=("left","right") if left else ("right","left")
        placements={which:Placement("red",*rim)} if rim else {}
        wrists=(self.images[open_above],self.images[None])
        return self.w.update(self.stamp,self.plan,{which:grasp,second:other},placements,
                             wrists if left else wrists[::-1],table_released=table)

    def pickup(self):
        self.feed("empty",open_above="mint")
        self.feed("empty",open_above="mint")
        self.feed("red",S)
        self.feed("red",S)
        self.feed("red",EXIT)

    def put(self):
        self.feed("red",FAR)
        self.feed("red",("yellow",1.01,.32))
        self.feed("red",NEAR)
        self.feed("red",NEAR)
        self.feed("empty",open_above="yellow")
        return self.feed("empty",open_above="yellow")

    def test_empty_rims_and_empty_table_are_distinguishable(self):
        for name in ("mint","yellow"):
            self.assertEqual(read_grasp(self.images[name]),"empty")
            self.assertEqual(open_rim(self.images[name])[0],name)
        self.assertIsNone(open_rim(self.images[None]))

    def test_same_hand_source_departure_destination_and_release(self):
        self.pickup()
        self.feed("red")
        self.assertTrue(self.put())
        self.stamp+=2
        self.pickup()
        self.assertFalse(self.put())

    def test_pickup_from_table_or_destination_only_do_not_count(self):
        for initial in (None,"yellow"):
            self.w=TransferWitness()
            self.feed("empty",open_above=initial)
            self.feed("empty",open_above=initial)
            self.feed("red",S)
            self.feed("red",S)
            self.feed("red",EXIT)
            self.assertFalse(self.put())
        self.w=TransferWitness()
        self.assertFalse(self.put())

    def test_missing_frame_gap_handoff_or_ambiguous_same_color_break_trace(self):
        for sample in (lambda:self.feed(None),lambda:self.feed("red",step=.85),
                       lambda:self.feed("red",left=False),lambda:self.feed("red",other="red")):
            self.w=TransferWitness()
            self.pickup()
            sample()
            self.assertFalse(self.put())

    def test_wrong_release_area_does_not_count(self):
        self.pickup()
        self.feed("red",FAR)
        self.feed("red",("yellow",.95,.32))
        self.feed("red",NEAR)
        self.feed("red",NEAR)
        self.feed("empty",open_above="mint")
        self.assertFalse(self.feed("empty",open_above="mint"))

    def test_turning_away_at_destination_discards_approach(self):
        self.pickup()
        self.feed("red",FAR)
        self.feed("red",("yellow",.95,.32))
        self.feed("red",NEAR)
        self.feed("red",NEAR)
        self.feed("red",FAR)
        self.feed("empty",open_above="yellow")
        self.assertFalse(self.feed("empty",open_above="yellow"))

    def test_table_needs_original_reserved_return_evidence_and_transit(self):
        self.plan["destination"]="table"
        for transit,surface,expected in ((True,True,True),(True,False,False),(False,True,False)):
            self.w=TransferWitness()
            self.pickup()
            if transit:
                self.feed("red")
                self.feed("red")
            self.feed("empty",table=surface)
            self.assertEqual(self.feed("empty",table=surface),expected)

    def test_new_plan_drops_identity_and_unsupported_colors_stay_unknown(self):
        self.pickup()
        self.plan["source_s"]=self.stamp
        self.assertFalse(self.put())
        for color in ("orange","green"):
            self.plan["color"]=color
            self.pickup()
            self.assertFalse(self.put())


if __name__=="__main__":
    unittest.main()
