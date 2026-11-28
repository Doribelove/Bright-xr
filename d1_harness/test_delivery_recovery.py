import unittest

from delivery_recovery import DeliveryRecovery


def inventory(yellow=None,mint=None):
    return {name:{"minimum":value or {},"exact":value is not None}
            for name,value in (("yellow",yellow),("mint",mint))}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.r = DeliveryRecovery(4)
        self.t = 100.

    def look(self,report,**kwargs):
        self.t += .5
        return self.r.update(self.t,report,**kwargs)

    def sequence(self,report,frames=3,**kwargs):
        return [v for _ in range(frames) if (v:=self.look(report,**kwargs))]

    def test_known_deficit_routes_only_one_then_verifies_both_bowls(self):
        wrong = inventory({"red":1},{"red":1})
        rows=self.sequence(wrong,fault="wrong_color")
        plan=rows[-1]
        self.assertEqual((plan["source"],plan["color"],plan["destination"]),("mint","red","yellow"))
        self.assertTrue(self.r.active)
        self.assertFalse(self.sequence(wrong,frames=4,fault="wrong_color"))
        events=self.sequence(inventory({"red":1},{}))
        self.assertEqual([e["reason"] for e in events],["destination_not_confirmed"])
        self.assertTrue(self.r.active)
        self.assertEqual(self.sequence(inventory({"red":2},{}))[-1]["event"],"verified")
        self.assertFalse(self.r.active)

    def test_wrong_blue_in_yellow_goes_to_mint_if_known_empty(self):
        self.assertEqual(self.sequence(inventory({"blue":1},{}),fault="wrong_color")[-1]["destination"],"mint")

    def test_full_destination_and_wrong_color_require_table_witness(self):
        report=inventory({"red":2},{"red":1})
        self.assertNotIn("plan",[e["event"] for e in self.sequence(report,fault="wrong_color")])
        p=self.look(report,table_available=True)
        self.assertEqual(p["destination"],"table")
        returned=inventory({"red":2},{})
        self.assertEqual(self.sequence(returned)[0]["reason"],"table_release_unverified")
        self.assertTrue(self.r.active)
        self.assertEqual(self.sequence(returned,table_released=True)[-1]["event"],"verified")

    def test_covered_target_does_not_authorize_plan_or_verify(self):
        obscured=inventory(None,{"red":1})
        self.assertFalse(any(e["event"]=="plan" for e in self.sequence(obscured,8,fault="wrong_color",table_available=True)))
        events=self.sequence(inventory({},{"red":1}),fault="wrong_color")
        self.assertEqual(events[-1]["event"],"plan")
        self.sequence(inventory({"red":1},None),frames=6)
        self.assertTrue(self.r.active)
        self.assertEqual(self.sequence(inventory({"red":1},{}))[-1]["event"],"verified")

    def test_many_wrong_blocks_each_has_separate_confirmation(self):
        report=inventory({"green":1},{"red":1})
        p=self.sequence(report,fault="wrong_color",table_available=True)[-1]
        self.assertEqual((p["source"],p["color"]),("mint","red"))
        next_state=inventory({"red":1,"green":1},{})
        self.assertEqual(self.sequence(next_state,fault="wrong_color",table_available=True)[-1]["event"],"verified")
        p=self.sequence(next_state,fault="wrong_color",table_available=True)[-1]
        self.assertEqual((p["source"],p["color"],p["destination"]),("yellow","green","table"))

    def test_orange_in_bowl_is_recorded_and_never_selected_from_table(self):
        self.r=DeliveryRecovery(6)
        self.assertFalse(self.sequence(inventory({},{}),table_available=True))
        p=self.sequence(inventory({},{"orange":1}),fault="wrong_color",table_available=True)[-1]
        self.assertEqual((p["source"],p["color"],p["destination"]),("mint","orange","table"))
        self.assertTrue(p["orange_was_in_bowl"])
        self.assertIn("桌面上的橙色积木保持原位",p["instruction"])

    def test_overflow_removes_exactly_one_even_when_another_remains(self):
        first=inventory({"red":4},{})
        plan=self.sequence(first,fault="overflow",table_available=True)[-1]
        self.assertEqual(plan["source_minimum"],4)
        still_extra=inventory({"red":3},{})
        events=self.sequence(still_extra,fault="overflow",table_released=True)
        self.assertEqual([e["event"] for e in events],["verified"])
        self.assertEqual(self.sequence(still_extra,fault="overflow",table_available=True)[-1]["source_minimum"],3)

    def test_partial_cloud_confirmation_routes_only_matching_block(self):
        self.sequence(inventory({},{}))
        frame=inventory({},None)
        frame["mint"]["minimum"]={"red":1}
        plan=self.look(frame,fault="reviewed_wrong_color",bowl="mint",color="red")
        self.assertEqual(plan["destination"],"yellow")
        self.assertTrue(self.r.active)
        self.sequence(inventory({"red":1},None))
        self.assertTrue(self.r.active)
        covered_baseline = self.sequence(inventory({"red":1},{}))
        self.assertEqual(covered_baseline[0]["reason"],"source_was_only_a_lower_bound")
        self.assertTrue(self.r.active)
        self.assertEqual(self.sequence(inventory({"red":1},{}),transfer_witness=True)[-1]["event"],"verified")

    def test_hidden_stack_can_only_advance_with_observed_single_block_transfer(self):
        self.sequence(inventory({},{}))
        frame=inventory({},None)
        frame["mint"]["minimum"]={"red":1}
        self.look(frame,fault="reviewed_wrong_color",bowl="mint",color="red")
        after=inventory({"red":1},{"red":1})
        self.assertEqual(self.sequence(after)[0]["reason"],"source_was_only_a_lower_bound")
        self.assertEqual(self.sequence(after,transfer_witness=True)[-1]["event"],"verified")

    def test_new_overflow_warns_once_during_an_unverified_plan(self):
        self.sequence(inventory({},{"red":1}),fault="wrong_color")
        extra=inventory({"red":3},{"red":1})
        events=self.sequence(extra,frames=8,fault="overflow")
        self.assertEqual([(e["event"],e["source"],e["minimum"]) for e in events],
                         [("additional_fault","yellow",3)])
        self.assertTrue(self.r.active)
        self.assertEqual(self.r.plan["source"],"mint")

    def test_transient_or_generic_unconfirmed_block_is_not_selected(self):
        self.sequence(inventory({},{}))
        events=self.sequence(inventory({},{"red":1}),fault=None)
        self.assertFalse(events)
        self.look(inventory({},{"red":1}),fault="reviewed_wrong_color",bowl="mint",color="blue")
        self.assertFalse(self.sequence(inventory({},{"red":1}),table_available=True))
        self.assertEqual(self.sequence(inventory({},{}))[-1]["event"],"cleared")

    def test_stale_or_repeated_images_cannot_verify(self):
        self.sequence(inventory({"blue":1},{}),fault="wrong_color")
        newer=inventory({},{"blue":1})
        self.look(newer)
        self.assertIsNone(self.r.update(self.t,newer))
        self.t+=4
        self.assertIsNone(self.look(newer))
        self.assertTrue(self.r.active)
        self.assertEqual(self.sequence(newer,frames=2)[-1]["event"],"verified")

    def test_no_scope_leak_and_operator_stop_or_timeout_is_final(self):
        for c in (1,2,3,5):
            with self.assertRaises(ValueError):
                DeliveryRecovery(c)
        for reason in ("operator_stop","timeout"):
            self.r=DeliveryRecovery(4)
            self.sequence(inventory({},{"red":1}),fault="wrong_color")
            self.assertIn(self.r.stop(reason)["event"],("stopped","timeout"))
            self.assertFalse(self.r.active)
            self.assertFalse(self.sequence(inventory({},{"red":1}),fault="wrong_color"))
            self.assertIsNone(self.r.stop(reason))


if __name__=="__main__":
    unittest.main()
