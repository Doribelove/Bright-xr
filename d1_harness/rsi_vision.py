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


def separated_pieces(blob, image_area):
    """Resolve a narrow contact only when erosion reveals two cube-sized cores."""
    radius = max(1, round(min(blob.shape)*.075))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*radius+1,2*radius+1))
    core = cv2.erode(blob.astype(np.uint8),kernel,borderType=cv2.BORDER_CONSTANT,borderValue=0)
    n, _, stats, centers = cv2.connectedComponentsWithStats(core)
    if n != 3 or min(stats[1:,4]) < .15 * blob.sum():
        return ()
    yy,xx = np.indices(blob.shape)
    distances = [(xx-px)**2+(yy-py)**2 for px,py in centers[1:]]
    side = distances[0] < distances[1]
    parts = (blob & side,blob & ~side)
    for part in parts:
        y,x = np.nonzero(part)
        size = len(x)
        if not image_area*.00030 <= size <= image_area*.0023:
            return ()
        width,height = np.ptp(x)+1,np.ptp(y)+1
        if not .45 <= width/height <= 2.3 or size < .55*width*height:
            return ()
    return parts


def cube_centers(masks, footprints=None):
    area = masks["red"].size
    groups = {"warm": masks["red"] | masks["orange"],
              **{color: masks[color] for color in ("green", "blue", "purple")}}
    for color, pixels_mask in groups.items():
        mask = cv2.morphologyEx(pixels_mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        count, labels, stats, centers = cv2.connectedComponentsWithStats(mask)
        for component in range(1, count):
            x,y,width,height,pixels = stats[component]
            oversized = pixels > area*.0023
            if footprints is not None and oversized:
                if pixels > area*.025:
                    continue
            elif not area * 0.00030 <= pixels <= area * 0.004 or not 0.45 <= width / height <= 2.3:
                continue
            roi = np.s_[y:y+height,x:x+width]
            blob = labels[roi] == component
            parts = (blob,)
            if oversized:
                parts = separated_pieces(blob,area) if footprints is not None and pixels<=area*.0046 else ()
                if not parts:
                    center = tuple(centers[component])
                    if footprints is not None and pixels <= area * .0046:
                        # This is occupied space, even when individual blocks overlap.
                        # Retain "cluster" so an unknown count cannot satisfy a quota.
                        footprints[center] = (roi, blob)
                    yield "cluster", center
                    continue
            for part in parts:
                label = color
                if color == "warm":
                    red_fraction = masks["red"][roi][part].mean()
                    label = "red" if red_fraction >= 0.55 else "orange" if red_fraction <= 0.25 else "uncertain"
                if oversized:
                    ys,xs = np.nonzero(part)
                    center = (x+xs.mean(),y+ys.mean())
                else:
                    center = tuple(centers[component])
                if footprints is not None and label!="uncertain":
                    footprints[center] = (roi,part)
                yield label,center


def rim_intrusion(obstruction, ellipse):
    """Flag a dark gripper segment reaching from the bowl rim into its interior."""
    (cx, cy), axes, angle = ellipse
    x, y, width, height = cv2.boundingRect(cv2.boxPoints(ellipse))
    x, y = max(0, x), max(0, y)
    region = obstruction[y:y+height, x:x+width]
    outer = np.zeros(region.shape, np.uint8)
    inner = np.zeros_like(outer)
    core = np.zeros_like(outer)
    for mask, scale in ((outer, 1), (inner, .88), (core, .62)):
        cv2.ellipse(mask, ((cx-x, cy-y), tuple(axis*scale for axis in axes), angle), 1, -1)
    occupied = cv2.morphologyEx(outer & region, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    _, labels = cv2.connectedComponents(occupied)
    crossing = np.intersect1d(labels[(outer != 0) & (inner == 0)], labels[core != 0])
    return bool(np.any(crossing > 0))


def warm_mint_surface(contour, ellipse, mask, source, hsv):
    """Require a fitted rim and separately visible mint wall and brighter, warmer floor."""
    hue, saturation, value = hsv
    center, axes, angle = ellipse
    ring = np.zeros_like(mask)
    cv2.ellipse(ring, (center, tuple(axis*1.33 for axis in axes), angle), 1, -1)
    annulus = (ring != 0) & (mask == 0)
    if not annulus.any() or source[annulus].mean() > .32:
        return False
    silhouette = np.zeros_like(mask)
    cv2.drawContours(silhouette, [contour], -1, 1, cv2.FILLED)
    if np.count_nonzero(silhouette & mask) < .90*np.count_nonzero(silhouette | mask):
        return False
    interior = (mask != 0) & source
    wall = interior & (hue >= 49) & (saturation >= 14)
    floor = interior & (hue <= 46)
    area = np.count_nonzero(mask)
    return (wall.sum() >= .14*area and floor.sum() >= .12*area
            and np.median(value[floor]) >= np.median(value[wall]) + 12)


def locate_bowl(source, cubes, min_coverage=0.48, footprints=None, obstruction=None, warm_mint_hsv=None):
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
        bowl_area = np.count_nonzero(mask)
        bowl_pixels = np.count_nonzero(mask & source)
        coverage = float(bowl_pixels / bowl_area)
        if footprints and .48 <= coverage < .82:
            # Only remove the actual visible pixels of identified, fully enclosed
            # blocks from the denominator. Grippers and unknown patches stay in it.
            inner = np.zeros_like(mask)
            cv2.ellipse(inner,((x,y),(a*.90,b*.90),degrees),1,-1)
            explained = sum(np.count_nonzero(part & ~source[roi])
                            for roi,part in footprints.values() if np.all(inner[roi][part]))
            if bowl_area > explained:
                coverage = bowl_pixels / (bowl_area-explained)
        if coverage >= min_coverage and (warm_mint_hsv is None or
                warm_mint_surface(contour, ellipse, mask, source, warm_mint_hsv)):
            candidates.append((ellipse, coverage))
    if len(candidates) != 1:
        return None
    ((x, y), (a, b), degrees), coverage = candidates[0]
    angle = np.deg2rad(degrees)
    cosine, sine = np.cos(angle), np.sin(angle)
    inside, edge = [], False
    inner = None
    if footprints:
        inner = np.zeros(source.shape, np.uint8)
        cv2.ellipse(inner, ((x, y), (a * .96, b * .96), degrees), 1, -1)
    for color, (px, py) in cubes:
        dx, dy = px - x, py - y
        normalized_radius = ((dx * cosine + dy * sine) / (a / 2)) ** 2 + ((-dx * sine + dy * cosine) / (b / 2)) ** 2
        if normalized_radius <= 0.77:
            if inner is not None and (px, py) in footprints:
                roi, part = footprints[(px, py)]
                if not np.all(inner[roi][part]):
                    edge = True
            inside.append(color)
        elif normalized_radius < 1.13:
            edge = True
    if (inside or warm_mint_hsv is not None) and obstruction is not None and not edge:
        edge = rim_intrusion(obstruction, ((x, y), (a, b), degrees))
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


def inspect_front(image, include_mint=True, case2=False, occupied_bowls=False):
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
    footprints = {} if occupied_bowls else None
    obstruction = ((v < 45) | ((v < 80) & (s < 65))).astype(np.uint8) if occupied_bowls else None
    cubes = tuple(cube_centers(masks,footprints))
    yellow = locate_bowl(masks["yellow_bowl"], cubes, footprints=footprints, obstruction=obstruction)
    mint = locate_bowl(masks["mint_bowl"], cubes, footprints=footprints, obstruction=obstruction) if include_mint else None
    if include_mint and (mint is None or mint.coverage < .82):
        # All two-bowl orders use the same pale mint prop. Retain the rim/cube checks.
        pale = (h >= 53) & (h <= 98) & (s >= 9) & (s <= 100) & (v >= 105)
        mint = locate_bowl(pale, cubes, min_coverage=.82, footprints=footprints, obstruction=obstruction) or mint
        if occupied_bowls and (mint is None or mint.coverage < .82):
            # The shadowed far side of the pale mint bowl remains mint, while
            # the bright tabletop and neutral gripper stay outside this mask.
            shadowed_mint = (h >= 53) & (h <= 98) & (s >= 7) & (s <= 100) & (v >= 75)
            mint = locate_bowl(shadowed_mint, cubes, min_coverage=.82, footprints=footprints, obstruction=obstruction) or mint
            if mint is None or mint.coverage < .82:
                warm_mint = (h >= 32) & (h <= 98) & (s >= 9) & (s <= 86) & (v >= 75)
                # A hand or gripper can cross a mostly visible empty bowl.
                covering = obstruction | ((h < 25) & (s > 35) & (v >= 60))
                mint = locate_bowl(warm_mint, cubes, min_coverage=.82, footprints=footprints,
                                   obstruction=covering, warm_mint_hsv=(h,s,v)) or mint
    if case2:
        cubes = tabletop_centers(frame, yellow, cubes)
    loose_red = sum(color == "red" for color, _ in cubes) - (yellow.cubes.count("red") if yellow else 0)
    height, width = frame.shape[:2]
    centres = tuple((color, (float(x/width),float(y/height))) for color,(x,y) in cubes)
    return Inventory(yellow, mint, loose_red, centres)
