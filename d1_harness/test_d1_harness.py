import json
import io
from pathlib import Path
import signal
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
import cv2
import numpy as np

import field
from rsi_vision import Bowl, Inventory, inspect_front
from work_order import CASES, Case2Start, Case3Gate, Stable, grade, inventory, protected_match, protected_start, steps


def scene(red=0, blue=0, loose=(), suspect=False):
    yellow = Bowl((.24,.30),.05,.96,("red",)*red,suspect)
    mint = Bowl((.78,.30),.05,.96,("blue",)*blue,False)
    return Inventory(yellow,mint,sum(c=="red" for c,_ in loose),loose)


class Orders(unittest.TestCase):
    def test_source(self):
        path=Path(__file__).resolve().parents[1]/"bright-xr-harness-records-328d325/instructions/official_a.json"
        self.assertEqual(CASES,json.loads(path.read_text("utf-8-sig"))["D1"])
        for case in range(1,7):
            entry=CASES[str(case)]
            self.assertEqual(sum(entry["scores_dict"].values()),10)
            self.assertEqual(entry["timeout"],480)
            self.assertEqual(steps(case)[-1].deliver, case>=4)

    def test_interference(self):
        a,b,c=steps(5)
        self.assertEqual((a.target,b.initial,b.target,c.initial),((2,0),(1,0),(2,1),(2,1)))
        self.assertIn("裁判",b.instruction)
        self.assertTrue(all("橙色" in s.instruction for s in steps(6)))

    def test_grade(self):
        self.assertEqual(grade(3,["5","2.5"])["total"],7.5)
        self.assertEqual(grade(3,["7.5","0"])["items"],{"三块放对（各 2.5）":7.5,"没有多放":0})
        self.assertIsNone(grade(1,["?","6"])["total"])
        with self.assertRaises(ValueError): grade(4,["2.5","3","1"])
        with self.assertRaises(ValueError): grade(1,["4"])

    def test_inventory(self):
        self.assertEqual(inventory(scene(1),True),((1,0),None))
        self.assertIsNone(inventory(scene(suspect=True),False)[0])
        b = Bowl((0,0),.1,.95,("orange",),False)
        self.assertEqual(inventory(Inventory(b,None,0),True)[1],"碗中出现错误颜色")

    def test_case3_checks_visible_bowl_while_other_is_hidden(self):
        for cubes,reason in [(("red",),"碗中出现错误颜色"),(("blue","blue"),"库存超量"),
                             (("blue",),"碗沿遮挡或颜色不确定")]:
            mint=Bowl((.78,.30),.05,.96,cubes,False)
            self.assertEqual(inventory(Inventory(None,mint,0),False,(2,1)),(None,reason))

    def test_two_bowl_order_under_low_mint_saturation(self):
        hsv = np.full((360,640,3), (0,0,200), dtype=np.uint8)
        cv2.ellipse(hsv,(240,180),(44,38),0,0,360,(27,150,215),-1)
        cv2.ellipse(hsv,(375,180),(42,35),0,0,360,(72,12,175),-1)
        def reading():
            return inventory(inspect_front(cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR)),False)
        self.assertEqual(reading(),((0,0),None))
        cv2.rectangle(hsv,(368,173),(381,186),(110,220,180),-1)
        self.assertEqual(reading(),((0,1),None))
        cv2.rectangle(hsv,(368,173),(381,186),(0,220,180),-1)
        self.assertEqual(reading(),(None,"碗中出现错误颜色"))

    def test_case3_counts_enclosed_blocks_without_ignoring_unknown_occlusion(self):
        hsv = np.full((360,640,3), (0,0,200), dtype=np.uint8)
        cv2.ellipse(hsv,(240,180),(34,31),0,0,360,(27,150,215),-1)
        cv2.ellipse(hsv,(375,180),(36,32),0,0,360,(72,12,175),-1)
        def reading():
            return inventory(inspect_front(cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR),occupied_bowls=True),False)
        for x in (221,242):
            cv2.rectangle(hsv,(x,169),(x+16,189),(0,200,170),-1)
        self.assertEqual(reading(),((2,0),None))
        # A thin touching edge should yield the same two well-separated cores.
        cv2.line(hsv,(237,179),(242,179),(0,200,170),1)
        self.assertEqual(reading(),((2,0),None))
        cv2.rectangle(hsv,(367,171),(383,188),(110,220,180),-1)
        self.assertEqual(reading(),((2,1),None))
        cv2.rectangle(hsv,(367,171),(383,188),(0,220,180),-1)
        self.assertEqual(reading(),(None,"碗中出现错误颜色"))
        cv2.rectangle(hsv,(220,167),(260,190),(0,0,30),-1)
        self.assertIsNone(reading()[0])

    def test_protect_original_rightmost(self):
        loose=(("red",(.3,.7)),("red",(.5,.7)),("red",(.7,.7)),("green",(.4,.8)),
               ("blue",(.5,.8)),("blue",(.6,.8)))
        ref=protected_start(scene(loose=loose))
        self.assertIsNotNone(ref)
        self.assertTrue(protected_match(ref,scene(1,loose=loose[:2]+loose[3:])))
        self.assertFalse(protected_match(ref,scene(1,loose=loose[1:])))
        self.assertFalse(protected_match(ref,scene(1,loose=loose[:2]+loose[4:])))

    def test_duration_and_occlusion(self):
        s=Stable()
        for t in (1,1,1.4,1.8):
            self.assertFalse(s.update(t,((0,0),),True))
        self.assertTrue(s.update(2.1,((.005,0),),True))
        self.assertFalse(s.update(2.3,(),False))
        self.assertFalse(s.update(2.5,((0,0),),True))
        self.assertFalse(s.update(3.3,((0,0),),True))
        self.assertFalse(s.update(3.6,((.1,0),),True))

    def test_case2_extra_same_colour_is_protected_and_target_is_rightmost(self):
        loose=(("red",(.37,.56)), ("red",(.36,.68)), ("red",(.46,.59)),
               ("green",(.44,.71)), ("blue",(.31,.64)), ("blue",(.38,.72)), ("blue",(.31,.76)))
        gate=Case2Start()
        for t in (1.,1.25,1.5):
            gate.update(scene(loose=loose),t)
        self.assertEqual(len(gate.reference),6)
        remaining = loose[:2] + loose[3:]
        self.assertTrue(protected_match(gate.reference,scene(1,loose=remaining)))
        self.assertFalse(protected_match(gate.reference,scene(1,loose=loose[1:])))
        self.assertFalse(protected_match(gate.reference,scene(1,loose=remaining[:-1]+(("blue",(.8,.8)),))))
        gate.update(scene(loose=loose[:-1]),1.75)
        self.assertIsNone(gate.reference)

    def test_case2_rejects_ties_occlusion_and_repeated_frames(self):
        loose=(("red",(.36,.56)),("red",(.46,.59)),("orange",(.4,.72)))
        gate=Case2Start()
        for t in (1.,1.,1.,1.25):
            gate.update(scene(loose=loose),t)
        self.assertIsNone(gate.reference)
        for t in (1.5,1.75,2):
            gate.update(scene(loose=loose+(("red",(.465,.72)),)),t)
        self.assertIsNone(gate.reference)
        for t in (3.,3.25,3.5):
            gate.update(scene(loose=loose),t)
        self.assertIsNotNone(gate.reference)
        gate.update(scene(loose=loose,suspect=True),3.75)
        self.assertIsNone(gate.reference)

    def test_source_clock(self):
        def lanes(a,b,c):
            return {k:[(t,b"x")] for k,t in zip(field.TOPICS,(a,b,c))}
        self.assertIsNotNone(field.triplet(lanes(99.9,99.92,99.94),100,0))
        for sample in (lanes(1,1,1),lanes(99.1,99.15,99.2),lanes(101,101,101)):
            self.assertIsNone(field.triplet(sample,100,0))
        self.assertIsNone(field.triplet(lanes(99,99,99),100,99))

    def test_client_and_owned_stop(self):
        argv=field.command(steps(1)[0],"test-only")
        self.assertEqual(argv[argv.index("--instruction")+1],"把红积木放进黄碗。")
        self.assertEqual(argv[argv.index("--infer-type")+1],"sync")
        self.assertFalse(any(json.loads(argv[argv.index("--return-body")+1]).values()))
        child=Mock(pid=456)
        child.poll.side_effect=[None,None,0]
        feed=Mock()
        feed.idle.return_value=True
        with patch.object(field.os,"killpg",create=True) as stop:
            self.assertTrue(field.halt(child,feed,Mock()))
            stop.assert_called_once_with(456,signal.SIGINT)
        self.assertGreater(feed.idle.call_args.args[0],0)

    def test_unconfirmed_stop(self):
        child=Mock()
        child.poll.return_value=1
        with patch.object(field.time,"monotonic",side_effect=[1,14]):
            self.assertFalse(field.halt(child,Mock(),Mock()))

    def test_idle_needs_separated_samples_after_child_exit(self):
        feed=object.__new__(field.Feed)
        feed.states=[(8.7,0),(9.0,3),(9.3,0),(9.31,0)]
        with patch.object(field.time,"monotonic",return_value=10):
            self.assertFalse(feed.idle(9))
            feed.states.append((9.6,0))
            self.assertTrue(feed.idle(9))
            self.assertFalse(feed.idle(9.5))

    def exercise(self, mode):
        times=iter(range(180))
        clock=SimpleNamespace(t=100.0)
        def tick():
            clock.t=100+next(times)*.25
        feed=MagicMock()
        feed.pump.side_effect=tick
        feed.idle.return_value=True
        child=Mock(stdout=io.BytesIO())
        child.poll.return_value=None
        scheduled={100:"start",100.25:"start"}
        stream=Mock()
        def read():
            return scheduled.pop(clock.t)+"\n"
        stream.readline.side_effect=read
        feed.state.side_effect=lambda:3 if mode!="stale_status" else None
        def new_group(*args):
            if mode=="no_frames" and clock.t>100.4: return None
            return [(clock.t,b"image")]*3
        def frames(*args,**kwargs):
            return scene(red=int(clock.t>=101),loose=(("red",(.4,.6)),))
        journal=MagicMock()
        with patch.object(field.time,"time",side_effect=lambda:clock.t), \
             patch.object(field.time,"monotonic",side_effect=lambda:clock.t), \
             patch.object(field.sys,"stdin",stream), \
             patch.object(field.select,"select",side_effect=lambda *a:([stream] if clock.t in scheduled else [],[],[])), \
             patch.object(field,"inspect_front",side_effect=frames), patch.object(field,"triplet",side_effect=new_group), \
             patch.object(field.subprocess,"Popen",return_value=child) as launch, \
             patch.object(field,"halt",return_value=True) as stop:
            field.supervise(1,"test-only",feed,journal)
            self.assertEqual(launch.call_count,1)
            self.assertEqual(stop.call_count,1)
            self.assertTrue(launch.call_args.kwargs["start_new_session"])
        return [c.args[0] for c in journal.event.call_args_list]

    def test_control_loop_ends_on_inventory(self):
        self.assertIn("目标库存触发停机，比赛分项留待复核",self.exercise("normal"))

    def test_control_loop_ends_on_missing_views_and_status(self):
        self.assertIn("超过 2 秒未取得新鲜同步三视图，停止本段",self.exercise("no_frames"))
        self.assertTrue(any("推理状态回报超过 2 秒" in s for s in self.exercise("stale_status")))

    def field_trial(self, reading, commands, *, case=3, fresh_until=40, idle_after_stop=True, left_image=None,recover=False):
        # All times are seconds from the first image. Record every launch and halt.
        clock = SimpleNamespace(elapsed=0.0, running=False)
        starts, stops, events = [], [], []
        def pump():
            clock.elapsed += .25
            if clock.elapsed > 40:
                self.fail(f"Case {case} did not finish: {events[-4:]}")
        def now():
            return 1000 + clock.elapsed
        def launch(argv, **kwargs):
            self.assertFalse(clock.running)
            self.assertTrue(kwargs["start_new_session"])
            starts.append((clock.elapsed, argv[argv.index("--instruction") + 1]))
            clock.running = True
            child = Mock(stdout=io.BytesIO())
            child.poll.return_value = None
            return child
        def halt(*args):
            self.assertTrue(clock.running)
            clock.running = False
            stops.append(clock.elapsed)
            return True
        feed, journal, stdin = Mock(), Mock(), Mock()
        feed.pump.side_effect = pump
        feed.idle.side_effect = lambda *a: not clock.running and (not stops or idle_after_stop)
        feed.state.side_effect = lambda: 3 if clock.running else 0
        journal.event.side_effect = lambda msg, **meta: events.append((clock.elapsed, msg))
        stdin.readline.side_effect = lambda: commands.pop(clock.elapsed) + "\n"
        # Keep wrist decoding on the live path even when only the head is stubbed.
        encoded, blank = cv2.imencode(".jpg", np.full((72,128,3),180,dtype=np.uint8))
        self.assertTrue(encoded)
        blank_jpeg = blank.tobytes()
        def group(*args):
            if clock.elapsed > fresh_until:
                return None
            left = left_image(clock.elapsed) if left_image else blank_jpeg
            return [(now(), image) for image in (blank_jpeg, left, blank_jpeg)]
        with patch.object(field.time, "time", side_effect=now), \
             patch.object(field.time, "monotonic", side_effect=now), \
             patch.object(field.sys, "stdin", stdin), \
             patch.object(field.select, "select", side_effect=lambda *a: ([stdin] if clock.elapsed in commands else [],[],[])), \
             patch.object(field, "inspect_front", side_effect=lambda *a, **k: reading(clock.elapsed, stops)), \
             patch.object(field, "triplet", side_effect=group), \
             patch.object(field.subprocess, "Popen", side_effect=launch), patch.object(field, "halt", side_effect=halt):
            field.supervise(case, "test-only", feed, journal,recover=recover)
        return starts, stops, events

    def test_case4_keeps_one_session_until_bowl_is_placed_then_checks_fresh_frames(self):
        def reading(t, stops):
            if t < 1:
                return scene()
            if t < 3:
                return scene(2)
            if stops and t < 8:
                return Inventory(scene(2).yellow, None, 0)
            return scene(2,1)
        starts, stops, events = self.field_trial(reading, {.5:"start", 7:"placed"}, case=4)
        self.assertEqual(starts, [(.5, CASES["4"]["instruction"])])
        self.assertEqual(stops, [7])
        self.assertFalse(any("start 2" in message for _,message in events))
        self.assertTrue(any(t >= 9 and "连续稳定至少 1 秒" in message for t,message in events))

    def test_case4_corrects_a_misplaced_red_and_checks_for_excess_blue_without_relaunch(self):
        def reading(t,stops):
            if t<1:
                return scene()
            if t<5:
                return Inventory(scene(1).yellow,Bowl((.78,.30),.05,.96,("red",),False),0)
            return scene(2,1 if t<9 or t>=13 else 2)
        starts,stops,events = self.field_trial(reading,{.5:"start",16:"stop"},case=4,recover=True)
        self.assertEqual(len(starts),1)
        self.assertTrue(starts[0][1].startswith(CASES["4"]["instruction"]))
        self.assertIn("停止补蓝",starts[0][1])
        self.assertEqual(stops,[16])
        self.assertTrue(any("从薄荷绿碗取出一块红色" in m for _,m in events))
        self.assertTrue(any("已验证单块纠正" in m for _,m in events))
        self.assertTrue(any("薄荷绿碗蓝块已确认超量" in m for _,m in events))

    def test_dual_confirmed_wrong_color_is_recorded_and_stops_only_this_session(self):
        from dual_review import _witness
        for case,color,hue in ((4,"red",1),(6,"orange",15)):
            with self.subTest(case=case):
                def wrist(t):
                    hsv = np.full((144,192,3),(0,0,145+int(t*8)%40),dtype=np.uint8)
                    cv2.rectangle(hsv,(80,55),(100,76),(hue,220,205),-1)
                    ok,jpeg = cv2.imencode(".jpg",cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR))
                    self.assertTrue(ok)
                    return jpeg.tobytes()
                def reading(t, stops):
                    table = (("orange",(.05,.8)),)
                    return scene(loose=table) if t < 1 else Inventory(scene().yellow,None,0,table)
                client = Mock(case=case,session="trial")
                def replies():
                    if client.offer.call_count != 12:
                        return []
                    stamps = tuple(t for t,_ in client.offer.call_args.args[0])
                    now = stamps[0]
                    previous = client.offer.call_args_list[-2].args[0]
                    witness = _witness(tuple(jpeg for _,jpeg in previous),None,color)
                    self.assertTrue(witness[1])
                    return [{"event":"confirmed","case":case,"session":"trial","bowl":"mint","color":color,
                             "minimum":1,"source_stamps":[t-.25 for t in stamps],
                             "first_source_stamps":[t-1.75 for t in stamps],"first_returned_at":now-1.3,
                             "returned_at":now-.05,"expires_at":now+.9,
                             "local_guard":{"minimum":{},"exact":False,"center":None},"witness":witness}]
                client.drain.side_effect = replies
                with patch.dict(field.os.environ,{"BRIGHT_D1_REVIEW_URL":"test"}), \
                     patch.object(field,"DualClient",return_value=client):
                    starts,stops,events = self.field_trial(reading,{.5:"start"},case=case,left_image=wrist)
                self.assertEqual(starts,[(.5,CASES[str(case)]["instruction"])])
                self.assertEqual(len(stops),1)
                self.assertTrue(any("已修正库存下限" in msg for _,msg in events))
                client.close.assert_called_once()

    def test_case3_one_official_instruction_continues_after_two_red(self):
        order, = steps(3)
        self.assertEqual((order.initial, order.target), ((0,0),(2,1)))
        self.assertEqual(order.instruction, CASES["3"]["instruction"])
        def reading(t, stops):
            if t < 1: return scene()
            if t < 4: return scene(2)
            if t < 14: return Inventory(scene(2).yellow, None, 0)
            if t < 14.5: return scene(2,1)  # Brief candidate during placement.
            if t < 15: return scene(2)
            return scene(2,1)
        with patch("builtins.print") as console:
            starts, stops, events = self.field_trial(reading, {.5:"start"})
        self.assertEqual(starts, [(.5, CASES["3"]["instruction"])])
        self.assertEqual(len(stops), 1)
        self.assertGreaterEqual(stops[0], 16)
        self.assertTrue(any(t >= stops[0]+1 and "无额外积木" in e for t,e in events))
        self.assertFalse(any("start 2" in str(message) for message in console.call_args_list))
        self.assertFalse(any("start 2" in e for _,e in events))

    def test_case3_blue_first_uses_the_same_session(self):
        def reading(t, stops):
            if t < 1: return scene()
            if t < 4: return scene(0,1)
            if t < 7: return scene(1,1)
            return scene(2,1)
        starts, stops, events = self.field_trial(reading, {.5:"start"})
        self.assertEqual(starts, [(.5, CASES["3"]["instruction"])])
        self.assertEqual(len(stops), 1)
        self.assertGreaterEqual(stops[0], 8)
        self.assertTrue(any(t >= stops[0]+1 and "无额外积木" in e for t,e in events))

    def test_case3_ends_owned_client_on_third_red_in_left_gripper(self):
        from test_case3_wrist import wrist
        opened = cv2.imencode(".jpg", wrist(72))[1].tobytes()
        holding_red = cv2.imencode(".jpg", wrist(34,(1,160,131)))[1].tobytes()
        def reading(t, stops):
            return scene(red=2 if t >= 1 else 0)
        starts, stops, events = self.field_trial(reading, {.5:"start"},
            left_image=lambda t: opened if t < 3 else holding_red)
        self.assertEqual(starts, [(.5, CASES["3"]["instruction"])])
        self.assertEqual(len(stops), 1)
        self.assertGreaterEqual(stops[0], 3.5)
        self.assertLess(stops[0], 4)
        self.assertIn("再次夹取红块",events[-1][1])
        self.assertFalse(any("无额外积木" in text for _,text in events))

    def test_case3_stops_once_before_release_on_wrong_destination(self):
        run = Path(__file__).parent / "runs/local-observation-20261128190914-VcaEFL"
        names = ("left-1795864377264-1112.jpg","left-1795864377664-1114.jpg",
                 "left-1795864378065-1116.jpg","left-1795864378465-1118.jpg")
        if not all((run/n).is_file() for n in names):
            self.skipTest("425 recording unavailable")
        frames = [(run/n).read_bytes() for n in names]
        blank = cv2.imencode(".jpg",np.full((240,320,3),180,dtype=np.uint8))[1].tobytes()
        def image(t):
            return frames[min(3,int((t-2)*4))] if 2 <= t < 3 else blank
        def reading(t, stops):
            return scene(int(t >= 1))
        starts, stops, events = self.field_trial(reading,{.5:"start"},left_image=image)
        self.assertEqual(starts,[(.5,CASES["3"]["instruction"])])
        self.assertEqual(stops,[2.5])
        self.assertIn("蓝块接近黄碗",events[-1][1])
        self.assertFalse(any("确认错色" in text or "无额外积木" in text for _,text in events))

    def test_case3_does_not_accept_extra_cube_or_unverified_idle_after_halt(self):
        for idle, post_stop, expected in [(True,scene(2,2),"确认超量"),
                                          (False,scene(2,1),"停后复核未能确认"),
                                          (True,Inventory(None,None,0),"停后复核未能确认")]:
            with self.subTest(idle=idle, post_stop=post_stop):
                def reading(t, stops):
                    if stops:
                        return post_stop
                    return scene(2,1) if t >= 1 else scene()
                starts, stops, events = self.field_trial(reading, {.5:"start"}, idle_after_stop=idle)
                self.assertEqual((len(starts),len(stops)), (1,1))
                self.assertIn(expected,events[-1][1])
                self.assertFalse(any("无额外积木" in e for _,e in events))

    def test_case3_wrong_colour_and_extra_visible_while_other_bowl_occluded(self):
        for cubes, label in [(("green",),"确认错色"), (("blue","blue"),"确认超量")]:
            with self.subTest(cubes=cubes):
                mint = Bowl((.78,.30),.05,.96,cubes,False)
                def reading(t, stops):
                    return scene() if t < 1 else Inventory(None, mint, 0)
                starts, stops, events = self.field_trial(reading, {.5:"start"})
                self.assertEqual(len(starts), 1)
                self.assertEqual(len(stops), 1)
                self.assertTrue(any(label in e for _,e in events))
                self.assertFalse(any("两红一蓝" in e for _,e in events))

    def test_case3_lost_frames_still_halts(self):
        _, stops, events = self.field_trial(lambda t,s: scene(), {.5:"start"}, fresh_until=1)
        self.assertEqual(len(stops), 1)
        self.assertTrue(any("未取得新鲜同步三视图" in e for _,e in events))

    def test_case3_gate_uses_distinct_frames_and_the_whole_order(self):
        gate = Case3Gate()
        for _ in range(10):
            self.assertIsNone(gate.update(10, scene(2,1)))
        for counts, expected in [((2,0),None), ((0,1),None), ((1,1),None),
                                 ((2,1),"complete"), ((3,0),"overflow")]:
            with self.subTest(counts=counts):
                gate = Case3Gate()
                outputs = [gate.update(20+n*.25, scene(*counts)) for n in range(9)]
                self.assertEqual(next((value for value in outputs if value is not None),None),expected)

    def test_case3_does_not_combine_alternating_partial_views_into_completion(self):
        gate = Case3Gate()
        partial = [Inventory(scene(2).yellow, None, 0), Inventory(None, scene(0,1).mint, 0)]
        for n in range(20):
            self.assertIsNone(gate.update(n*.25, partial[n % 2]))
        for n in range(20,24):
            self.assertIsNone(gate.update(n*.25, scene(2,1)))
        self.assertEqual(gate.update(6, scene(2,1)), "complete")

    def test_only_allowlisted_client_markers_leave_pipe(self):
        reader, markers=field.watch_client(io.BytesIO(
            b"model info: secret_data unauthorized\n"
            b"[infer-session] controller mode 1\n"
            b"[infer-session] ERROR: switch_controller_mode 1 failed\n"
            b"[infer-session] session failed\n"))
        reader.join(1)
        self.assertEqual(list(markers),["请求控制模式 1","控制模式 1 切换失败","官方 Client 报告会话失败"])

    def test_c5_waits_for_physical_intervention_and_operator_before_dispatch(self):
        clk=SimpleNamespace(t=500.)
        feed=Mock()
        def tick():
            clk.t+=.25
            if clk.t>516:
                self.fail("C5 sequence did not terminate")
        feed.pump.side_effect=tick
        feed.idle.return_value=True
        feed.state.return_value=3
        def image(*a,**k):
            if clk.t<501: return scene()
            if clk.t<504: return scene(2)
            if clk.t<506: return scene(1)
            return scene(2,1)
        commands={500.5:"start",503:"start",503.5:"start 2",505:"start 2",
                  508.75:"start 3",510:"placed"}
        stdin=Mock()
        stdin.readline.side_effect=lambda:commands.pop(clk.t)+"\n"
        child=Mock()
        child.poll.return_value=None
        starts=[]
        def launch(argv,**kwargs):
            starts.append((clk.t,argv[argv.index("--instruction")+1]))
            child.stdout=io.BytesIO()
            return child
        with patch.object(field.time,"time",side_effect=lambda:clk.t), \
             patch.object(field.time,"monotonic",side_effect=lambda:clk.t), \
             patch.object(field.sys,"stdin",stdin), \
             patch.object(field.select,"select",side_effect=lambda *a:([stdin] if clk.t in commands else [],[],[])), \
             patch.object(field,"triplet",side_effect=lambda *a:[(clk.t,b"x")]*3), \
             patch.object(field,"inspect_front",side_effect=image), \
             patch.object(field.subprocess,"Popen",side_effect=launch),patch.object(field,"halt",return_value=True) as stop:
            journal=MagicMock()
            field.supervise(5,"test-only",feed,journal)
        self.assertEqual(starts,[(t,s.instruction) for t,s in zip((500.5,505,508.75),steps(5))])
        self.assertEqual(stop.call_count,3)
        self.assertTrue(any("连续稳定至少 1 秒" in c.args[0] for c in journal.event.call_args_list))


if __name__=="__main__":
    unittest.main()
