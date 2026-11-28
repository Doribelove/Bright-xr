"""Trace a single identified held block through a Case 4/6 correction."""
import math

import cv2
import numpy as np

from case3_placement import _rim_candidates
from rsi_vision import decode_image, paint


def open_rim(image):
    """Nearest unambiguous rim enclosing the open wrist tips; caller verified open pads."""
    frame = decode_image(image) if isinstance(image,bytes) else image
    if frame is None or not 1.30 <= frame.shape[1]/frame.shape[0] <= 1.37:
        return None
    frame = cv2.resize(frame,(320,240),interpolation=cv2.INTER_AREA)
    h,s,v = cv2.split(cv2.cvtColor(frame,cv2.COLOR_BGR2HSV))
    mint = (h>=53)&(h<=98)&(s>=9)&(s<=100)&(v>=80)
    masks = {"yellow":paint(h,s,v)["yellow_bowl"],"mint":mint}
    point = np.array([160.,139.])
    rims = sorted((dist,name,size) for name,mask in masks.items() for dist,size in _rim_candidates(mask,point))
    if (not rims or rims[0][0]>.68 or rims[0][2]<.24 or
            len(rims)>1 and rims[1][0]-rims[0][0]<.24):
        return None
    return rims[0][1],rims[0][2]


class TransferWitness:
    """A one-shot same-hand trace. Camera observations come from the current group."""
    def __init__(self):
        self.key = None
        self.last = None
        self._reset()

    def _reset(self):
        self.stage = "start"
        self.open_over = {}
        self.hand = None
        self.first = self.diameter = self.last_inside = 0.
        self.outside = None
        self.inside = None
        self.release_at = None

    def update(self,stamp,plan,grasps,placements,wrists,*,table_released=False):
        key = (plan["source_s"],plan["source"],plan["color"],plan["destination"]) if plan else None
        if key!=self.key:
            self.key,self.last = key,None
            self._reset()
        if (key is None or key[2] not in ("red","blue") or not math.isfinite(stamp)
                or stamp<=key[0] or self.last is not None and stamp<=self.last):
            return False
        if self.stage=="done":
            return False
        if self.last is not None and stamp-self.last>.60:
            self._reset()
        self.last = stamp
        _,src,color,dst = key
        hands = dict(zip(("left","right"),wrists))
        if len(hands)!=2:
            self._reset()
            return False
        if self.stage=="start":
            for hand,other in (("left","right"),("right","left")):
                grasp = grasps.get(hand)
                r = placements.get(hand)
                if grasp=="empty":
                    rim = open_rim(hands[hand])
                    if rim and rim[0]==src:
                        start,_,_ = self.open_over.get(hand,(stamp,stamp,rim[1]))
                        self.open_over[hand] = start,stamp,rim[1]
                    else:
                        self.open_over.pop(hand,None)
                    continue
                opened = self.open_over.pop(hand,None)
                if (not opened or opened[1]-opened[0]<.14 or stamp-opened[1]>.45 or
                        grasp!=color or grasps.get(other)!="empty" or r is None or
                        (r.bowl,r.cube)!=(src,color) or r.distance>.68 or
                        abs(r.diameter/opened[2]-1)>.20):
                    continue
                self.hand,self.stage,self.first,self.diameter = hand,"pickup",stamp,r.diameter
                self.last_inside = stamp
                break
            return False

        hand = self.hand
        other = "right" if hand=="left" else "left"
        grasp,r = grasps.get(hand),placements.get(hand)
        if grasps.get(other)==color or (r is not None and r.cube!=color):
            self._reset()
            return False
        if grasp=="empty":
            if dst=="table":
                eligible = self.stage in ("carrying","release") and table_released
            else:
                rim = open_rim(hands[hand])
                eligible = self.stage in ("at_destination","release") and rim and rim[0]==dst
            if (not eligible or grasps.get(other)!="empty" or
                    self.release_at is None and stamp-self.last_inside>.45):
                self._reset()
                return False
            if self.release_at is None:
                self.stage,self.release_at = "release",stamp
            elif stamp-self.release_at>=.14:
                self.stage = "done"
                return True
            return False
        if grasp!=color or self.stage=="release":
            self._reset()
            return False
        if self.stage=="pickup":
            if r is None or r.bowl!=src or r.distance>.9:
                self._reset()
            elif stamp-self.first>=.14:
                self.stage = "leaving"
            return False
        if self.stage=="leaving":
            if r is not None and r.bowl==src and r.distance>=1.15 and r.diameter<=self.diameter*.96:
                self.stage,self.first,self.last_inside = "carrying",stamp,float("-inf")
            elif r is not None and r.bowl!=src:
                self._reset()
            return False

        if dst=="table":
            if r is not None and r.distance<=1:
                self.last_inside = float("-inf")
            elif stamp-self.first >= .30:
                self.last_inside = stamp
            else:
                self.last_inside = float("-inf")
            return False
        if r is None or r.bowl!=dst:
            self.outside = self.inside = None
            self.stage = "carrying"
            return False
        if r.distance>=1.15:
            if self.outside is None:
                self.outside = stamp,r.diameter
            self.inside = None
            self.stage = "carrying"
        elif r.distance<=.70 and self.outside and stamp-self.outside[0]>=.28 and r.diameter>=1.06*self.outside[1]:
            if self.inside is None:
                self.inside = stamp
            if stamp-self.inside>=.14:
                self.stage,self.last_inside = "at_destination",stamp
        else:
            self.inside = None
            self.stage = "carrying"
        return False
