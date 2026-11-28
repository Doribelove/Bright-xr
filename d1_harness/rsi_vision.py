"""Conservative, image-plane inventory evidence for the D1 tabletop."""

import base64
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class Bowl:
    center: tuple
    radius: float
    coverage: float
    cubes: tuple
    edge_conflict: bool

    @property
    def readable(self):
        return self.coverage >= 0.68 and not self.edge_conflict


@dataclass(frozen=True)
class Inventory:
    yellow: Bowl | None
    mint: Bowl | None
    loose_red: int
    centres: tuple = ()


def decode_image(image):
    if isinstance(image, str):
        image = base64.b64decode(image.split(",", 1)[-1], validate=True)
    if not isinstance(image, bytes):
        raise ValueError("Expected a JPEG image")
    decoded = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
    if decoded is None:
        raise ValueError("Cannot decode observation image")
    return decoded


def paint(hue, saturation, value):
    vivid = (saturation >= 95) & (value >= 45)
    return {
        "yellow_bowl": (hue >= 19) & (hue <= 40) & (saturation >= 62) & (value >= 98),
        "mint_bowl": (hue >= 53) & (hue <= 98) & (saturation >= 16) & (saturation <= 100) & (value >= 105),
        "red": vivid & ((hue <= 8) | (hue >= 172)),
        "orange": vivid & (hue >= 9) & (hue <= 18),
        "green": vivid & (hue >= 43) & (hue <= 88),
        "blue": vivid & (hue >= 94) & (hue <= 126),
        "purple": vivid & (hue >= 127) & (hue <= 162),
    }


def cube_centers(masks):
    area = masks["red"].size
    groups = {"warm": masks["red"] | masks["orange"],
              **{color: masks[color] for color in ("green", "blue", "purple")}}
    for color, pixels_mask in groups.items():
        mask = cv2.morphologyEx(pixels_mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        count, labels, stats, centers = cv2.connectedComponentsWithStats(mask)
        for component in range(1, count):
            _, _, width, height, pixels = stats[component]
            if not area * 0.00030 <= pixels <= area * 0.004 or not 0.45 <= width / height <= 2.3:
                continue
            label = color
            if pixels > area * 0.0023:
                label = "cluster"
            elif color == "warm":
                red_fraction = masks["red"][labels == component].mean()
                label = "red" if red_fraction >= 0.55 else "orange" if red_fraction <= 0.25 else "uncertain"
            yield label, tuple(centers[component])


def locate_bowl(source, cubes, min_coverage=0.48):
    height, width = source.shape
    side = max(3, round(width * 0.006) | 1)
    closed = cv2.morphologyEx(source.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((side, side), np.uint8))
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        if len(contour) < 5 or not 0.0045 <= cv2.contourArea(contour) / source.size <= 0.14:
            continue
        ellipse = cv2.fitEllipse(contour)
        (x, y), (a, b), degrees = ellipse
        if not (0.09 * height < y < 0.93 * height and 0.06 * width < x < 0.94 * width):
            continue
        if min(a, b) < width * 0.048 or max(a, b) / min(a, b) > 2.0:
            continue
        mask = np.zeros(source.shape, np.uint8)
        cv2.ellipse(mask, ellipse, 1, -1)
        coverage = float(np.count_nonzero(mask & source) / np.count_nonzero(mask))
        if coverage >= min_coverage:
            candidates.append((ellipse, coverage))
    if len(candidates) != 1:
        return None
    ((x, y), (a, b), degrees), coverage = candidates[0]
    angle = np.deg2rad(degrees)
    cosine, sine = np.cos(angle), np.sin(angle)
    inside, edge = [], False
    for color, (px, py) in cubes:
        dx, dy = px - x, py - y
        normalized_radius = ((dx * cosine + dy * sine) / (a / 2)) ** 2 + ((-dx * sine + dy * cosine) / (b / 2)) ** 2
        if normalized_radius <= 0.77:
            inside.append(color)
        elif normalized_radius < 1.13:
            edge = True
    return Bowl((x / width, y / height), max(a, b) / (2 * width), coverage, tuple(sorted(inside)), edge)


def tabletop_centers(frame, bowl, cubes):
    """Compare each object's surrounding surface with the tabletop around the bowl."""
    if bowl is None:
        return ()
    height, width = frame.shape[:2]
    lab = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB).astype(np.int16)
    ygrid, xgrid = np.ogrid[:height, :width]
    x, y = bowl.center
    radius = bowl.radius * width
    distance = (xgrid - x*width)**2 + (ygrid - y*height)**2
    ring = (distance > (radius*1.25)**2) & (distance < (radius*1.7)**2)
    if not ring.any():
        return ()
    surface = np.median(lab[ring], axis=0)
    delta = np.abs(lab - surface)
    on_surface = (delta[:,:,0] < 55) & (np.hypot(delta[:,:,1],delta[:,:,2]) < 22)
    outer = max(6, round(radius*.55))
    inner = max(3, round(outer*.73))
    table = []
    for color, (px, py) in cubes:
        x, y = round(px), round(py)
        if x < outer or y < outer or x+outer >= width or y+outer >= height:
            continue
        patch = on_surface[y-outer:y+outer+1, x-outer:x+outer+1]
        border_hits = patch.sum() - patch[outer-inner:outer+inner+1, outer-inner:outer+inner+1].sum()
        if border_hits / (patch.size-(2*inner+1)**2) >= .58:
            table.append((color,(px,py)))
    return table


def inspect_front(image, include_mint=True, case2=False):
    frame = image if isinstance(image, np.ndarray) else decode_image(image)
    if frame.shape[1] > 640:
        scale = 640 / frame.shape[1]
        frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h, s, v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    highlight = float(np.percentile(v, 98))
    if 85 <= highlight < 180:
        # Compensate for dim exposure without moving the red/orange hue boundary.
        gain = min(1.6, 190 / highlight)
        v = np.minimum(v * gain, 255).astype(np.uint8)
    masks = paint(h, s, v)
    cubes = tuple(cube_centers(masks))
    yellow = locate_bowl(masks["yellow_bowl"], cubes)
    mint = locate_bowl(masks["mint_bowl"], cubes) if include_mint else None
    if include_mint and (mint is None or mint.coverage < .82):
        # All two-bowl orders use the same pale mint prop. Retain the rim/cube checks.
        pale = (h >= 53) & (h <= 98) & (s >= 9) & (s <= 100) & (v >= 105)
        mint = locate_bowl(pale, cubes, min_coverage=.82) or mint
    if case2:
        cubes = tabletop_centers(frame, yellow, cubes)
    loose_red = sum(color == "red" for color, _ in cubes) - (yellow.cubes.count("red") if yellow else 0)
    height, width = frame.shape[:2]
    centres = tuple((color, (float(x/width),float(y/height))) for color,(x,y) in cubes)
    return Inventory(yellow, mint, loose_red, centres)
