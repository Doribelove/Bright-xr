"""Deterministic BGR fixture for the two EX001 wrist-camera observers."""

import json
import unittest

import cv2
import numpy as np

from wrist import WristObserver


def wrist_frame(side="left", jaw="closed", placement="corner", step=0):
    """Render a 360x270 BGR frame with an optional textured, tracked towel.

    jaw: open, partial or closed. placement: corner, edge or table. Changing
    step translates only the exterior background markers; the visible towel
    patch stays in the same gripper coordinates. This simulates relative
    motion, without introducing a claim about absolute height above a table.
    """
    if side not in ("left", "right") or jaw not in ("open", "partial", "closed"):
        raise ValueError("unknown side or jaw state")
    if placement not in ("corner", "edge", "table"):
        raise ValueError("unknown placement")
    height, width = 270, 360
    image = np.full((height, width, 3), 199, np.uint8)
    center = 180 if side == "left" else 185
    for x in (12, 47, 82, 278, 313, 348):
        for row in (30, 60, 95):
            # Place repeatable landmarks in the outer, separately moving view.
            c = (x+int(step)*6) % width
            cv2.rectangle(image, (c, row), (c+4, row+5), (158, 160, 159), -1)
    polygons = {"corner": [[180, 140], [83, 74], [127, 12], [235, 74]],
                "edge": [[154, 58], [261, 36], [309, 160], [196, 207]]}
    if placement in polygons:
        shape = np.asarray(polygons[placement], np.int32)
        if side == "right":
            shape[:, 0] = center + 180 - shape[:, 0]
        mask = np.zeros((height, width), np.uint8)
        cv2.fillPoly(mask, [shape], 255)
        rng = np.random.default_rng(321)
        textile = np.clip(180 + rng.normal(0, 6, mask.shape), 0, 255).astype(np.uint8)
        image[mask > 0] = textile[mask > 0, None]
    half_gap = {"open": 45, "partial": 9, "closed": 2}[jaw]
    for sign in (-1, 1):
        c = center+half_gap*sign
        pad = np.array([[c, 143], [c+28*sign, 153],
                        [c+90*sign, 254], [c+25*sign, 254]], np.int32)
        cv2.fillPoly(image, [pad], (28, 28, 28))
    return image


class WristTests(unittest.TestCase):
    def test_open_close_and_projected_material(self):
        for side in ("left", "right"):
            observer = WristObserver(side)
            for state in ("open", "partial", "closed"):
                result = observer.update(wrist_frame(side, state, "corner"))
                self.assertTrue(result["valid"])
                self.assertEqual(result["jaw_state"], state)
                self.assertTrue(result["cloth_near"])
                json.dumps(result, allow_nan=False)

    def test_corner_and_edge_require_an_observed_closure(self):
        for side in ("left", "right"):
            for placement in ("corner", "edge"):
                with self.subTest(side=side, placement=placement):
                    observer = WristObserver(side)
                    closed = wrist_frame(side, "closed", placement)
                    for _ in range(4):
                        self.assertEqual(observer.update(closed)["contact_geometry"], "unknown")
                    observer.update(wrist_frame(side, "open", placement))
                    observations = [observer.update(closed) for _ in range(4)]
                    self.assertEqual(observations[-1]["contact_geometry"], placement)
                    self.assertIsNotNone(observations[-1]["corner_xy"])
                    self.assertIsNone(observations[-1]["cloth_lifted"])

    def test_white_table_and_missing_image(self):
        for side in ("left", "right"):
            observer = WristObserver(side)
            observer.update(wrist_frame(side, "open", "table"))
            result = observer.update(wrist_frame(side, "closed", "table"))
            self.assertFalse(result["cloth_near"])
            self.assertEqual(result["contact_geometry"], "unknown")
            missing = observer.update(None)
            self.assertFalse(missing["valid"])
            self.assertIsNone(missing["cloth_near"])
            self.assertIsNone(missing["pinch_xy"])

    def test_relative_motion_is_distinct_from_height(self):
        for side in ("left", "right"):
            observer = WristObserver(side)
            observer.update(wrist_frame(side, "open"))
            sequence = [observer.update(wrist_frame(side, "closed", "corner", step))
                        for step in range(4)]
            self.assertTrue(any(frame["cloth_tracks_jaw"] is True for frame in sequence))
            self.assertTrue(all(frame["cloth_lifted"] is None for frame in sequence))


if __name__ == "__main__":
    unittest.main()
