import hashlib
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
from work_order import CASES, Case2Start, Stable, grade, inventory, protected_match, protected_start, steps


def scene(red=0, blue=0, loose=(), suspect=False):
    yellow = Bowl((.24,.30),.05,.96,("red",)*red,suspect)
    mint = Bowl((.78,.30),.05,.96,("blue",)*blue,False)
    return Inventory(yellow,mint,sum(c=="red" for c,_ in loose),loose)


class Orders(unittest.TestCase):
    def test_source(self):
        canonical = json.dumps(CASES, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.assertEqual(hashlib.sha256(canonical).hexdigest(), "2fd4777a4f50e97c5a747f6007df6046094cfb9d3a6dd42d334da87dd6d99221")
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
        self.assertIsNone(grade(1,["?","6"])["total"])
        with self.assertRaises(ValueError): grade(4,["2.5","3","1"])
        with self.assertRaises(ValueError): grade(1,["4"])

    def test_inventory(self):
        self.assertEqual(inventory(scene(1),True),((1,0),None))
        self.assertIsNone(inventory(scene(suspect=True),False)[0])
        b = Bowl((0,0),.1,.95,("orange",),False)
        self.assertEqual(inventory(Inventory(b,None,0),True)[1],"碗中出现错误颜色")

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
        self.assertIn("三路断流或长时间看不清碗，停止本段",self.exercise("no_frames"))
        self.assertTrue(any("推理状态回报超过 2 秒" in s for s in self.exercise("stale_status")))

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
