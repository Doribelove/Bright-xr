"""Evidence that a former supply-block location is free or holds a returned block."""
import math

import cv2
import numpy as np

from rsi_vision import decode_image


class ReturnSurface:
    def __init__(self):
        self.sites = []
        self.reference_bowls = ()
        self.reserved = ()

    @staticmethod
    def _bowls(view):
        return tuple(b for b in (view.yellow, view.mint) if b and b.readable)

    @staticmethod
    def _patch(image, point, radius):
        h, w = image.shape[:2]
        x, y = round(point[0]*w), round(point[1]*h)
        r = max(2, round(radius*w))
        if min(x-r,y-r)<0 or x+r>=w or y+r>=h:
            return None
        return image[y-r:y+r+1,x-r:x+r+1]

    def learn(self, view, jpeg):
        bowls = self._bowls(view)
        if len(bowls)!=2:
            return
        self.reference_bowls = tuple(b.center for b in bowls)
        frame = decode_image(jpeg)
        for color,point in view.centres:
            if color not in ("red","blue","green","orange") or any(
                    math.dist(point,b.center)<1.6*b.radius for b in bowls):
                continue
            patch = self._patch(frame,point,.038)
            if patch is None:
                continue
            hsv = cv2.cvtColor(patch,cv2.COLOR_BGR2HSV)
            neutral = patch[(hsv[:,:,1]<48) & (hsv[:,:,2]>36)]
            if len(neutral) >= patch.shape[0]*patch.shape[1]*.48:
                self.sites.append((point,np.median(neutral,axis=0)))

    def observe(self, view, jpeg, grasps, plan):
        bowls = self._bowls(view)
        if len(bowls)!=2 or len(self.reference_bowls)!=2 or any(
                math.dist(b.center,p)>.045 for b,p in zip(bowls,self.reference_bowls)):
            return (), False
        frame = decode_image(jpeg)
        empty = []
        for point, background in self.sites:
            if any(math.dist(point,b.center)<1.6*b.radius for b in bowls):
                continue
            patch = self._patch(frame,point,.022)
            if patch is None or any(math.dist(point,p)<.035 for _,p in view.centres):
                continue
            similar = np.max(np.abs(patch-background),axis=2)<27
            if similar.mean()>=.94:
                empty.append(point)
        released = bool(plan and plan["destination"]=="table"
                        and all(grasps.get(h)=="empty" for h in ("left","right"))
                        and any(c==plan["color"] and math.dist(p,site)<.030
                                for c,p in view.centres for site in self.reserved))
        return tuple(empty),released
