"""Head-camera observations for the orange-loop D4 towel on the 425 table."""

import math

import cv2
import numpy as np


class HeadObserver:
    """One instance per episode. Coordinates are in a 640-pixel-wide head image."""

    def __init__(self, allow_upright=False):
        self.allow_upright = allow_upright
        self.lines = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD)
        self.marker = None
        self.missing = 0
        self.flat_ratio = None
        self.last_ratio = None
        self.held = False
        self.crossed = False
        self.clear_after_cross = False
        self.corner_candidate_frames = 0
        self.corner_observed = False
        self.lift_frames = 0
        self.target_frames = 0
        self.target_edge = None
        self.flat_width = None
        self.locked_edge = None
        self.unobserved = 0

    @staticmethod
    def _empty():
        return {
            'valid': False, 'flat': None, 'lifted': None, 'traversed': None,
            'near_target': None, 'compact': None, 'grippers_clear': None,
            'grip_geometry': 'unknown', 'same_edge': None, 'corners_px': None,
            'metrics': {},
        }

    @staticmethod
    def _marker(image, allow_upright=False):
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        yellow = cv2.inRange(hsv, (12, 95, 90), (42, 255, 255))
        height, width = yellow.shape
        options = []
        for contour in cv2.findContours(yellow, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, w, h = cv2.boundingRect(contour)
            area = cv2.contourArea(contour)
            if (0.18 * width < x < 0.79 * width and 0.12 * height < y < 0.85 * height
                    and 8 < area < 360 and 4 <= w <= 45):
                if 3 <= h <= 19 and w >= 0.9*h:
                    options.append((area, x, y + 0.5*h))
                elif allow_upright and 6 <= h <= 38 and h > w:
                    options.append((area, x + 0.5*w, y + h - 1))
        return max(options, default=None)

    @staticmethod
    def _edge_band(segments, mx, my, nominal, texture, target_edge=None, allow_acquire=True):
        """Relocate the stationary near edge in this image; the tag moves with the far corner."""
        anchor_x = target_edge[1][0] if target_edge is not None else mx
        center = anchor_x - nominal / 2
        dx = segments[:, 2] - segments[:, 0]
        dy = segments[:, 3] - segments[:, 1]
        slopes = dy / np.where(np.abs(dx) > 1, dx, 1)
        mids = 0.5 * (segments[:, :2] + segments[:, 2:])
        projections = mids[:, 1] + slopes * (center - mids[:, 0])
        common = ((np.abs(dx) > nominal * 0.095) & (np.abs(slopes) < 0.32)
                  & (mids[:, 0] > anchor_x - nominal * 1.29) & (mids[:, 0] < anchor_x + nominal * 0.13))
        def groups(mask):
            options = []
            for y in projections[mask]:
                active = mask & (np.abs(projections - y) < 6)
                lines = segments[active].reshape(-1, 2)
                left, right = lines[:, 0].min(), lines[:, 0].max()
                coverage = right - left
                if coverage < nominal * 0.52 or coverage > nominal * 1.42:
                    continue
                slope, intercept = np.polyfit(lines[:, 0], lines[:, 1], 1)
                if abs(slope) > 0.31:
                    continue
                xs = np.linspace(left + 6, right - 6, 32).astype(int)
                ys = np.rint(slope * xs + intercept).astype(int)
                if min(ys) < 18 or max(ys) + 18 >= texture.shape[0]:
                    continue
                above = float(np.median(texture[ys - 16, xs]))
                below = float(np.median(texture[ys + 16, xs]))
                options.append((slope*center+intercept, coverage, left, right, slope, intercept, above, below))
            return options
        def textile_above(row):
            return row[6] > 0.96 and row[6] > 1.05 * row[7] and row[7] < 1.55

        tracked = False
        bottom = None
        if target_edge is not None:
            l, r = target_edge
            width = r[0] - l[0]
            expected = l[1] + (r[1]-l[1])*(center-l[0])/width
            options = groups(common & (np.abs(projections-expected) < .085*width))
            supported = []
            for row in options:
                endpoints = ((row[2], row[4]*row[2]+row[5]), (row[3], row[4]*row[3]+row[5]))
                drift = max(math.dist(old,new) for old,new in zip(target_edge,endpoints))
                if textile_above(row) and drift < .14*width and abs(row[1]-width) < .18*width:
                    supported.append((drift, row))
            if supported:
                bottom = min(supported, key=lambda pair: pair[0])[1]
                tracked = True
        if bottom is None and allow_acquire:
            near = groups(common & (projections > my + 0.21 * nominal) &
                          (projections < my + 0.93 * nominal))
            bottom = max((r for r in near if textile_above(r)),
                         key=lambda r: (int(r[0]/5), r[1]), default=None)
        if bottom is None:
            return None, None, False
        # Once held, the visible back outline may be the crease halfway across
        # the towel, while the tagged free edge continues to the near corners.
        far_mask = np.abs(projections - my) < .10*nominal
        if tracked and not allow_acquire:
            far_mask = ((projections < bottom[0]-.19*bottom[1]) &
                        (projections > bottom[0]-1.03*bottom[1]))
        far = groups(common & far_mask)
        far = [r for r in far if r[7] > 1.0 and r[7] > 1.08 * r[6] and r[6] < 1.65]
        top = max(far, key=lambda r: r[1], default=None)
        return bottom, top, tracked

    @staticmethod
    def _tips(gray, mx, my, target_l, target_r):
        width = target_r[0] - target_l[0]
        x0 = max(1, int(min(target_l[0], mx-width) - width * 0.19))
        x1 = min(gray.shape[1]-1, int(max(target_r[0], mx) + width * 0.19))
        y0 = max(1, int(my - width * 0.13))
        y1 = min(gray.shape[0]-1, int(max(target_l[1], target_r[1]) + width * 0.07))
        if x1 <= x0 or y1 <= y0:
            return None, None
        dark = (gray[y0:y1, x0:x1] < 107).astype('uint8')
        dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        center = (target_l[0] + target_r[0]) * 0.5
        candidates = [[], []]
        for contour in cv2.findContours(dark, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            if cv2.contourArea(contour) < 25:
                continue
            pts = contour.reshape(-1, 2) + (x0, y0)
            side = 0 if float(np.median(pts[:, 0])) < center else 1
            tip_x = np.max(pts[:, 0]) if side == 0 else np.min(pts[:, 0])
            tip_y = float(np.median(pts[np.abs(pts[:, 0]-tip_x) <= 3, 1]))
            candidates[side].append((int(tip_x), tip_y))
        return (max(candidates[0], default=None), min(candidates[1], default=None))

    def update(self, frame):
        result = self._observe(frame)
        if result['valid']:
            self.unobserved = 0
        else:
            self.target_frames = 0
            self.unobserved += 1
            if self.unobserved >= 3:
                # Lost target continuity. A later static pair of tips over the
                # target cannot re-establish the original corner grasps.
                self.corner_observed = False
                self.corner_candidate_frames = 0
        return result

    def _observe(self, frame):
        result = self._empty()
        if frame is None or not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8 or min(frame.shape[:2]) < 32:
            return result
        h = round(frame.shape[0] * 640 / frame.shape[1])
        if not 220 <= h <= 600:
            return result
        image = cv2.resize(frame, (640,h), interpolation=cv2.INTER_AREA)
        tag = self._marker(image, self.allow_upright)
        if tag:
            _, mx, my = tag
            self.marker = (mx, my)
            self.missing = 0
        else:
            self.missing += 1
            if self.marker is None or (self.missing > 2 and self.target_edge is None):
                return result
            mx, my = self.marker
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        g = gray.astype('float32')
        residual = g - cv2.GaussianBlur(g, (0,0), 1.5)
        texture = np.sqrt(np.maximum(cv2.blur(residual*residual,(11,11)),0))
        lines = self.lines.detect(gray)[0]
        if lines is None:
            return result
        nominal = gray.shape[1] * 0.275
        locked = self.held or self.corner_candidate_frames >= 2
        bottom, top, tracked = self._edge_band(lines.reshape(-1,4), mx, my, nominal, texture,
                                               self.target_edge, allow_acquire=not locked and bool(tag))
        if bottom is None:
            self.target_frames = 0
            return result
        _, width, bx0, bx1, slope, intercept, above, below = bottom
        left = (float(bx0), float(slope*bx0+intercept))
        right = (float(bx1), float(slope*bx1+intercept))
        if not (0.71*nominal < width < 1.30*nominal and (tracked or abs(bx1-mx) < 0.26*nominal)):
            return result
        if locked and self.flat_width is not None and abs(width-self.flat_width) > .20*self.flat_width:
            self.target_frames = 0
            return result
        if locked and self.locked_edge is None:
            self.locked_edge = self.target_edge
        if locked and self.locked_edge is not None:
            drift = max(math.dist(a,b) for a,b in zip(self.locked_edge,(left,right)))
            if drift > .24*self.flat_width:
                return result
        top_l = top_r = None
        if top:
            _, far_width, fx0, fx1, fs, fi, _, _ = top
            if 0.63*width <= far_width <= 1.24*width and abs(fx1-(bx1 if tracked else mx)) < 0.23*width:
                top_l, top_r = (float(fx0),float(fs*fx0+fi)), (float(fx1),float(fs*fx1+fi))
        mid_y = (left[1]+right[1])/2
        if top_l is None and (not tag or (mid_y-my)/width < .20):
            self.target_frames = 0
            return result
        far_y = (top_l[1]+top_r[1])/2 if top_l else my
        ratio = (mid_y-far_y)/width
        if not 0.16 < ratio < 1.12:
            return result
        tip_l, tip_r = self._tips(gray, int(bx1), far_y, left, right)
        clear = tip_l is None and tip_r is None
        # A dark jaw outside the cloth halo can touch the search window, but not the textile.
        if (tip_l is None or tip_l[0] < left[0]-.10*width) and (tip_r is None or tip_r[0] > right[0]+.10*width):
            clear = True
        metric = {'height_width_ratio':round(float(ratio),3),'tag_visible':bool(tag),
                  'target_edge_tracked':tracked,'back_outline_observed':bool(top_l),
                  'outline_width_px':round(float(width),1),'texture_inside':round(above,2),
                  'texture_outside':round(below,2),'tip_left':tip_l,'tip_right':tip_r}
        corners = {'near_left':left,'near_right':right,'far_left':top_l,'far_right':top_r}
        result.update(valid=True,grippers_clear=bool(clear),corners_px=corners,metrics=metric)
        init_flat = bool(clear and tag and top_l and .59 <= ratio <= .92)
        if init_flat and not self.held:
            self.flat_ratio = ratio if self.flat_ratio is None else max(self.flat_ratio*.995, ratio)
            self.flat_width = width
        if init_flat or tracked:
            self.target_edge = (left,right)
        if self.flat_ratio is None:
            return result
        frac = ratio / self.flat_ratio
        metric['height_relative_to_flat'] = round(float(frac),3)
        result['flat'] = bool(frac >= .89 and top_l)
        result['compact'] = bool(frac < .70 and clear and self.crossed)
        near_side = (tip_l is not None and tip_r is not None and
                     left[0]-.09*width < tip_l[0] < left[0]+.30*width and
                     right[0]-.30*width < tip_r[0] < right[0]+.09*width)
        if near_side and top_l and not self.held and frac > .83:
            u_l = (tip_l[1]-top_l[1])/(left[1]-top_l[1])
            u_r = (tip_r[1]-top_r[1])/(right[1]-top_r[1])
            metric.update(tip_left_depth=round(u_l,3),tip_right_depth=round(u_r,3))
            if .16 < u_l < .82 and .16 < u_r < .82:
                result.update(grip_geometry='edge',same_edge=False)
                self.corner_candidate_frames = 0
            elif tag and max(math.dist(top_r,(mx,my)), math.dist(tip_l,top_l), math.dist(tip_r,top_r)) < .06*width:
                self.corner_candidate_frames += 1
            else:
                self.corner_candidate_frames = 0
        elif clear and not self.held:
            self.corner_candidate_frames = 0
        # Silhouette contraction alone is ambiguous; both jaws must accompany the cloth.
        lifting = near_side and frac < .84 and self.last_ratio is not None and self.last_ratio-frac > -.05
        self.lift_frames = self.lift_frames + 1 if lifting else 0
        if self.lift_frames >= 2 and not self.held:
            self.held = True
            self.corner_observed = self.corner_candidate_frames >= 2
        if self.held and self.corner_observed and near_side:
            result.update(grip_geometry='corner',same_edge=True)
        if self.held and near_side:
            remaining = max(left[1]-tip_l[1], right[1]-tip_r[1]) / (self.flat_ratio*width)
            metric['remaining_depth_relative_to_flat'] = round(float(remaining),3)
            if frac < .68 and remaining < .55:
                self.crossed = True
        if clear and self.crossed:
            self.clear_after_cross = True
        result['lifted'] = bool(self.held and near_side and not self.clear_after_cross)
        result['traversed'] = bool(self.crossed)
        if self.crossed and near_side:
            distances = [math.dist(tip_l,left)/width,math.dist(tip_r,right)/width]
            metric['tip_to_near_corner_relative'] = [round(float(x),3) for x in distances]
            if max(distances) > .12:
                result['near_target'] = False
            both_at_target = (self.corner_observed and tracked and bool(tag) and bool(top_l) and
                              math.dist((mx,my),right) < .10*width and max(distances) < .075 and
                              all(tip[1] <= target[1]+.035*width for tip,target in ((tip_l,left),(tip_r,right))))
            self.target_frames = self.target_frames + 1 if both_at_target else 0
            if self.target_frames >= 2:
                result['near_target'] = True
        else:
            self.target_frames = 0
        self.last_ratio = frac
        return result
