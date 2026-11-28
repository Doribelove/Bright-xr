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


def case4_mint_red_visible(image):
    """Head-camera lower-bound evidence for a red block in a pale mint bowl."""
    try:
        frame = image if isinstance(image, np.ndarray) else decode_image(image)
    except (ValueError, cv2.error):
        return False
    if frame.ndim != 3 or frame.shape[2] != 3 or not frame.size:
        return False
    if frame.shape[1] > 640:
        scale = 640 / frame.shape[1]
        frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h, s, v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    colors = paint(h,s,v)
    del colors["yellow_bowl"]
    del colors["mint_bowl"]
    if not colors["red"].any():
        return False
    # Near-neutral highlights change hue on the moving bowl. Extend the surface
    # through the green side of Lab, then require mint-coloured wall in the rim.
    a = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)[:,:,1]
    surface = ((a < 128) & (s < 115) & (v >= 65)).astype(np.uint8)
    mint = (h >= 49) & (h <= 98) & (s >= 9) & (s <= 100) & (v >= 75)
    dark = ((v < 45) | ((v < 80) & (s < 65))).astype(np.uint8)
    closed = cv2.morphologyEx(surface, cv2.MORPH_CLOSE, np.ones((3,3),np.uint8))
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for contour in contours:
        if len(contour) < 5 or not .0045*surface.size <= cv2.contourArea(contour) <= .14*surface.size:
            continue
        x,y,w,hgt = cv2.boundingRect(contour)
        region = np.s_[y:y+hgt, x:x+w]
        filled = np.zeros((hgt,w), np.uint8)
        local = contour - np.array([[[x,y]]], dtype=contour.dtype)
        cv2.drawContours(filled,[local],-1,1,-1)
        if np.count_nonzero(mint[region] & filled) < .35*filled.sum():
            continue
        reading = _read_bowl(surface,colors,dark,contour)
        if reading is not None:
            found.append(reading)
    return len(found) == 1 and found[0].lower.get("red",0) > 0


def _overlapping_blue(blob, diameter):
    """Two supported interiors with a deep inward notch on each side of their neck."""
    y,x = np.nonzero(blob)
    local = np.pad(blob[y.min():y.max()+1,x.min():x.max()+1].astype(np.uint8),1)
    contour = max(cv2.findContours(local,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0],key=cv2.contourArea)
    hull = cv2.convexHull(contour)
    if cv2.contourArea(contour) > .84*cv2.contourArea(hull):
        return False
    try:
        dents = cv2.convexityDefects(contour,cv2.convexHull(contour,returnPoints=False))
    except cv2.error:
        return False
    if dents is None:
        return False
    notches = [(contour[end,0],depth/256.) for _,_,end,depth in dents.reshape(-1,4)
               if depth/256. > .045*diameter]
    distance = cv2.distanceTransform(local,cv2.DIST_L2,5)
    span = max(3,round(.11*diameter)|1)
    peaks = ((distance==cv2.dilate(distance,np.ones((span,span),np.uint8))) &
             (distance>=.08*diameter))
    _,_,_,points = cv2.connectedComponentsWithStats(peaks.astype(np.uint8))
    for i,left in enumerate(points[1:]):
        for right in points[i+2:]:
            axis = right-left
            length = np.linalg.norm(axis)
            if not .215*diameter < length < .58*diameter:
                continue
            sides = [0.,0.]
            for tip,depth in notches:
                delta = tip-left
                if .08 < delta@axis/(length*length) < .92:
                    side = int(axis[0]*delta[1] > axis[1]*delta[0])
                    sides[side] = max(sides[side],depth)
            if min(sides) > .045*diameter and max(sides) > .07*diameter:
                return True
    return False


def mint_interior_minimum(image):
    """Visible, detached colour cores inside a complete mint rim in the head view."""
    frame = image if isinstance(image, np.ndarray) else decode_image(image)
    if frame.shape[1] > 640:
        scale = 640 / frame.shape[1]
        frame = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h,s,v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    a = cv2.cvtColor(frame,cv2.COLOR_BGR2LAB)[:,:,1]
    # Gray shadows share the bowl hue. Its pigmented wall also has negative
    # green/red chroma; requiring both keeps the table shadow outside the rim.
    wall = ((a < 123) & (h > 37) & (h < 98) & (s <= 125) & (v >= 43)).astype(np.uint8)
    closed = cv2.morphologyEx(wall,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    contours = cv2.findContours(closed,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]
    rims = []
    for contour in contours:
        if len(contour)<5 or not .0045*wall.size <= cv2.contourArea(contour) <= .13*wall.size:
            continue
        x,y,w,height = cv2.boundingRect(contour)
        if x<2 or y<2 or x+w+2>=wall.shape[1] or y+height+2>=wall.shape[0]:
            continue
        local = contour - np.array([[[x,y]]],np.int32)
        hull = cv2.convexHull(local)
        if len(hull)<5:
            continue
        ellipse = cv2.fitEllipse(hull)
        center,axes,angle = ellipse
        if min(axes) < .048*wall.shape[1] or max(axes) > 1.75*min(axes):
            continue
        outer = np.zeros((height,w),np.uint8)
        filled = np.zeros_like(outer)
        cv2.ellipse(outer,ellipse,1,-1)
        cv2.fillConvexPoly(filled,hull,1)
        if (filled & outer).sum() < .91*(filled | outer).sum():
            continue
        inner = np.zeros_like(outer)
        cv2.ellipse(inner,(center,tuple(d*.83 for d in axes),angle),1,-1)
        rim = outer.astype(bool) & ~inner.astype(bool)
        wall_roi = wall[y:y+height,x:x+w]
        yy,xx = np.indices(rim.shape)
        # Reject a clipped arc or a gripper replacing a large slice of the wall.
        sectors = np.arctan2(yy-center[1],xx-center[0])
        coverage = [wall_roi[rim & (sectors>=start) & (sectors<start+np.pi/4)].mean()
                    for start in np.linspace(-np.pi,np.pi,8,endpoint=False)]
        if min(coverage) < .16 or np.mean(coverage)<.47:
            continue
        roi = np.s_[y:y+height,x:x+w]
        neutral = ((v[roi]<67)&(s[roi]<75)).astype(np.uint8)
        if rim_intrusion(neutral,ellipse):
            continue
        rims.append((roi,outer,ellipse))
    if len(rims)!=1:
        return {}
    roi,outer,(center,axes,angle) = rims[0]
    h,s,v = h[roi],s[roi],v[roi]
    area = int(outer.sum())
    inner = np.zeros_like(outer)
    cv2.ellipse(inner,(center,tuple(d*.94 for d in axes),angle),1,-1)
    masks = {"blue":(h>=96)&(h<=125)&(s>=130)&(v>=38),
             "green":(h>=46)&(h<=78)&(s>=128)&(v>=24),
             "red":((h<=7)|(h>=173))&(s>=125)&(v>=43)}
    lower = {}
    for color,mask in masks.items():
        mask = cv2.morphologyEx(mask.astype(np.uint8),cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
        n,labels,stats,centers = cv2.connectedComponentsWithStats(mask)
        accepted = []
        for i in range(1,n):
            x,y,w,height,size = stats[i]
            if not .023*area<=size<=.40*area or not .40<w/height<2.6 or size<.45*w*height:
                continue
            blob = labels==i
            if np.mean(inner[blob])<.98:
                continue
            # Close facets can be faces of the same block. A joined silhouette
            # requires additional evidence of two interiors before counting two.
            if any(np.linalg.norm(centers[i]-previous)<.27*min(axes) for previous in accepted):
                continue
            if color == "red":
                # An orange prop can show a small reddish face; require a
                # predominantly red warm component before giving it a name.
                warm = (((h<=18)|(h>=173))&(s>=125)&(v>=43)).astype(np.uint8)
                _,warm_labels = cv2.connectedComponents(warm)
                linked = np.unique(warm_labels[blob])
                joined = np.isin(warm_labels,linked[linked>0])
                if np.count_nonzero(blob & joined)<.60*joined.sum():
                    continue
            accepted.append(centers[i])
            if color=="blue" and size>.12*area and _overlapping_blue(blob,min(axes)):
                lower[color] = 2
        if accepted:
            lower[color] = max(lower.get(color,0),len(accepted))
    return lower


def wrist_excess(image):
    """Report a proven overcount in this individual wrist view."""
    readings = wrist_counts(image)
    limits = (("yellow", "red", 2), ("mint", "blue", 1))
    return frozenset(bowl for bowl, color, limit in limits
                     if bowl in readings and readings[bowl].lower.get(color, 0) > limit)
