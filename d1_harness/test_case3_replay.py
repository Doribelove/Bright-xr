import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rsi_vision import Bowl, Inventory


spec = importlib.util.spec_from_file_location("d1_replay_cli", Path(__file__).with_name("__main__.py"))
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def frame(red, blue):
    yellow = Bowl((.3,.5), .06, 1, ("red",)*red, False)
    mint = Bowl((.6,.5), .06, 1, ("blue",)*blue, False)
    return Inventory(yellow, mint, 0)


class Case3Replay(unittest.TestCase):
    def test_synchronized_triplet_contains_each_camera_image(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            records = []
            for index, stream in enumerate(("head","left","right")):
                filename = stream+".jpg"
                (run/filename).write_bytes(stream.encode())
                records.append({"stream":stream, "sourceFresh":True, "file":filename,
                                "sourceStamp":{"sec":1000,"nanosec":10_000_000*index},
                                "sourceAgeMs":50})
            (run/"samples.jsonl").write_text("\n".join(map(json.dumps,records)),encoding="utf8")
            samples = list(cli.case3_triplets(run))
            self.assertEqual(len(samples),1)
            self.assertEqual(samples[0][1],(b"head",b"left",b"right"))

    def test_active_synchronized_sampling_keeps_intermediate_wrist_frames(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            (run/"camera.jpg").write_bytes(b"image")
            for state, expected in ((0,2), (3,3)):
                with self.subTest(state=state):
                    records = [{"stream":"inference", "state":state,
                                "rxUtc":"1970-01-01T00:16:40+00:00"}]
                    for ms in (0, 160, 320):
                        for index, lane in enumerate(("head","left","right")):
                            records.append({"stream":lane, "sourceFresh":True, "sourceAgeMs":50,
                                            "file":"camera.jpg", "sourceStamp":{"sec":1000,
                                            "nanosec":(ms+5*index)*1_000_000}})
                    (run/"samples.jsonl").write_text("\n".join(map(json.dumps,records)),encoding="utf8")
                    self.assertEqual(len(list(cli.case3_triplets(run))), expected)

    def run_views(self, views, state, idle_at=None):
        def frames():
            for i, view in enumerate(views):
                idle = idle_at is not None and i >= idle_at
                current = state if i == 0 else (0 if idle else 3)
                yield i/4, (view,), current, idle
        with patch("rsi_vision.inspect_front", side_effect=lambda image, **kwargs: image):
            return cli.replay_case3(frames(), Path("trial"), True, initial_state=state)

    def test_partial_inventory_keeps_one_session_until_two_red_one_blue(self):
        views = [frame(0,0)]*4 + [frame(2,0)]*12 + [frame(2,1)]*16
        result = self.run_views(views, 0, idle_at=24)
        self.assertEqual([e["event"] for e in result["events"]],
                         ["complete_candidate", "complete"])
        self.assertEqual(result["partial_inventory"]["2,0"]["action"], "continue")
        self.assertGreaterEqual(result["events"][1]["time_s"],7.)
        self.assertIsNotNone(result["inventory_stop_candidate_s"])

    def test_blue_first_is_partial_and_final_review_requires_idle(self):
        views = [frame(0,0)]*4 + [frame(0,1)]*8 + [frame(2,1)]*16
        result = self.run_views(views, 0)
        self.assertEqual(result["partial_inventory"]["0,1"]["action"], "continue")
        self.assertEqual(result["outcome"], "await_final_recheck")

    def test_partial_recording_cannot_become_a_full_success(self):
        result = self.run_views([frame(2,1)]*8 + [frame(0,0)]*8 + [frame(2,2)]*8, 3)
        self.assertIsNone(result["start_s"])
        self.assertIsNone(result["inventory_stop_candidate_s"])
        self.assertEqual(result["outcome"], "deviation_without_start")
        self.assertIn("overflow", result["unanchored_evidence"])

    def test_idle_counts_do_not_trigger_a_robot_motion_decision(self):
        def frames():
            for i in range(32):
                inventory = frame(2,2) if 4 <= i < 16 else frame(0,0)
                yield i/4, (inventory,), 0 if i < 16 else 3, i < 16

        with patch("rsi_vision.inspect_front", side_effect=lambda image, **kwargs: image):
            result = cli.replay_case3(frames(), Path("trial"), True, initial_state=0)
        self.assertEqual(result["events"], [])
        self.assertEqual(result["unanchored_evidence"], {})
        self.assertEqual(result["outcome"], "incomplete")

    def test_confirmed_excess_ends_replay_before_later_target(self):
        result = self.run_views([frame(0,0)]*4 + [frame(2,2)]*8 + [frame(2,1)]*8, 0)
        self.assertEqual(result["outcome"], "overflow")
        self.assertEqual([e["event"] for e in result["events"]], ["overflow"])
        self.assertIn("scene",result["events"][0])
        self.assertIsNone(result["inventory_stop_candidate_s"])

    def test_new_red_grasp_after_quota_keeps_each_camera_evidence(self):
        import numpy as np
        right = np.zeros((2,2),np.uint8)
        left = {color: np.full((2,2),code,np.uint8)
                for code,color in enumerate((None,"empty","red"))}

        def frames():
            for i in range(18):
                inventory = frame(2 if i >= 4 else 0, 0)
                grip = "red" if i >= 12 else "empty"
                yield i*.25, (inventory,left[grip],right), int(i>0)*3, False

        with patch("rsi_vision.inspect_front",side_effect=lambda image,**kw:image), \
             patch("case3_wrist_bowls.wrist_counts", return_value={}), \
             patch("case3_wrist.read_grasp", side_effect=lambda img:(None,"empty","red")[img[0,0]]):
            result = cli.replay_case3(frames(),Path("trial"),True,initial_state=0)
        self.assertEqual(result["outcome"],"extra_pick_red")
        alert = result["events"][-1]
        self.assertEqual(alert["scene"]["yellow"]["views"]["head"]["minimum"],{"red":2})
        self.assertEqual(alert["grippers"],{"left":"red","right":None})

    def test_wrong_destination_ends_replay_with_held_cube_approach_evidence(self):
        import numpy as np
        from case3_placement import Placement

        # Distance is measured in apparent bowl radii; approach also enlarges the bowl.
        approach = [(1.65,.23), (1.14,.26), (.95,.30), (.80,.34)]
        for color,bowl in (("blue","yellow"),("red","mint")):
            with self.subTest(color=color):
                def frames():
                    for i in range(10):
                        step = i-3
                        left = np.full((2,2), step+1 if 0 <= step < len(approach) else 0, np.uint8)
                        yield i*.25, (frame(0,0),left,np.zeros_like(left)), int(i>=2)*3, i<2

                def reading(image):
                    code = int(image[0,0])
                    return Placement(color,bowl,*approach[code-1]) if code else None

                with patch("rsi_vision.inspect_front",side_effect=lambda image,**kw:image), \
                     patch("case3_wrist_bowls.wrist_counts",return_value={}), \
                     patch("case3_wrist.read_grasp",return_value=color), \
                     patch("case3_placement.placement_reading",side_effect=reading):
                    result = cli.replay_case3(frames(),Path("trial"),True,initial_state=0)
                self.assertEqual(result["outcome"], "wrong_destination_"+color)
                alert, = result["events"]
                self.assertEqual(alert["placement"]["left"]["bowl"],bowl)
                self.assertEqual(alert["approach"]["hand"],"left")
                self.assertEqual(alert["approach"]["cube"],color)
                self.assertIsNone(result["inventory_stop_candidate_s"])
