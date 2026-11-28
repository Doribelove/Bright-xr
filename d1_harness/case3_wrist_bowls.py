"""Per-bowl inventory evidence from a single wrist image, in bowl-relative units."""

from dataclasses import dataclass

import cv2
import numpy as np

from rsi_vision import decode_image, paint, rim_intrusion


@dataclass(frozen=True)
class WristBowl:
    lower: dict
    exact: bool


def _two_lobes(blob, reference_area):
    """Prove two projected blocks by cores and opposing indentations at their contact."""
    ys, xs = np.nonzero(blob)
    mask = np.pad(blob[ys.min():ys.max()+1, xs.min():xs.max()+1].astype(np.uint8), 1)
    if not 1.65*reference_area <= mask.sum() <= 2.65*reference_area:
        return False
    distance = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
    radius = np.sqrt(reference_area)/2
    width = max(3, int(radius*.75) | 1)
    peaks = ((distance == cv2.dilate(distance, np.ones((width,width),np.uint8)))
             & (distance >= .70*radius))
    n, _, _, locations = cv2.connectedComponentsWithStats(peaks.astype(np.uint8))
    if n != 3:
        return False
    first, second = locations[1:]
    axes = second-first
    length = np.linalg.norm(axes)
    if not 1.35*radius < length < 3.1*radius:
        return False
    contour = max(cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0], key=cv2.contourArea)
    try:
        defects = cv2.convexityDefects(contour, cv2.convexHull(contour, returnPoints=False))
    except cv2.error:
        # Self-touching contours do not have a unique ordered convex hull.
        return False
    if defects is None:
        return False
    notches = [0., 0.]
    for _, _, tip, depth in defects.reshape(-1,4):
        delta = contour[tip,0]-first
        pos = float(delta@axes)/(length*length)
        if .03 < pos < .97:
            side = int(axes[0]*delta[1] > axes[1]*delta[0])
            notches[side] = max(notches[side], depth/256.)
    return min(notches) > .10*radius and max(notches) > .27*radius


def _read_bowl(rim, colors, dark, contour):
    x, y, width, height = cv2.boundingRect(contour)
    if x < 2 or y < 2 or x+width+2 >= rim.shape[1] or y+height+2 >= rim.shape[0]:
        return None
    local = contour - np.array([[[x, y]]], dtype=contour.dtype)
    ellipse = cv2.fitEllipse(local)
    center, axes, angle = ellipse
    if min(axes) < 24 or max(axes) > 1.85*min(axes):
        return None
    # Require a closed, near-elliptical silhouette. A partial rim seen behind
    # a gripper cannot define a reliable interior on a moving wrist camera.
    filled = np.zeros((height, width), np.uint8)
    cv2.drawContours(filled, [local], -1, 1, cv2.FILLED)
    outer = np.zeros_like(filled)
    cv2.ellipse(outer, ellipse, 1, -1)
    area = np.count_nonzero(outer)
    fit = np.count_nonzero(filled & outer) / np.count_nonzero(filled | outer)
    roi = np.s_[y:y+height, x:x+width]
    surface = rim[roi]
    obstruction = dark[roi]
    if (fit < .81 or np.count_nonzero(surface & outer) < .46*area
            or np.count_nonzero(obstruction & outer) > .08*area or rim_intrusion(obstruction, ellipse)):
        return None
    inner = np.zeros_like(outer)
    cv2.ellipse(inner, (center, tuple(a*.96 for a in axes), angle), 1, -1)
    core = np.zeros_like(outer)
    cv2.ellipse(core, (center, tuple(a*.82 for a in axes), angle), 1, -1)
    explained = surface.copy()
    exact = fit >= .92
    lower = {}
    # Wrist views often show red top faces and orange-shifted side faces.
    # Count the red cores separately; the attached warm sides only explain pixels.
    red = colors["red"][roi].astype(np.uint8)
    warm = red | colors["orange"][roi].astype(np.uint8)
    _, warm_labels = cv2.connectedComponents(warm)
    red_labels = np.unique(warm_labels[red > 0])
    red_sides = np.isin(warm_labels, red_labels[red_labels != 0])
    for color, mask in colors.items():
        if color == "orange":
            mask = mask[roi] & ~red_sides
        else:
            mask = mask[roi]
        mask = mask & (surface == 0)
        labels_count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
        centers = []
        clear_sizes = []
        large = []
        for index in range(1, labels_count):
            bx, by, w, h, size = stats[index]
            if size < .009*area:
                continue
            blob = labels == index
            if not np.any(core[blob]):
                continue
            if (size < .025*area or size > .38*area or not np.all(inner[blob])
                    or bx == 0 or by == 0 or bx+w == width or by+h == height):
                exact = False
                continue
            # Local visual separation from jaw pads, with only a narrow footprint
            # around the colour core (which may include other faces of a red cube).
            margin = max(2, round(min(w,h)*.16))
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*margin+1, 2*margin+1))
            ring = (cv2.dilate(blob.astype(np.uint8), kernel) != 0) & ~blob
            surround = (surface != 0) | (red_sides if color == "red" else False)
            if np.mean(surround[ring]) < .52 or np.mean(obstruction[ring]) > .08:
                exact = False
                continue
            point = ((bx+w/2), (by+h/2))
            # Broken facets close enough to belong to the same block are one lower bound.
            if any(np.hypot(point[0]-cx,point[1]-cy) < min(axes)*.17 for cx,cy in centers):
                exact = False
                continue
            if size < .027*area or size < .5*w*h or not .44 <= w/h <= 2.15:
                exact = False
                continue
            centers.append(point)
            lower[color] = lower.get(color,0) + 1
            explained |= blob.astype(np.uint8)
            if color == "red":
                explained |= np.isin(warm_labels, np.unique(warm_labels[blob])).astype(np.uint8)
            if size > .126*area:
                # A large joined component could hide another cube. It establishes
                # at least one, without turning its pixel area into a count.
                large.append(blob)
            else:
                clear_sizes.append(size)
        for blob in large:
            if clear_sizes and _two_lobes(blob, float(np.median(clear_sizes))):
                lower[color] += 1
            else:
                exact = False
    exact = bool(exact and np.mean(explained[core != 0]) >= .92)
    return WristBowl(lower, exact)


def wrist_counts(image):
    """Return each visible bowl's per-colour lower bounds and full-view certainty."""
    frame = image if isinstance(image, np.ndarray) else decode_image(image)
    if frame.shape[1] > 448:
        scale = 448 / frame.shape[1]
        frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h, s, v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    masks = paint(h, s, v)
    dark = ((v < 45) | ((v < 80) & (s < 65))).astype(np.uint8)
    mint = (h >= 53) & (h <= 98) & (s >= 9) & (s <= 100) & (v >= 80)
    colors = {name: masks[name] for name in ("red", "blue", "green", "orange", "purple")}
    readings = {}
    for name, rim in (("yellow", masks["yellow_bowl"]), ("mint", mint)):
        rim = rim.astype(np.uint8)
        closed = cv2.morphologyEx(rim, cv2.MORPH_CLOSE, np.ones((3,3), np.uint8))
        contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        matches = []
        for contour in contours:
            if len(contour) >= 5 and .007*rim.size <= cv2.contourArea(contour) <= .45*rim.size:
                reading = _read_bowl(rim, colors, dark, contour)
                if reading is not None:
                    matches.append(reading)
        if len(matches) == 1:
            readings[name] = matches[0]
    return readings


def wrist_excess(image):
    """Report a proven overcount in this individual wrist view."""
    readings = wrist_counts(image)
    limits = (("yellow", "red", 2), ("mint", "blue", 1))
    return frozenset(bowl for bowl, color, limit in limits
                     if bowl in readings and readings[bowl].lower.get(color, 0) > limit)
