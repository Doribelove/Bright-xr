import unittest
from pathlib import Path
from unittest.mock import patch

from case3_counts import Case3Scene, Reading
import dual_replay as replay


class DualReplayEvaluation(unittest.TestCase):
    def test_unknown_never_turns_into_a_zero_or_an_exact_count(self):
        scene = Case3Scene({"head":{"mint":Reading({"red":1},False)}},{})
        checks = replay.evaluate({"mint.red.present":True,"mint.red":1,"mint.blue":0},scene=scene)
        self.assertEqual(replay.summarize([checks]),
                         {"labelled":3,"correct":1,"wrong":0,"unknown":2,"correct_over_all":.333})

    def test_second_group_is_newer_than_the_first_answer(self):
        cams = replay.CAMERAS
        colors = dict.fromkeys(("red","blue","green","orange"),0)
        obs = {"left_grip":"empty","right_grip":"empty","yellow":colors,"mint":dict(colors,red=1)}
        stamps = [100.90,101.05,101.2,101.6]
        def group(t):
            return tuple((t+i/100,{"file":c}) for i,c in enumerate(cams))
        frames = [(t+.7,3,group(t)) for t in stamps]
        def picker(_,when):
            t=replay.datetime.fromisoformat(when).timestamp()
            return [(Path(c),t+i/100) for i,c in enumerate(cams)]
        def caller(case,folder,at,send):
            return {"observation":obs,"latency_s":.01}
        with patch.object(replay,"pick_frames",side_effect=picker):
            response=replay.followup(4,Path("."),frames,101.05,{("mint","red")},dict.fromkeys(cams,101.9),caller,100.18)
        self.assertTrue(all(replay.datetime.fromisoformat(s).timestamp()>101.05 for s in response["source_times"]))
        self.assertEqual(response["repeated_visual_claims"],[["mint","red"]])

    def test_unreadable_or_still_held_color_does_not_schedule_confirmation(self):
        colors = dict.fromkeys(("red","blue","green","orange"),0)
        obs = {"left_grip":"red","right_grip":"mint_bowl","yellow":dict(colors),"mint":dict(colors)}
        obs["mint"]["red"] = 1
        self.assertEqual(replay.claimed_faults(obs),set())
        obs["left_grip"] = "unknown"
        self.assertEqual(replay.claimed_faults(obs),set())
