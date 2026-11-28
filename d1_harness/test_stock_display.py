import unittest

from case3_counts import Case3Scene, Reading, StableStockDisplay


def frame(yellow, mint):
    bowls = {}
    for name, value in (("yellow", yellow), ("mint", mint)):
        if value is not None:
            bowls[name] = value if isinstance(value, Reading) else Reading(value, True)
    return Case3Scene({"head": bowls}, {})


class StockDisplayTest(unittest.TestCase):
    def setUp(self):
        self.stock = StableStockDisplay()

    def hold(self, start, yellow, mint):
        """Deliver five distinct frames spanning one second of source time."""
        scene = frame(yellow, mint)
        for offset in (0, .25, .5, .75, 1):
            self.stock.update(start + offset, scene)
        return self.stock.report(start + 1)

    def test_distinct_fresh_frames_span_one_second(self):
        scene = frame({"red": 2}, {})
        self.stock.update(100., scene)
        for _ in range(8):
            self.assertFalse(self.stock.update(100., scene))
        self.assertEqual(self.stock.report(100.)["yellow"]["state"], "pending")
        for stamp in (100.25, 100.5, 100.75):
            self.stock.update(stamp, scene)
            self.assertIsNone(self.stock.report(stamp)["yellow"]["counts"])
        self.assertTrue(self.stock.update(101., scene))
        red = self.stock.report(101.)["yellow"]
        self.assertEqual((red["state"], red["counts"], red["confirmed_source_s"]),
                         ("confirmed", {"red": 2}, 101.))
        self.assertEqual(self.stock.report(101.)["mint"]["counts"], {})
        self.assertFalse(self.stock.update(101.25, scene))
        self.assertEqual(self.stock.report(101.25)["yellow"]["confirmed_source_s"], 101.25)

    def test_unequal_visibility_updates_bowls_independently(self):
        snapshot = self.hold(10, {"red": 2}, None)
        self.assertEqual(snapshot["yellow"]["state"], "confirmed")
        self.assertEqual(snapshot["mint"]["state"], "obscured")
        snapshot = self.hold(11.25, None, {"blue": 1})
        self.assertEqual(snapshot["yellow"]["counts"], {"red": 2})
        self.assertEqual(snapshot["yellow"]["state"], "obscured")
        self.assertEqual(snapshot["yellow"]["confirmed_source_s"], 11.)
        self.assertEqual(snapshot["mint"]["state"], "confirmed")
        self.assertEqual(snapshot["mint"]["counts"], {"blue": 1})

    def test_one_wrong_frame_and_one_occluded_frame_do_not_overwrite(self):
        self.hold(100., {"red": 2}, {"blue": 1})
        self.assertTrue(self.stock.update(101.25, frame({"red": 3}, {"blue": 1})))
        yellow = self.stock.report(101.25)["yellow"]
        self.assertEqual((yellow["state"], yellow["counts"], yellow["visible_minimum"]),
                         ("changing", {"red": 2}, {"red": 3}))
        self.stock.update(101.5, frame(None, {"blue": 1}))
        yellow = self.stock.report(101.5)["yellow"]
        self.assertEqual((yellow["state"], yellow["counts"], yellow["confirmed_source_s"]),
                         ("obscured", {"red": 2}, 101.))
        self.assertEqual(self.hold(101.75, {"red":2}, {"blue":1})["yellow"]["counts"], {"red":2})

    def test_c5_referee_removal_and_replacement_update_the_stable_count(self):
        self.hold(20., {"red": 2}, {})
        for stamp in (21.25, 21.5, 21.75, 22.):
            self.stock.update(stamp, frame({"red": 1}, {}))
            self.assertEqual(self.stock.report(stamp)["yellow"]["counts"], {"red": 2})
        self.stock.update(22.25, frame({"red": 1}, {}))
        yellow = self.stock.report(22.25)["yellow"]
        self.assertEqual((yellow["state"], yellow["counts"]), ("confirmed", {"red": 1}))
        yellow = self.hold(22.5, {"red": 2}, {})["yellow"]
        self.assertEqual((yellow["state"], yellow["counts"]), ("confirmed", {"red": 2}))

    def test_lower_bound_never_becomes_an_exact_count(self):
        yellow = self.hold(10., Reading({"red": 2}, False), {})["yellow"]
        self.assertNotEqual(yellow["state"], "confirmed")
        self.assertIsNone(yellow["counts"])
        self.assertIsNone(yellow["confirmed_source_s"])
        self.assertEqual(yellow["visible_minimum"], {"red": 2})

    def test_occlusion_announcement_keeps_previous_count_and_recovers(self):
        self.hold(10., {"red":2}, {})
        self.stock.confirmed_changes()
        for t in (11.25, 11.50, 11.75, 12.):
            self.stock.update(t,frame(None,{}))
            self.assertEqual(self.stock.confirmed_changes(), [])
        self.stock.update(12.25,frame(None,{}))
        self.assertEqual(self.stock.confirmed_changes(), ["黄碗 总数待确认，上次确认2红"])
        self.stock.update(12.5,frame(None,{}))
        self.assertEqual(self.stock.confirmed_changes(), [])
        self.hold(12.75, {"red":1}, {})
        self.assertEqual(self.stock.confirmed_changes(), ["黄碗 1红"])

    def test_stale_report_keeps_last_confirmation_and_rejects_old_frames(self):
        self.hold(10., {"red": 2}, {})
        self.assertFalse(self.stock.update(10.5, frame({"red": 1}, {})))
        latest = self.stock.report(11.)["yellow"]
        self.assertEqual((latest["state"],latest["counts"]), ("confirmed", {"red":2}))
        stale = self.stock.report(13.01)["yellow"]
        self.assertEqual((stale["state"], stale["counts"], stale["confirmed_source_s"]),
                         ("stale", {"red": 2}, 11.))

    def test_confirmed_counts_include_wrong_colours_and_distractors(self):
        snapshot = self.hold(5., {"red": 2, "green": 1}, {"blue": 2, "orange": 1})
        self.assertEqual(snapshot["yellow"]["counts"], {"red": 2, "green": 1})
        self.assertEqual(snapshot["mint"]["counts"], {"blue": 2, "orange": 1})

    def test_gap_cannot_complete_a_pending_change(self):
        self.hold(10., {"red": 2}, {})
        removal = frame({"red": 1}, {})
        for stamp in (11.25, 11.5, 11.75):
            self.stock.update(stamp, removal)
        self.assertEqual(self.stock.report(14.)["yellow"]["state"], "stale")
        self.stock.update(14.25, removal)
        self.assertEqual(self.stock.report(14.25)["yellow"]["counts"], {"red": 2})
        self.assertEqual(self.hold(14.5, {"red": 1}, {})["yellow"]["counts"], {"red": 1})
