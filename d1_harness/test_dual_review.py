import time
import unittest
from queue import Queue
import cv2
import numpy as np

from case3_counts import Case3Scene, Reading
from dual_review import DualReview, merged_inventory


def images(red_at=73):
    hsv=np.full((168,288,3),(0,0,200),np.uint8)
    if red_at is not None:
        cv2.rectangle(hsv,(red_at*2,72),(red_at*2+15,89),(1,220,200),-1)
    cv2.rectangle(hsv,(168,72),(184,88),(15,210,220),-1)
    ok,jpg=cv2.imencode(".jpg",cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR))
    assert ok
    return (jpg.tobytes(),)*3


def local(precise=False, red=0, blue=0):
    minimum = {c:n for c,n in (("red", red), ("blue", blue)) if n}
    return Case3Scene({"head":{"yellow":Reading({"red":2},True),
                               "mint":Reading(minimum,precise)}}, {})


def reply(bowl="mint", color="red", *, held="empty", quantity=1):
    counts = {"red":0,"blue":0,"green":0,"orange":0}
    result = {"yellow":dict(counts),"mint":dict(counts),"left_grip":held,"right_grip":"empty",
              "mint_in_box":"outside","mint_released":True,
              "evidence":{view:"Visible interior and jaw edges." for view in ("head","left","right")}}
    result[bowl][color] = quantity
    return result


class ReviewFixture:
    def __init__(self,test,case=4):
        self.test,self.now = test,1000.
        self.calls = Queue()
        self.replies = Queue()
        self.log=[]
        def observe(images):
            self.calls.put(images)
            result=self.replies.get(timeout=3)
            if isinstance(result,Exception):
                raise result
            return result
        self.engine = DualReview(case,"test-session",observe,clock=lambda:self.now)
        self.scene=local()
        self.images=images()
        self.centers={"mint":(.55,.5),"yellow":(.3,.6)}
        test.addCleanup(self.engine.close)

    def frame(self,t,age=.08):
        self.now=t
        self.stamps=(t-age,t-age+.01,t-age+.02)
        self.engine.offer(self.stamps,self.images,self.scene.report(),centers=self.centers)
        self.log.extend(self.engine.drain())

    def accept_request(self):
        self.test.assertEqual(self.calls.get(timeout=1),self.images)

    def respond(self,result,expected):
        self.replies.put(result)
        end=time.monotonic()+2
        while time.monotonic()<end:
            events=self.engine.drain()
            self.log.extend(events)
            for e in events:
                if e["event"]==expected:
                    return e
            time.sleep(.001)
        self.test.fail(f"missing {expected!r}: {self.log!r}")

    def check(self,res,scene=None,**kwargs):
        return merged_inventory(self.scene if scene is None else scene,res,4,"test-session",
                                kwargs.get("now",self.now),kwargs.get("stamps",self.stamps),
                                kwargs.get("centers",self.centers),images=kwargs.get("images",self.images))

    def first(self):
        self.frame(1000); self.accept_request()
        return self.respond(reply(),"pending")

    def confirm_start(self):
        self.first()
        self.frame(1001.15); self.accept_request()

    def confirm(self):
        self.confirm_start()
        return self.respond(reply(),"confirmed")


class DualReviewTests(unittest.TestCase):
    def test_two_groups_add_only_missing_lower_bound_and_preserve_other_bowl(self):
        x=ReviewFixture(self);event=x.confirm()
        scene=x.check(event)
        self.assertEqual(scene.bowls["mint"].lower,{"red":1})
        self.assertFalse(scene.bowls["mint"].exact)
        self.assertEqual(scene.bowls["yellow"],x.scene.bowls["yellow"])
        self.assertNotIn("bailian_recheck",x.scene.sources)
        self.assertIs(x.check(event,scene),scene)
        self.assertEqual(event["minimum"],1)
        self.assertEqual(event["latency_s"],0.)
        self.assertGreater(min(event["source_stamps"]),event["first_returned_at"])
        self.assertIn("result_age_s",event)

    def test_requires_images_captured_after_first_reply_not_before(self):
        x=ReviewFixture(self);x.frame(1000);x.accept_request()
        x.frame(1001);x.now=1001.3;x.respond(reply(),"pending")
        x.frame(1001.4,age=.20)
        self.assertFalse(any(e.get("phase")=="recheck" for e in x.log))
        x.frame(1001.5,age=.08);x.accept_request()
        x.respond(reply(),"confirmed")

    def test_no_overwrite_of_local_exact_or_existing_positive(self):
        for scene,event in ((local(precise=True),"local_conflict"),(local(red=1),"corroborated")):
            x=ReviewFixture(self);x.scene=scene;x.confirm_start()
            result=x.respond(reply(),event)
            self.assertIs(x.check(result),scene)

    def test_confirmed_event_requires_current_same_session_fresh_compatible_frame(self):
        x=ReviewFixture(self);c=x.confirm(); original=x.scene
        for change in ({"event":"pending"},{"session":"other"},{"case":6},{"minimum":True},
                       {"color":"blue"},{"source_stamps":[1,1,1]},{"first_returned_at":1001.2},
                       {"source_stamps":[1001,1001.2,1001]},{"expires_at":1050}):
            self.assertIs(x.check({**c,**change}),original)
        self.assertIs(x.check(c,now=x.now+2), original)
        self.assertIs(x.check(c,centers={"mint":(.65,.50),"yellow":(.3,.6)}),original)
        after=local(blue=1)
        self.assertIs(x.check(c,after),after)

    def test_changed_scene_with_return_to_same_signature_requires_new_request(self):
        x=ReviewFixture(self);x.first();x.centers["mint"]=(.69,.5);x.frame(1000.5)
        x.centers["mint"]=(.55,.5);x.frame(1001.15)
        self.assertFalse(any(e.get("phase")=="recheck" for e in x.log))
        self.assertIn("dismissed",[e["event"] for e in x.log])

    def test_unknown_inventory_cannot_hide_removal_or_occlusion_in_new_images(self):
        x=ReviewFixture(self);x.centers={};x.confirm_start()
        x.images=images(None)
        x.frame(1001.5)
        rejected=x.respond(reply(),"dismissed")
        self.assertEqual(rejected["reason"],"changed_or_unverifiable_images")
        x=ReviewFixture(self);x.centers={};event=x.confirm()
        self.assertIs(x.check(event,images=images(92)),x.scene)
        self.assertIs(x.check(event,images=images(None)),x.scene)
        self.assertIs(x.check(event,images=None),x.scene)

    def test_ambiguous_holding_or_different_image_reply_cannot_confirm(self):
        for changed in (reply(held="red"),reply(held="unknown"),reply(quantity=None),
                        reply("yellow","green"),reply(quantity=0)):
            x=ReviewFixture(self);x.confirm_start()
            x.respond(changed,"dismissed")

    def test_slow_response_is_measured_and_discarded(self):
        x=ReviewFixture(self);x.frame(1000);x.accept_request()
        for i in range(1,8): x.frame(1000+i)
        result=x.respond(reply(),"expired")
        self.assertEqual(result["latency_s"],7.)
        self.assertGreater(result["result_age_s"],7)
        self.assertNotIn("recheck",[e.get("phase") for e in x.log])

    def test_concurrent_transport_failure_or_invalid_result_never_changes_inventory(self):
        for invalid in (ValueError("sensitive server message"),{"mint":{"red":1}},reply(quantity=999)):
            x=ReviewFixture(self);x.frame(1000);x.accept_request();x.frame(1000.5)
            self.assertTrue(x.calls.empty())
            result=x.respond(invalid,"error")
            self.assertNotIn("sensitive",str(result))
            self.assertIs(x.check(result),x.scene)

    def test_only_cases_4_and_6_and_no_results_after_close(self):
        for case in (1,2,3,5):
            with self.assertRaises(ValueError):
                DualReview(case,"session",lambda i:None)
        x=ReviewFixture(self,case=6);x.frame(1000);x.accept_request()
        x.engine.close()
        x.replies.put(reply("yellow","orange"))
        self.assertEqual(x.engine.drain(),[])

    def test_out_of_order_unsynchronized_or_old_groups_do_not_submit(self):
        x=ReviewFixture(self)
        for stamps in ((998,998.01,998.02),(1000,1000.1,1000),(1001,1001.01,1001.02)):
            x.engine.offer(stamps,(b"h",b"l",b"r"),x.scene.report())
        self.assertEqual(x.engine.drain(),[])
        self.assertTrue(x.calls.empty())

    def test_case6_orange_lower_bound_after_distinct_credible_views(self):
        x=ReviewFixture(self,case=6);x.frame(1000);x.accept_request()
        x.respond(reply("mint","orange"),"pending")
        x.frame(1001.15);x.accept_request()
        event=x.respond(reply("mint","orange"),"confirmed")
        scene=merged_inventory(x.scene,event,6,"test-session",x.now,x.stamps,x.centers,images=x.images)
        self.assertEqual(scene.bowls["mint"].lower,{"orange":1})


if __name__=="__main__":
    unittest.main()
