"""Visual observations from the two EX001 wrist cameras in the D4 towel setup."""

import cv2
import numpy as np


def _blank():
    return {
        "valid": False, "jaw_state": "unknown", "jaw_gap": None,
        "pinch_xy": None, "jaw_tips_xy": None,
        "cloth_near": None, "cloth_tracks_jaw": None, "cloth_lifted": None,
        "contact_geometry": "unknown", "corner_xy": None, "corner_distance": None,
        "boundary_xy": None, "evidence": {},
    }


def _jaw_tips(gray, center):
    """Locate each dark finger pad by its inner edge at its uppermost end."""
    h, w = gray.shape
    y0, y1 = round(.44*h), round(.83*h)
    mid = round(center*w)
    tips = []
    for index, (left, right) in enumerate([(round(.17*w), mid), (mid, round(.85*w))]):
        region = gray[y0:y1, left:right]
        mask = (region < 65).astype(np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        candidates = [i for i in range(1, count)
                      if stats[i, cv2.CC_STAT_AREA] > .004*w*h
                      and stats[i, cv2.CC_STAT_TOP] + stats[i, cv2.CC_STAT_HEIGHT] >= .94*(y1-y0)]
        if not candidates:
            return None
        component = max(candidates, key=lambda i: stats[i, cv2.CC_STAT_AREA])
        top = int(stats[component, cv2.CC_STAT_TOP])
        if not .475*h < y0 + top < .595*h:
            return None
        _, xs = np.where(labels[top:top+max(2, round(.017*h))] == component)
        if not len(xs):
            return None
        inner = np.max(xs) if index == 0 else np.min(xs)
        tips.append([int(left+inner), y0+top])
    if abs(tips[0][1]-tips[1][1]) > .055*h:
        return None
    return np.array(tips, dtype=np.float32)


def _material(gray, bgr):
    """Textured white fabric versus the smoother white work surface."""
    values = gray.astype(np.float32)
    highpass = np.abs(values - cv2.GaussianBlur(values, (0, 0), 1.4))
    texture = cv2.blur(np.minimum(highpass, 3.5), (7, 7))
    spread = bgr.max(axis=2) - bgr.min(axis=2)
    neutral = (gray > 115) & (spread < 32)
    return texture, neutral


def _boundary_segments(gray, texture, neutral, pinch, detector):
    """Require textile on one side and smooth, light table on the other."""
    h, w = gray.shape
    # Masking the fingers would manufacture strong boundaries. Detect on a
    # crop above their tips, then require supporting samples inside the crop.
    bottom = int(pinch[1]) + 1
    left, top, right = int(.10*w), int(.10*h), int(.90*w)
    roi = cv2.GaussianBlur(gray[top:bottom, left:right], (5, 5), 1.0)
    found = detector.detect(roi)[0]
    if found is None:
        return []
    accepted = []
    for entry in found.reshape(-1, 4):
        a, b = entry.reshape(2, 2) + [left, top]
        length = np.linalg.norm(b-a)
        if length < .053*w:
            continue
        tangent = (b-a)/length
        normal = np.array([-tangent[1], tangent[0]])
        points = a + np.linspace(.10, .90, 11)[:, None]*(b-a)
        inside = np.ones(len(points), dtype=bool)
        sides = []
        for sign in (-1, 1):
            sample = np.rint(points + sign*normal*.020*w).astype(int)
            x, y = sample[:, 0], sample[:, 1]
            inside &= (y >= top) & (y <= bottom-2)
            sides.append((texture[y, x], neutral[y, x]))
        if inside.sum() < 7:
            continue
        ta, na = sides[0]
        tb, nb = sides[1]
        support = inside & na & nb
        if support.sum() < 7:
            continue
        ma, mb = float(np.median(ta[support])), float(np.median(tb[support]))
        high, low = max(ma, mb), min(ma, mb)
        if high < .74 or low > .61 or high-low < .32:
            continue
        # Reject a line whose supported side swaps repeatedly along its length.
        if np.mean(((ta-tb)*np.sign(ma-mb))[support] > .13) < .72:
            continue
        fabric_normal = normal if mb > ma else -normal
        accepted.append((a, b, tangent, length, fabric_normal))
    accepted.sort(key=lambda line: line[3], reverse=True)
    return accepted[:18]


def _cross(a, b):
    return a[0]*b[1] - a[1]*b[0]


def _corner_candidates(lines, pinch, w):
    """Meet two actual seam segments at supported ends of a convex cloth tip."""
    candidates = []
    for i, (a, b, u, lu, nu) in enumerate(lines):
        for c, d, v, lv, nv in lines[i+1:]:
            det = _cross(u, v)
            if abs(det) < .59:
                continue
            corner = a + u*(_cross(c-a, v)/det)
            ends = []
            for p, q in [(a, b), (c, d)]:
                if np.linalg.norm(p-corner) > np.linalg.norm(q-corner):
                    p, q = q, p
                ends.append((p, q))
            if any(np.linalg.norm(p-corner) > .025*w for p, _ in ends):
                continue
            # For a convex fabric corner, each extending arm lies on the
            # fabric side of the other line. This excludes boundary crossings.
            if np.dot(ends[0][1]-corner, nv) < .028*w or np.dot(ends[1][1]-corner, nu) < .028*w:
                continue
            dist = np.linalg.norm(corner-pinch)
            if dist > .39*w:
                continue
            # To classify an edge, the grasp point must lie on the *observed*
            # segment issuing from this corner, away from the corner itself.
            near_edge = False
            for p, q in ends:
                direction = q-p
                t = np.dot(pinch-p, direction) / np.dot(direction, direction)
                foot = p + np.clip(t, 0, 1)*direction
                if np.linalg.norm(foot-pinch) <= .033*w and -.1 <= t <= 1.12:
                    near_edge = True
            candidates.append((dist, corner, near_edge))
    return sorted(candidates, key=lambda item: item[0])


def _exposed_tips(texture, neutral, pinch, bgr):
    """Follow a connected textile boundary from beside the pinch to a free tip.

    Curled hems can break an intensity line into several short segments. The
    outer texture contour can still be traced if the material/table contrast
    on *both* sides of the candidate corner confirms which boundary it is.
    """
    h, w = texture.shape
    bottom = int(pinch[1])-3
    binary = (neutral[:bottom] & (texture[:bottom] > .72)).astype(np.uint8)
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    # The sewing loop has its own outline. Remove its coloured body and the
    # few pixels of texture-filter halo before identifying the towel contour.
    tag = cv2.inRange(cv2.cvtColor(bgr[:bottom], cv2.COLOR_BGR2HSV),
                      (6, 84, 90), (47, 255, 255))
    binary[cv2.dilate(tag, np.ones((7, 7), np.uint8)) != 0] = 0
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN,
                              cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for contour in contours:
        if cv2.contourArea(contour) < .018*w*h:
            continue
        polygon = cv2.approxPolyDP(contour, .012*w, True).reshape(-1, 2).astype(float)
        if len(polygon) < 3:
            continue
        for idx, corner in enumerate(polygon):
            distance = np.linalg.norm(pinch-corner)
            if not (.075*w <= distance <= .39*w and .04*w < corner[0] < .96*w
                    and .04*h < corner[1] < bottom-.035*w):
                continue
            before, after = polygon[idx-1], polygon[(idx+1) % len(polygon)]
            arms = np.stack([before-corner, after-corner])
            lengths = np.linalg.norm(arms, axis=1)
            if lengths.min() < .052*w:
                continue
            directions = arms/lengths[:, None]
            cos_angle = np.dot(*directions)
            if not -.70 < cos_angle < .70:
                continue
            reaches_pinch = False
            support = []
            for i, ray in enumerate(directions):
                # The corner-to-pinch segment must be visible right up to the
                # jaw or within the small unobserved band above its pads.
                direction = -1 if i == 0 else 1
                origin = corner
                for step in range(1, min(5, len(polygon))):
                    end = polygon[(idx+direction*step) % len(polygon)]
                    segment = end-origin
                    length = np.linalg.norm(segment)
                    if length < 1 or np.dot(segment/length, ray) < .83:
                        break
                    if min(origin[1], end[1]) >= bottom-2:
                        break
                    fraction = np.dot(pinch-origin, segment)/length**2
                    foot = origin + segment*np.clip(fraction, 0, 1)
                    reaches_pinch |= np.linalg.norm(foot-pinch) < .061*w
                    origin = end
                normal = directions[1-i] - ray*cos_angle
                normal /= np.linalg.norm(normal)
                along = np.linspace(.025*w, min(.13*w, .86*lengths[i]), 9)
                line = corner + along[:, None]*ray
                inner = np.rint(line + normal*.023*w).astype(int)
                outer = np.rint(line - normal*.023*w).astype(int)
                coords = np.vstack((inner, outer))
                if np.any(coords < 0) or np.any(coords[:, 0] >= w) or np.any(coords[:, 1] >= bottom):
                    break
                ix, iy = inner.T
                ox, oy = outer.T
                supported = (neutral[iy, ix] & neutral[oy, ox]
                             & (texture[iy, ix] > .72) & (texture[oy, ox] < .64)
                             & (texture[iy, ix]-texture[oy, ox] > .24))
                support.append(np.mean(supported) >= .55)
            if reaches_pinch and len(support) == 2 and all(support):
                found.append((distance, corner, True))
    return found


def _loop_corners(texture, neutral, pinch, bgr):
    """Test if the loop attachment coincides with two observed cloth edges.

    The loop proposes a location only. Along both rays, fabric texture on the
    inside and bare tabletop on the outside must support the same corner.
    """
    h, w = texture.shape
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    tags, _ = cv2.findContours(cv2.inRange(hsv, (6, 90, 100), (45, 255, 255)),
                               cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for tag in tags:
        if not .0003*w*h < cv2.contourArea(tag) < .015*w*h:
            continue
        for corner in cv2.approxPolyDP(tag, .007*w, True).reshape(-1, 2):
            distance = np.linalg.norm(pinch-corner)
            if not (.09*w <= distance <= .39*w) or corner[1] >= pinch[1]-.055*w:
                continue
            primary = (pinch-corner)/distance
            for side in (-1, 1):
                normal = np.array([-primary[1], primary[0]])*side
                for angle in (-.28, 0., .28):
                    secondary = normal*np.cos(angle) + primary*np.sin(angle)
                    interior = primary-secondary*np.dot(secondary, primary)
                    interior /= np.linalg.norm(interior)
                    checks = []
                    for ray, into, length in [(primary, normal, distance*.84),
                                              (secondary, interior, .14*w)]:
                        loc = corner + np.linspace(.035*w, length, 10)[:, None]*ray
                        # The lifted side can bow outwards between the loop
                        # and the pad. Probe across a band, away from its hem.
                        offset = min(.040*w, .17*length)
                        xy = np.rint(np.stack([loc + offset*into, loc - offset*into])).astype(int)
                        if (np.any(xy < 0) or np.any(xy[:, :, 0] >= w) or np.any(xy[:, :, 1] >= h)
                                or np.any(xy[:, :, 1] >= pinch[1])):
                            break
                        ix, iy = xy[0].T
                        ox, oy = xy[1].T
                        contrasted = (neutral[iy, ix] & neutral[oy, ox]
                                      & (texture[iy, ix] > .74) & (texture[oy, ox] < .62)
                                      & (texture[iy, ix]-texture[oy, ox] > .31))
                        checks.append(np.mean(contrasted) >= .70)
                    if len(checks) == 2 and all(checks):
                        found.append((distance, corner, True))
                        break
    return found


class WristObserver:
    """Use one observer per wrist and feed its frames in acquisition order.

    XY coordinates are fractions of the wrist image's width and height. Gap
    and corner distance use image width. cloth_near is projected proximity.
    cloth_tracks_jaw compares optical motion with separate background tracks.
    A monocular egocentric image does not measure table-relative clearance.
    """

    def __init__(self, side="left"):
        if side not in ("left", "right"):
            raise ValueError("side must be left or right")
        self.side = side
        self.detector = cv2.createLineSegmentDetector(cv2.LSD_REFINE_NONE)
        self._reset()

    def _reset(self):
        self.previous = None
        self.saw_open = False
        self.previous_geometry = None
        self.previous_corner = None
        self.attached_motion = False
        self.stationary_frames = 0
        self.material_absent_frames = 0

    def _tracks(self, gray):
        if self.previous is None:
            return None, False
        prev_gray, points, groups = self.previous
        if prev_gray.shape != gray.shape or points is None or len(points) < 10:
            return None, False
        current, ok, error = cv2.calcOpticalFlowPyrLK(prev_gray, gray, points, None,
                                                      winSize=(17, 17), maxLevel=2)
        if current is None:
            return None, False
        delta = current.reshape(-1, 2) - points.reshape(-1, 2)
        good = ok.ravel().astype(bool) & (error.ravel() < 15)
        cloth = delta[good & groups]
        background = delta[good & ~groups]
        if len(cloth) < 4:
            return None, False
        stationary = np.quantile(np.linalg.norm(cloth, axis=1), .70) < .005*gray.shape[1]
        if len(background) < 6:
            return None, stationary
        bg_median = np.median(background, axis=0)
        bg_shift = np.linalg.norm(bg_median)
        if bg_shift < .011*gray.shape[1] or np.median(np.linalg.norm(background-bg_median, axis=1)) > .45*bg_shift:
            return None, stationary
        # A patch attached to a wrist should move very little in its frame,
        # even while the separate exterior scene moves consistently.
        if np.quantile(np.linalg.norm(cloth, axis=1), .70) < .29*bg_shift:
            return True, stationary
        return None, stationary

    def _remember(self, gray, pinch, texture, neutral):
        h, w = gray.shape
        y, x = np.ogrid[:h, :w]
        local = ((x-pinch[0])**2 + (y-pinch[1])**2 < (.17*w)**2) & (y < pinch[1]-5)
        remote = (np.abs(x-pinch[0]) > .25*w) & (y < pinch[1]-.08*h)
        exterior_texture = cv2.blur((texture < .72).astype(np.float32), (31, 31))
        features = []
        labels = []
        for mask, is_cloth in [(local & neutral & (texture > .81), True),
                               (remote & (exterior_texture > .70), False)]:
            pts = cv2.goodFeaturesToTrack(gray, 24, .017, 5, mask=mask.astype(np.uint8))
            if pts is not None:
                features.extend(pts)
                labels.extend([is_cloth]*len(pts))
        self.previous = (gray, np.asarray(features, dtype=np.float32) if features else None,
                         np.asarray(labels, dtype=bool))

    def update(self, frame):
        out = _blank()
        if not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3 or min(frame.shape[:2]) < 48:
            self._reset()
            return out
        w = 360
        h = round(w * frame.shape[0] / frame.shape[1])
        if not 0.45*w < h < 1.1*w:
            self._reset()
            return out
        bgr = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        tips = _jaw_tips(gray, .500 if self.side == "left" else .515)
        if tips is None:
            self._reset()
            return out
        pinch = tips.mean(axis=0)
        gap = float((tips[1, 0]-tips[0, 0])/w)
        jaw = "open" if gap >= .08 else "closed" if gap <= .027 else "partial"
        scale = np.array([w, h])
        out.update(valid=True, jaw_state=jaw, jaw_gap=round(gap, 4),
                   pinch_xy=(pinch/scale).round(4).tolist(),
                   jaw_tips_xy=(tips/scale).round(4).tolist())
        texture, neutral = _material(gray, bgr)
        cx, cy = np.rint(pinch).astype(int)
        roi = np.s_[cy-16:cy-4, cx-14:cx+15]
        material_fraction = float(np.mean(neutral[roi] & (texture[roi] > .80)))
        smooth_fraction = float(np.mean(texture[roi] < .55))
        near = True if material_fraction > .37 else False if smooth_fraction > .90 else None
        out["cloth_near"] = near
        if jaw == "closed" and near is not True:
            self.material_absent_frames += 1
            if self.material_absent_frames >= 3:
                self.saw_open = False
        else:
            self.material_absent_frames = 0
        lines = _boundary_segments(gray, texture, neutral, pinch, self.detector) if near is True else []
        for a, b, direction, length, _ in lines:
            along = np.clip(np.dot(pinch-a, direction), 0., length)
            if length > .08*w and np.linalg.norm(a+along*direction-pinch) < .038*w:
                out["boundary_xy"] = (np.stack([a, b])/scale).round(4).tolist()
                break
        candidates = _corner_candidates(lines, pinch, w)
        if near is True:
            candidates += _exposed_tips(texture, neutral, pinch, bgr)
            candidates += _loop_corners(texture, neutral, pinch, bgr)
            candidates.sort(key=lambda c: c[0])
        geometry = "unknown"
        corner = None
        if candidates:
            dist, corner, edge = next((c for c in candidates if c[0] <= .028*w or c[2]), candidates[0])
            out["corner_xy"] = (corner/scale).round(4).tolist()
            out["corner_distance"] = round(float(dist/w), 4)
            if jaw == "closed" and self.saw_open:
                if dist <= .028*w:
                    geometry = "corner"
                elif edge and dist >= .060*w:
                    geometry = "edge"
        self.saw_open |= jaw == "open"
        if jaw == "closed" and near is True and self.saw_open:
            out["cloth_tracks_jaw"], stationary = self._tracks(gray)
            self.stationary_frames = self.stationary_frames + 1 if stationary else 0
            self.attached_motion |= out["cloth_tracks_jaw"] is True
        else:
            self.stationary_frames = 0
            self.attached_motion = False
        if (geometry != "unknown" and self.previous_geometry == geometry
                and (self.attached_motion or self.stationary_frames >= 2)
                and self.previous_corner is not None and np.linalg.norm(corner-self.previous_corner) < .055*w):
            out["contact_geometry"] = geometry
        self.previous_geometry = geometry
        self.previous_corner = corner
        self._remember(gray, pinch, texture, neutral)
        out["evidence"] = {"material_texture_fraction": round(material_fraction, 3),
                           "smooth_fraction": round(smooth_fraction, 3),
                           "supported_boundaries": len(lines),
                           "corner_candidates": len(candidates),
                           "projected_geometry": geometry,
                           "near_patch_stationary_frames": self.stationary_frames}
        return out
