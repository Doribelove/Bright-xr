"""Measure the nearest projected bowl while a cube touches both wrist-camera jaws."""

from dataclasses import dataclass
from math import pi

import cv2
import numpy as np

from rsi_vision import decode_image, paint


@dataclass(frozen=True)
class Placement:
    cube: str
    bowl: str
    distance: float  # Ellipse-normalised distance: 1 at the projected rim.
    diameter: float  # Major apparent diameter as a fraction of image width.


def _held_cube(colors, dark):
    # Installed 425 wrist cameras: only the small region between their pads
    # can support a held-cube claim. A block below open jaws is also common.
    held = []
    for color in ("red", "blue"):
        crop = colors[color][84:181,103:218].astype(np.uint8)
        n, labels, stats, centers = cv2.connectedComponentsWithStats(crop)
        for i in range(1, n):
            x, y, w, h, area = stats[i]
            cx, cy = centers[i] + (103, 84)
            if not (148 <= cx <= 172 and 117 <= cy <= 155 and 24 <= w <= 49
                    and 23 <= h <= 50 and .63 <= w/h <= 1.65 and area >= max(490, .63*w*h)):
                continue
            x += 103
            left_pad = dark[156:177, x-16:x-5]
            right_pad = dark[156:177, x+w+5:x+w+16]
            if min(left_pad.mean(),right_pad.mean()) < .62:
                continue
            rows = np.arange(y+round(h*.24), y+round(h*.84))
            blob = labels[rows] == i
            used = blob.any(axis=1)
            if used.sum() < 7:
                continue
            blob, rows = blob[used], rows[used]+84
            left = 103 + blob.argmax(axis=1)
            right = 103 + blob.shape[1] - blob[:,::-1].argmax(axis=1)
            band = np.arange(5)
            l = dark[rows[:,None], left[:,None]-1-band].mean(axis=1)
            r = dark[rows[:,None], right[:,None]+band].mean(axis=1)
            if min(l.mean(),r.mean()) >= .50 and np.mean((l>.35) & (r>.35)) >= .55:
                held.append((color,np.array([cx,cy])))
    return held[0] if len(held) == 1 else None


def _rim_candidates(mask, point):
    height,width = mask.shape
    contours = cv2.findContours(mask.astype(np.uint8),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]
    for contour in contours:
        if not .006*mask.size <= cv2.contourArea(contour) <= .50*mask.size:
            continue
        hull = cv2.convexHull(contour)
        if len(hull) < 8:
            continue
        center, axes, angle = cv2.fitEllipse(hull)
        small,large = sorted(axes)
        if not 35 <= small <= large <= .67*width or large > 1.85*small:
            continue
        if not (0 < center[0] < width and 0 < center[1] < height):
            continue
        radii = np.array(axes)*.5
        if not .44 <= cv2.contourArea(contour)/(pi*radii.prod()) <= 1.08:
            continue
        radians = np.deg2rad(angle)
        c,s = np.cos(radians),np.sin(radians)
        basis = np.array([[c,s],[-s,c]]) / radii[:,None]
        outline = (hull[:,0]-center) @ basis.T
        # A short arc behind the other bowl/arm gives an unstable ellipse.
        outline = outline[np.abs(np.linalg.norm(outline,axis=1)-1) <= .09]
        sectors = np.floor((np.arctan2(outline[:,1],outline[:,0])+pi)/(pi/8)).clip(0,15)
        if np.unique(sectors).size >= 9:
            yield float(np.linalg.norm(basis @ (point-center))), float(large/width)


def placement_reading(image):
    """Single-frame evidence only. Relative approach and persistence need a time series."""
    frame = decode_image(image) if isinstance(image, bytes) else image
    height,width = frame.shape[:2]
    if not 1.30 <= width/height <= 1.37:
        return None
    frame = cv2.resize(frame,(320,240),interpolation=cv2.INTER_AREA)
    h,s,v = cv2.split(cv2.cvtColor(frame,cv2.COLOR_BGR2HSV))
    colors = paint(h,s,v)
    held = _held_cube(colors, (v < 88) & ((s < 80) | (v < 50)))
    if held is None:
        return None
    cube, point = held
    mint = (h >= 53) & (h <= 98) & (s >= 9) & (s <= 100) & (v >= 80)
    estimates = []
    for bowl,mask in (("yellow",colors["yellow_bowl"]),("mint",mint)):
        for distance,diameter in _rim_candidates(mask, point):
            if distance <= 3.2:
                estimates.append(Placement(cube,bowl,distance,diameter))
    estimates.sort(key=lambda candidate: candidate.distance)
    if not estimates or (len(estimates)>1 and estimates[1].distance-estimates[0].distance < .24):
        return None
    return estimates[0]
