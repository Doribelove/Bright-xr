"""Verify Case 3 counts and the evidence required to detect a new excess pick."""

import unittest

from case3_counts import Case3Scene, Reading
from rsi_vision import Inventory
from work_order import Case3Gate


def head_scene(red, blue, **grasps):
    head = {"yellow": Reading({"red": red}, True), "mint": Reading({"blue": blue}, True)}
    return Case3Scene({"head": head}, grasps)


class Case3Counts(unittest.TestCase):
    def setUp(self):
        self.gate = Case3Gate()
        self.stamp = 0.
        self.view = Inventory(None, None, 0)

    def observe(self, scene, frames=5):
        decisions = []
        for _ in range(frames):
            self.stamp += .25
            decisions.append(self.gate.update(self.stamp, self.view, scene))
        return {d for d in decisions if d is not None}

    def test_same_cube_in_two_views_is_one(self):
        s = Case3Scene({
            "head": {"yellow": Reading({"red": 1}, True), "mint": Reading({},True)},
            "right": {"yellow": Reading({"red": 1}, True)},
        }, {})
        self.assertEqual(s.stock(), ((1,0), None))

    def test_head_pile_with_two_clear_wrist_angles(self):
        s = Case3Scene({
            "head": {"yellow": Reading({"red": 1}, False)},
            "left": {"yellow": Reading({"red": 3}, True)},
            "right": {"yellow": Reading({"red": 3}, True)},
        }, {})
        self.assertEqual(s.bowls["yellow"], Reading({"red": 3}, True))
        self.assertEqual(self.observe(s), {"overflow"})

    def test_conflicting_views_preserve_lower_bound_without_claiming_a_total(self):
        s = Case3Scene({
            "head": {"yellow": Reading({"red": 1}, True)},
            "left": {"yellow": Reading({"red": 2}, True)},
            "right": {"mint": Reading({"blue": 1}, True)},
        }, {})
        self.assertEqual(s.bowls["yellow"], Reading({"red": 2}, False))
        self.assertIsNone(s.report()["yellow"]["total"])
        self.assertIsNone(s.stock()[0])
        self.assertEqual(self.observe(s), set())

    def test_one_wrist_and_unresolved_head_do_not_establish_two_red(self):
        s = Case3Scene({
            "head": {"yellow": Reading({}, False), "mint": Reading({"blue": 1}, True)},
            "left": {"yellow": Reading({"red": 2}, True)},
        }, {})
        self.assertEqual(s.bowls["yellow"], Reading({"red": 2}, False))
        self.assertEqual(self.observe(s), set())

    def test_below_quota_new_red_is_permitted(self):
        self.assertEqual(self.observe(head_scene(1,0,left="empty")), set())
        self.assertEqual(self.observe(head_scene(1,0,left="red")), set())

    def test_full_quota_then_new_red_in_same_hand(self):
        self.assertEqual(self.observe(head_scene(2,0,left="empty")), set())
        self.assertEqual(self.observe(head_scene(2,0,left="red"), frames=2), set())
        self.assertEqual(self.observe(head_scene(2,0,left="red"), frames=1), {"extra_pick_red"})

    def test_quota_seen_only_by_grasping_wrist_is_not_independent(self):
        bowl = {"yellow": Reading({"red": 2},True)}
        for grasp in ("empty", "red"):
            self.assertEqual(self.observe(Case3Scene({"left": bowl},{"left": grasp})), set())

    def test_opening_one_hand_cannot_arm_the_other_hand(self):
        self.assertEqual(self.observe(head_scene(2,0,left="empty",right=None)), set())
        self.assertEqual(self.observe(head_scene(2,0,left=None,right="red")), set())

    def test_discontinuous_grasps_cannot_be_combined(self):
        self.assertEqual(self.observe(head_scene(2,0,left="empty",right="empty")), set())
        for i in range(8):
            self.assertEqual(self.observe(head_scene(2,0,left="red" if i%2 else None,
                                                    right=None if i%2 else "red"), frames=1), set())

    def test_unreleased_red_is_not_another_pick(self):
        self.assertEqual(self.observe(head_scene(1,0,left="red")), set())
        self.assertEqual(self.observe(head_scene(2,0,left="red")), set())

    def test_two_red_then_correct_blue_continues_until_placed(self):
        for grasp in ("empty","blue"):
            self.assertEqual(self.observe(head_scene(2,0,left=grasp)), set())
        self.assertEqual(self.observe(head_scene(2,1,left="empty")), {"complete"})
