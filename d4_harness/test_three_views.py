"""End-to-end image fixtures. The labels stage the renderer; Observer receives pixels and time only."""

import unittest

from detector import INSTRUCTION, Observer
from test_head import head_sequence
from test_wrist import wrist_frame


def observe_sequence(**scene_options):
    observer = Observer()
    t = 0
    rows = []
    for phase, head in head_sequence(**scene_options):
        withdrawn = phase in ("flat", "release", "settled")
        jaw, location = ("open", "table") if withdrawn else ("closed", "corner")
        left = wrist_frame("left", jaw, location)
        right = wrist_frame("right", jaw, location)
        # Sample at 5 Hz and leave time for both hands to withdraw.
        for _ in range(3 if phase == "settled" else 1):
            t += .2
            rows.append(observer.update(t, head, left, right))
    return rows


class ThreeViewTests(unittest.TestCase):
    def test_one_fold_from_pixels(self):
        frames = observe_sequence()
        events = [e for r in frames for e in r["events"]]
        changes = [e for e in events if e in ("to_flip", "to_place", "complete")]
        self.assertEqual(changes, ["to_flip", "to_place", "complete"])
        self.assertEqual(frames[-1]["stage"], "完成")
        self.assertTrue(all(r["instruction"] == INSTRUCTION for r in frames))

    def test_misalignment_or_occlusion_never_authorizes_place(self):
        for args in (dict(left_offset=-40), dict(cover=True), dict(tag=False)):
            with self.subTest(args=args):
                events = [e for r in observe_sequence(**args) for e in r["events"]]
                self.assertIn("to_flip", events)
                self.assertNotIn("to_place", events)
                self.assertNotIn("complete", events)
