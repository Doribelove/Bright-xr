"""Head-view diagnostics for a displaced loop corner and the released D4 cloth."""

from collections import deque

import cv2
import numpy as np
from head import HeadObserver


class ClothMotion:
    """Keep one instance per attempt. Outputs describe image evidence, not an action command."""

    def __init__(self):
        self.flat_samples = deque(maxlen=12)
        self.reference = None
        self.start_open = [False, False]
        self.contact_seen = False
        self.last_t = None
        self.dwell = {}
        self.empty_since = None
        self.grasp_edge = None
        self.initial_depths = None
        self.started_transfer = False
        self.edge_lines = cv2.createLineSegmentDetector(cv2.LSD_REFINE_NONE)

    def _sustained(self, key, t, flag, duration=.23):
        if not flag:
            self.dwell.pop(key, None)
            return False
        first, previous = self.dwell.get(key, (t, t))
        if t - previous > .65:
            first = t
        self.dwell[key] = (first, t)
        return t - first >= duration

    @staticmethod
    def _shape(frame):
        if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3
                or frame.shape[2] != 3 or min(frame.shape[:2]) < 32):
            return None
        h = round(480 * frame.shape[0] / frame.shape[1])
        if not 165 <= h <= 450:
            return None
        image = cv2.resize(frame, (480, h), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        light = gray.astype(np.float32)
        residual = light - cv2.GaussianBlur(light, (0, 0), 1.45)
        texture = cv2.blur(residual * residual, (9, 9))
        # Exclude dark metal and saturated skin/loop pixels from the white textile mask.
        rejected = cv2.dilate(np.uint8((gray < 118) | (hsv[:, :, 1] > 60)),
                              np.ones((11, 11), np.uint8))
        textile = ((texture > 1.2**2) & (rejected == 0)).astype(np.uint8)
        textile[:round(.22*h)] = 0
        textile[:, :45] = textile[:, -45:] = 0
        textile = cv2.morphologyEx(textile, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
        textile = cv2.morphologyEx(textile, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        contours = cv2.findContours(textile, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        cloth = max(contours, key=cv2.contourArea, default=None)
        if cloth is None or cv2.contourArea(cloth) < 700:
            return None
        x, y, width, height = cv2.boundingRect(cloth)
        if not 72 < width < 288 or not .15*h < height < .9*h:
            return None
        area = cv2.contourArea(cloth)
        solidity = area / cv2.contourArea(cv2.convexHull(cloth))
        side1, side2 = cv2.minAreaRect(cloth)[1]
        fill = area / (side1 * side2)
        occupancy = float(rejected[max(0,y-8):y+height, max(0,x-10):x+width+10].mean())

        # The loop can hang vertically or run under a pad. Its relative location
        # uses the local textile box so camera panning is not a displacement.
        yellow = cv2.inRange(hsv, (12, 95, 90), (42, 255, 255))
        tags = cv2.findContours(yellow, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        candidates = []
        for tag in tags:
            size = cv2.contourArea(tag)
            if not 6 < size < 250 or len(tag) < 3:
                continue
            center = tag[:, 0].mean(axis=0)
            if not (x-10 <= center[0] <= x+width+12 and y-10 <= center[1] <= y+height+10):
                continue
            sides = cv2.minAreaRect(tag)[1]
            if min(sides) <= 0 or max(sides) / min(sides) < 1.45:
                continue
            _, vy, _, _ = cv2.fitLine(tag, cv2.DIST_L2, 0, .01, .01).ravel()
            candidates.append((size, (float((center[0]-x)/width),
                                      float((center[1]-y)/height), abs(float(vy)))))
        marker = max(candidates, default=(0,None))[1]
        tips = HeadObserver._tips(gray, x + width, y, (x, y + height), (x + width, y + height))
        return ((x, y, width, height), fill, solidity, occupancy, marker, tips)

    @staticmethod
    def _bare_table(frame):
        if not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3 or min(frame.shape[:2]) < 32:
            return False
        small = cv2.resize(frame, (480, 270), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small[90:215, 135:335], cv2.COLOR_BGR2GRAY)
        light = gray.astype(np.float32)
        residual = light - cv2.GaussianBlur(light, (0, 0), 1.45)
        textured = cv2.blur(residual * residual, (9, 9)) > 1.2**2
        return bool(np.mean(textured) < .10 and np.mean(gray < 118) < .03)

    def _target_outline_y(self, frame, box, from_near):
        """Recover an untagged target edge when current textile/table contrast supports it."""
        x,y,w,h = box
        gh = round(480*frame.shape[0]/frame.shape[1])
        g = cv2.cvtColor(cv2.resize(frame,(480,gh),interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        segments = self.edge_lines.detect(g)[0]
        if segments is None:
            return None
        light = g.astype(np.float32)
        delta = light - cv2.GaussianBlur(light,(0,0),1.45)
        texture = cv2.blur(delta*delta,(9,9))
        expected = y if from_near else y+h
        into_cloth = 1 if from_near else -1
        supported = []
        for x1,y1,x2,y2 in segments.reshape(-1,4):
            if x1>x2:
                x1,y1,x2,y2 = x2,y2,x1,y1
            if (not .54*w < x2-x1 < 1.2*w or abs(y2-y1) > .30*(x2-x1) or
                    max(x1,x)-min(x2,x+w) > -.5*w or abs(.5*(y1+y2)-expected) > .17*h):
                continue
            xs=np.linspace(x1+3,x2-3,23).astype(int)
            ys=np.rint(y1+(xs-x1)*(y2-y1)/(x2-x1)).astype(int)
            if min(ys)<10 or max(ys)+10>=gh:
                continue
            inside = texture[ys+8*into_cloth,xs]
            outside = texture[ys-8*into_cloth,xs]
            good = ((g[ys+8*into_cloth,xs] > 130) & (g[ys-8*into_cloth,xs] > 125)
                    & (inside > 1.08**2) & (inside > 1.25*outside))
            if np.mean(good) >= .65:
                slope=float((y2-y1)/(x2-x1))
                supported.append((float(x2-x1), slope, float(y1-slope*x1)))
        return max(supported, default=None)

    def _edge_motion(self, t, frame, box, tips, marker, contact, wrists, metrics, result):
        if any(w.get("jaw_state") == "open" for w in wrists):
            self.grasp_edge = None
            self.initial_depths = None
            self.started_transfer = False
        if not all(contact) or any(tip is None for tip in tips):
            return
        x, y, width, height = box
        ref_width, ref_aspect, _, ref_tag_y, _ = self.reference
        depth = height / width / ref_aspect
        local = [((tx-x)/width, (ty-y)/height) for tx, ty in tips]
        if not (-.12 <= local[0][0] <= .32 and .68 <= local[1][0] <= 1.12
                and local[1][0]-local[0][0] > .53):
            return
        metrics["tip_depths_relative"] = [round(p[1],3) for p in local]
        near = all(.56 < p[1] < 1.13 for p in local)
        far = all(-.12 < p[1] < .40 for p in local)
        if self.grasp_edge is None and depth > .77:
            for edge, candidate in (("near", near), ("far", far)):
                if self._sustained("initial_"+edge, t, candidate, .15):
                    self.grasp_edge = edge
        if self.grasp_edge is None:
            return
        result["grasp_edge"] = self.grasp_edge
        from_near = self.grasp_edge == "near"
        result["transfer_direction"] = "near_to_far" if from_near else "far_to_near"
        # If the loop is on the stationary side it anchors that edge as the
        # camera pans. A tag on the moving edge cannot provide this reference.
        sign = 1 if from_near else -1
        stationary_tag = marker is not None and (ref_tag_y < .30 if from_near else ref_tag_y > .70)
        if stationary_tag:
            target_y = [y+marker[1]*height]*2
            metrics["target_evidence"] = "loop_on_opposite_edge"
        else:
            line = self._target_outline_y(frame, box, from_near)
            if line is None:
                return
            _, slope, intercept = line
            target_y = [slope*tip[0]+intercept for tip in tips]
            metrics["target_evidence"] = "textile_table_boundary"
        distances = np.array([sign*(tip[1]-ty)/(ref_aspect*ref_width) for tip,ty in zip(tips,target_y)])
        metrics["distance_to_target_depths"] = distances.round(3).tolist()
        if self.initial_depths is None and min(distances) > .47:
            self.initial_depths = distances
        if self.initial_depths is None:
            return
        travel = float(min(self.initial_depths - distances))
        metrics["minimum_tip_travel"] = round(travel,3)
        if self._sustained("moving", t, depth < .80 and travel > .22):
            self.started_transfer = True
            result["bilateral_transfer"] = True
        fraction = min((self.initial_depths-distances)/self.initial_depths)
        crossed = self.started_transfer and fraction > .60 and max(distances) < .30 and depth < .78
        if self._sustained("toward_opposite", t, crossed):
            result["bilateral_turn"] = True

    def update(self, t, head_frame, left_observation, right_observation):
        if self.last_t is not None and (t <= self.last_t or t-self.last_t > 2.25):
            self.__init__()
        self.last_t = t
        shape = self._shape(head_frame)
        result = dict(partial_lift=None, asymmetric=None, side=None, clear=None,
                      bunched=None, compact_fold_like=None, flat_reference=None,
                      workspace_empty=None, grasp_edge=None, transfer_direction=None,
                      bilateral_transfer=None, bilateral_turn=None, metrics={})
        wrists = (left_observation or {}, right_observation or {})
        for i, wrist in enumerate(wrists):
            if wrist.get("valid") and wrist.get("jaw_state") == "open":
                self.start_open[i] = True
        if shape is None:
            self.dwell.clear()
            if self._bare_table(head_frame):
                self.empty_since = self.empty_since if self.empty_since is not None else t
                if t - self.empty_since >= .50:
                    if self.reference is not None:
                        self.__init__()
                        self.last_t = t
                        self.empty_since = t - .50
                    result["workspace_empty"] = True
            else:
                self.empty_since = None
            return result
        self.empty_since = None
        box, fill, solidity, occupancy, marker, tips = shape
        _, _, width, height = box
        aspect = height / width
        clear = occupancy < .065
        contact = [self.start_open[i] and w.get("valid") and w.get("jaw_state") == "closed"
                   and (w.get("cloth_near") is True or w.get("cloth_tracks_jaw") is True)
                   for i, w in enumerate(wrists)]
        metrics = dict(cloth_box=list(box), rectangular_fill=round(fill, 3),
                       solidity=round(solidity, 3), aspect=round(aspect, 3),
                       occluder_fraction=round(occupancy, 3),
                       loop_xy_tilt=[round(v,3) for v in marker] if marker else None)
        result.update(clear=clear, metrics=metrics)
        flat_candidate = bool(occupancy < .11 and marker and .57 < aspect < 1.07
                              and abs(marker[1]-.5) > .20 and abs(marker[0]-.5) > .18
                              and fill > .68 and solidity > .86)
        result["flat_reference"] = self._sustained("flat_reference", t, flat_candidate and not self.contact_seen)
        if not self.contact_seen and flat_candidate:
            self.flat_samples.append((width, aspect, *marker))
            if len(self.flat_samples) >= 3:
                self.reference = np.median(self.flat_samples, axis=0)
        if self.reference is None:
            return result
        ref_width, ref_aspect, ref_x, ref_y, ref_tilt = self.reference
        if not clear and any(contact):
            self.contact_seen = True
        if not self.contact_seen or not .65 < width/ref_width < 1.40:
            return result
        self._edge_motion(t, head_frame, box, tips, marker, contact, wrists, metrics, result)
        sign = 1 if ref_x > .5 else -1
        side = "right" if sign == 1 else "left"
        inward = sign*(ref_x-marker[0]) if marker else None
        # A pad covering an unmoved tag can alter its orientation. Require
        # movement into the remaining cloth outline as independent evidence.
        displaced = (marker is not None and inward > .13 and abs(marker[2]-ref_tilt) > .39
                     and not clear and contact[1 if sign == 1 else 0])
        if self._sustained("displaced", t, displaced):
            result.update(partial_lift=True, asymmetric=True, side=side)
        distorted = (marker is not None and abs(marker[1]-ref_y) > .30 and abs(marker[2]-ref_tilt) > .45
                     and solidity < .93 and fill < .77 and aspect/ref_aspect > .76)
        compact = .37 < aspect/ref_aspect < .77 and fill > .70 and solidity > .84
        result["bunched"] = self._sustained("bunched", t, clear and distorted, .35)
        result["compact_fold_like"] = self._sustained("compact", t, clear and compact and not distorted, .35)
        metrics["depth_relative_to_flat"] = round(float(aspect/ref_aspect), 3)
        metrics["loop_inward_shift"] = round(float(inward), 3) if marker else None
        return result
