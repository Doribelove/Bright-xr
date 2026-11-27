import unittest

from detector import INSTRUCTION, PhaseTracker


class PhaseTests(unittest.TestCase):
    def setUp(self):
        self.tracker = PhaseTracker()
        self.t = 0
        self.events = []
        self.flat = dict(valid=True, flat=True, grippers_clear=True)
        self.lift = dict(valid=True, flat=False, lifted=True, same_edge=True, grip_geometry="corner")
        self.across = dict(self.lift, traversed=True, near_target=False)
        self.aligned = dict(self.across, near_target=True)
        self.settled = dict(valid=True, compact=True, grippers_clear=True)
        self.open = dict(valid=True, jaw_state="open", cloth_near=False)
        self.held = dict(valid=True, jaw_state="closed", cloth_near=True, contact_geometry="unknown")

    def feed(self, head, left, right, count=4):
        for _ in range(count):
            self.t += .17
            result = self.tracker.step(self.t, head, left, right)
            self.assertEqual(result["instruction"], INSTRUCTION)
            self.events.extend(result["events"])
        return result

    def grasp(self):
        # The robot can rest with its jaws closed, then close them in sequence.
        self.feed(self.flat, self.held, self.held)
        self.feed(self.flat, self.open, self.held)
        self.feed(self.flat, self.held, self.open)
        return self.feed(self.lift, self.held, self.held)

    def test_full_fold_once(self):
        self.assertEqual(self.grasp()["stage"], "翻边")
        self.assertEqual(self.feed(self.across, self.held, self.held)["stage"], "翻边")
        self.assertEqual(self.feed(self.aligned, self.held, self.held)["stage"], "放下")
        self.assertEqual(self.feed(self.settled, self.open, self.open, 12)["stage"], "完成")
        self.feed(self.flat, self.open, self.open, 12)
        self.assertEqual([x for x in self.events if x in ("to_flip", "to_place", "complete")],
                         ["to_flip", "to_place", "complete"])

    def test_grip_both_tips_but_different_edges(self):
        self.feed(self.flat, self.open, self.open)
        wrist_corner = dict(self.held, contact_geometry="corner")
        result = self.feed(dict(self.lift, same_edge=False), wrist_corner, wrist_corner)
        self.assertEqual(result["stage"], "夹角")
        self.assertIn("lift", self.events)

    def test_a_single_corner_is_insufficient_and_unconfirmed_is_not_a_corner(self):
        self.feed(self.flat, self.open, self.open)
        result = self.feed(dict(self.lift, grip_geometry="unknown"),
                           dict(self.held, contact_geometry="corner"), self.held, 9)
        self.assertEqual(result["stage"], "夹角")

    def test_held_corner_without_lift_does_not_advance(self):
        self.feed(self.flat, self.open, self.open)
        self.assertEqual(self.feed(dict(self.lift, lifted=False), self.held, self.held)["stage"], "夹角")

    def test_early_release_blocks_next_attempt(self):
        self.grasp()
        result = self.feed(self.lift, self.held, self.open)
        self.assertEqual(result["stage"], "需复核")
        self.feed(self.aligned, self.held, self.held)
        self.assertNotIn("to_place", self.events)

    def test_short_unknown_does_not_advance_or_erase_prior_proof(self):
        self.grasp()
        self.feed(self.across, self.held, self.held)
        self.feed(self.aligned, self.held, self.held, 1)
        missing = {"valid": False}
        self.assertEqual(self.feed(self.aligned, missing, self.held, 1)["stage"], "翻边")
        self.assertEqual(self.feed(self.aligned, self.held, self.held, 3)["stage"], "放下")

    def test_fresh_trial_after_stream_loss(self):
        self.grasp()
        self.t += 4
        result = self.feed(self.aligned, self.held, self.held, 10)
        self.assertEqual(result["stage"], "夹角")
        self.assertIn("discontinuity", self.events)
        self.assertNotIn("to_place", self.events)

    def test_drift_after_alignment_revokes_place(self):
        self.grasp()
        self.feed(self.aligned, self.held, self.held, 8)
        result = self.feed(self.across, self.held, self.held)
        self.assertEqual(result["stage"], "翻边")
        self.assertIn("lost_alignment", self.events)

    def test_isolated_terminal_frame_cannot_start_fold(self):
        result = self.feed(self.settled, self.open, self.open, 12)
        self.assertEqual(result["stage"], "夹角")
        self.assertEqual(self.events, [])

    def test_monotonic_input(self):
        self.grasp()
        with self.assertRaises(ValueError):
            self.tracker.step(self.t, self.flat, self.open, self.open)


if __name__ == "__main__":
    unittest.main()
