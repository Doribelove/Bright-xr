"""Visual evidence of grasp or release at the tips of the two 425 wrist cameras."""

import cv2
import numpy as np

from rsi_vision import decode_image, paint


def read_grasp(image):
    """Return red/blue for a cube touching both pads, empty for visibly open pads, else None.

    The normalized tip location is specific to the installed 4:3 wrist cameras.
    A single positive image measures bilateral contact. The caller must corroborate
    a new grasp across time and with the independent bowl inventory.
    """
    frame = decode_image(image) if isinstance(image, bytes) else image
    height, width = frame.shape[:2]
    if not 1.30 <= width / height <= 1.37:
        return None
    frame = cv2.resize(frame, (320, 240), interpolation=cv2.INTER_AREA)
    h, s, v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    dark = (v < 88) & ((s < 80) | (v < 50))

    # Inner edges of the black jaw pads. Both must extend towards the camera
    # from the tip; a red/blue patch centred in an open gripper is a common sight.
    pad = dark[149:160].mean(axis=0) >= .76
    runs = np.flatnonzero(np.diff(np.r_[False, pad, False])).reshape(-1, 2)
    left = [end for start,end in runs if 61 < end < 163 and end-start >= 8]
    right = [start for start,end in runs if 157 < start < 259 and end-start >= 8]
    if not left or not right:
        return None
    left_edge, right_edge = max(left), min(right)
    if abs((left_edge+right_edge)/2 - 160) > 12:
        return None

    colors = paint(h, s, v)
    gap = right_edge - left_edge
    if gap > 55:
        # A cube below the open jaws can project into the grasp window.
        # Such ambiguous views cannot establish that a previous grasp ended.
        vivid = (s[115:143,145:176] >= 95) & (v[115:143,145:176] >= 45)
        return "empty" if vivid.mean() < .09 else None
    if not 21 <= gap <= 52:
        return None

    found = []
    for color in ("red", "blue"):
        # Crop includes the tip window plus margin for the whole contour.
        crop = colors[color][84:177,102:219].astype(np.uint8)
        _, labels, stats, centers = cv2.connectedComponentsWithStats(crop)
        for k in range(1, len(stats)):
            x, y, w, ht, pixels = stats[k]
            cx, cy = centers[k] + (102,84)
            if not (150 <= cx <= 170 and 120 <= cy <= 142
                    and 24 <= w <= 48 and 23 <= ht <= 49
                    and .65 <= w/ht <= 1.6 and pixels >= max(490,.65*w*ht)):
                continue
            # Verify both side faces meet dark fingers through multiple image
            # rows. The leading half of a cube often projects above the fingers.
            middle = np.arange(y+round(.43*ht), y+round(.90*ht))
            blob = labels[middle] == k
            has_pixels = blob.any(axis=1)
            if np.count_nonzero(has_pixels) < 7:
                continue
            middle, blob = middle[has_pixels], blob[has_pixels]
            starts = 102 + blob.argmax(axis=1)
            ends = 102 + blob.shape[1] - blob[:,::-1].argmax(axis=1)
            band = np.arange(4)
            yl = (middle + 84)[:,None]
            if (dark[yl, starts[:,None]-1-band].mean() >= .50
                    and dark[yl, ends[:,None]+band].mean() >= .50):
                found.append(color)
    return found[0] if len(found) == 1 else None
