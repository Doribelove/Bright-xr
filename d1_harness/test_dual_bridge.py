import hashlib
import io
from contextlib import redirect_stderr
from http.client import HTTPConnection
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import dual_bridge as bridge


IMAGES = (b"\xff\xd8a\xff\xd9", b"\xff\xd8b\xff\xd9", b"\xff\xd8c\xff\xd9")
LOCAL = {"yellow":{"minimum":{"red":1},"exact":True},"mint":{"minimum":{},"exact":False}}


class StubReview:
    def __init__(self, case, session, clock):
        self.case, self.session = case, session
        self.clock = clock
        self.received = []
        self.closed = False
        self.ready = threading.Event()
        self.calls = 0

    def offer(self, stamps, images, local, *, centers):
        self.received.append((stamps, images, local, centers))
        self.ready.set()

    def drain(self):
        self.calls += 1
        if self.calls > 1:
            return []
        return [{"case":self.case,"session":self.session,"event":"confirmed","bowl":"mint","color":"red","minimum":1}]

    def close(self):
        self.closed = True


def synchronize(server, session, offset=0.):
    sent=time.time()+offset
    hello=server.exchange(bridge._encode({"case":4,"session":session,"hello":True,"sent":sent}))
    return {"probe":hello["probe"],"received":time.time()+offset}


def body(session, sync, stamps=None, ack=0, offset=0.):
    sent = time.time()+offset
    stamps = stamps or [sent-.20]*3
    return bridge._encode({"case":4,"session":session,**sync,"sent":sent,"ack":ack,"stamps":stamps,
                           "lengths":list(map(len, IMAGES)),"local":LOCAL,"centers":{}},IMAGES)


class LocalBridge(unittest.TestCase):
    def test_head_camera_alignment_padding_preserves_jpeg_payload(self):
        def unpack(images):
            raw=bridge._encode({"case":4,"session":"a"*32,"ack":0,"stamps":[1.]*3,
                                "local":LOCAL,"centers":{},"lengths":[len(x) for x in images]},images)
            return bridge._unpack(raw,4)[1]
        for pad in range(8):
            head=b"\xff\xd8"+b"q"*(12-pad)+b"\xff\xd9"
            with self.subTest(pad=pad):
                self.assertEqual(unpack((head+b"\x00"*pad,*IMAGES[1:])),(head,*IMAGES[1:]))
        head=b"\xff\xd8demo\xff\xd9"
        for damaged in (head+b"\x00"*8, head+b"\x00", head[:-1]+b"\x00", head+b"XYZABCD\0"):
            with self.subTest(damaged=damaged),self.assertRaisesRegex(bridge.BridgeError,"frame_jpeg"):
                unpack((damaged,*IMAGES[1:]))
        with self.assertRaisesRegex(bridge.BridgeError,"frame_jpeg"):
            unpack((head,IMAGES[1]+b"\x00"*3,IMAGES[2]))

    def test_http_reports_source_rejection_separately_and_preserves_time_limits(self):
        s, url = bridge.make_server(4,StubReview,host="127.0.0.1")
        session = "a"*32
        address = bridge._connection(url,"127.0.0.1")
        with s, redirect_stderr(io.StringIO()) as log:
            worker=threading.Thread(target=s.serve_forever,kwargs={"poll_interval":.01},daemon=True)
            worker.start()
            try:
                sync=synchronize(s,session)
                for delta,reason in ((-1.25,"frame_age"),(.20,"frame_age")):
                    with self.assertRaises(bridge.BridgeError) as failure:
                        bridge._post(address,body(session,sync,[time.time()+delta]*3))
                    self.assertEqual(failure.exception.reason,reason)
                    self.assertEqual(failure.exception.details["http_status"],400)
                    self.assertEqual(failure.exception.details["ms"]>0,delta<0)
                self.assertIsNone(s.engine)
                t=time.time()-.25
                first=bridge._post(address,body(session,sync,[t]*3))
                self.assertEqual(first["events"][0]["bridge_seq"],1)
                with self.assertRaises(bridge.BridgeError) as stale:
                    bridge._post(address,body(session,sync,[t]*3))
                self.assertEqual(stale.exception.reason,"frame_order")
                self.assertEqual(len(s.engine.received),1)
                self.assertEqual(s.rejections["frame_age"][0],2)
                self.assertNotIn(session,log.getvalue())
                self.assertNotIn(urlsplit(url).path,log.getvalue())
            finally:
                s.shutdown()
                worker.join(2)

    def test_expired_handshake_is_replaced_before_sending_another_fresh_group(self):
        s, url = bridge.make_server(4,StubReview,host="127.0.0.1")
        hello_count=0
        def exchange(_address,payload):
            nonlocal hello_count
            meta,_ = bridge._unpack(payload,4)
            result = s.exchange(payload)
            if meta.get("hello"):
                hello_count+=1
                if hello_count==1:
                    nonce,sid,sent,when=s.probes.pop()
                    s.probes.append((nonce,sid,sent,when-5.1))
            return result
        with s, patch.object(bridge,"_post",side_effect=exchange):
            c=bridge.DualClient(4,url,_test_host="127.0.0.1")
            groups=[]; events=[]
            try:
                until=time.monotonic()+3
                while time.monotonic()<until:
                    stamp=time.time()-.12
                    c.offer(tuple(zip([stamp]*3,IMAGES)),LOCAL)
                    groups.append(stamp)
                    events.extend(c.drain())
                    if any(e["event"]=="confirmed" for e in events):break
                    time.sleep(.025)
                self.assertEqual(hello_count,2)
                self.assertEqual([e["event"] for e in events],["bridge_unavailable","bridge_connected","confirmed"])
                self.assertEqual((events[0]["reason"],events[0]["stage"]),("probe_expired","frame_post"))
                self.assertGreater(s.engine.received[0][0][0],groups[0]+.8)
            finally:
                c.close(); c._worker.join(2)

    def test_rejected_frame_does_not_toggle_an_established_connection(self):
        s,url=bridge.make_server(4,StubReview,host="127.0.0.1")
        with s,patch.object(bridge,"_post",side_effect=lambda addr,payload:s.exchange(payload)):
            c=bridge.DualClient(4,url,_test_host="127.0.0.1")
            try:
                def feed_until(stamp,kind):
                    out=[]
                    until=time.monotonic()+1.5
                    while time.monotonic()<until:
                        c.offer(tuple(zip([stamp()]*3,IMAGES)),LOCAL)
                        out.extend(c.drain())
                        if any(e["event"]==kind for e in out):break
                        time.sleep(.02)
                    return out
                self.assertIn("bridge_connected",[e["event"] for e in feed_until(time.time,"bridge_connected")])
                stale=feed_until(lambda:time.time()-2,"bridge_frame_rejected")
                self.assertEqual(stale[-1]["reason"],"frame_age")
                self.assertFalse(any(e["event"]=="bridge_unavailable" for e in stale))
                valid=time.time()
                c.offer(tuple(zip([valid]*3,IMAGES)),LOCAL)
                until=time.monotonic()+1
                while s.engine.received[-1][0][0]!=valid and time.monotonic()<until:time.sleep(.01)
                self.assertEqual(s.engine.received[-1][0][0],valid)
                self.assertNotIn("bridge_connected",[e["event"] for e in c.drain()])
            finally:
                c.close(); c._worker.join(2)

    def test_inactive_cases_and_foreign_addresses_are_rejected(self):
        ok = "http://10.230.20.47:42940/dual/"+"a"*48
        for endpoint in (ok.replace("20.47","20.24"), ok.replace("http:", "https:"),
                         ok+"?other", ok.replace("10.230", "user@10.230"),
                         ok.replace("42940","42940/extra")):
            with self.subTest(endpoint=endpoint),self.assertRaises(ValueError):
                bridge.DualClient(4, endpoint)
        for case in (1,2,3,5):
            with self.subTest(case=case),self.assertRaises(ValueError):
                bridge.DualClient(case,ok)

    def test_source_time_session_and_delivery_acknowledgement(self):
        with bridge.make_server(4,StubReview,host="127.0.0.1")[0] as s:
            a,b = "a"*32,"b"*32
            sa,sb = synchronize(s,a),synchronize(s,b)
            t = time.time()-.85
            first = s.exchange(body(a,sa,[t]*3))
            self.assertEqual(first["events"][0]["bridge_seq"],1)
            # A response lost after server-side drain is replayed until the 425 acknowledges it.
            self.assertEqual(s.exchange(body(a,sa,[t+.20]*3))["events"],first["events"])
            self.assertEqual(s.exchange(body(a,sa,[t+.40]*3,ack=1))["events"],[])
            for stamps in ([t+.30]*3,[t-10]*3,[t+.5,t+.65,t+.55]):
                with self.assertRaises(ValueError): s.exchange(body(a,sa,stamps))
            with self.assertRaises(ValueError): s.exchange(body(b,sb))
            first_engine=s.engine
            s.exchange(bridge._encode({"case":4,"session":a,"close":True}))
            self.assertTrue(first_engine.closed)
            self.assertEqual(s.exchange(body(b,sb))["events"][0]["session"],b)
            with self.assertRaises(ValueError): s.exchange(body(a,sa))

    def test_clock_bracketing_uses_robot_roundtrip_and_preserves_camera_age(self):
        with bridge.make_server(4,StubReview,host="127.0.0.1")[0] as server:
            session="a"*32
            sync=synchronize(server,session,offset=-.7)
            slow={**sync,"received":sync["received"]+.5}
            with self.assertRaises(ValueError): server.exchange(body(session,slow,offset=-.7))
            # The camera clock is on the robot. An additional .6s of image
            # latency must remain .6s rather than being misread as clock skew.
            epoch=time.time()-.7
            server.exchange(body(session,sync,[epoch-.6]*3,offset=-.7))
            self.assertGreaterEqual(server.engine.clock(),epoch)
            self.assertLess(server.engine.clock()-epoch,.15)
            with self.assertRaises(ValueError): server.exchange(body(session,sync,[epoch-1.8]*3,offset=-.7))
            with self.assertRaises(ValueError): server.exchange(body(session,sync,offset=.3))

    def test_loopback_install_camera_payload_and_correction(self):
        with tempfile.TemporaryDirectory() as d:
            pkg = Path(d)/"install.bash"
            pkg.write_bytes(b"echo field install\n")
            s,endpoint=bridge.make_server(4,StubReview,host="127.0.0.1",installer=pkg)
            with s:
                worker=threading.Thread(target=s.serve_forever,kwargs={"poll_interval":.02}, daemon=True)
                worker.start()
                c=bridge.DualClient(4,endpoint,_test_host="127.0.0.1")
                try:
                    conn=HTTPConnection("127.0.0.1",s.server_port,timeout=2)
                    conn.request("GET",urlsplit(s.setup_url).path)
                    self.assertEqual(hashlib.sha256(conn.getresponse().read()).hexdigest(),s.setup_sha256)
                    conn.close()
                    c.offer(tuple(zip([time.time()-.1]*3,IMAGES)),LOCAL,centers={"mint":(.5,.7)})
                    until=time.monotonic()+2
                    events=[]
                    while time.monotonic()<until:
                        events.extend(c.drain())
                        if any(e["event"]=="confirmed" for e in events): break
                        time.sleep(.01)
                    self.assertEqual([e["event"] for e in events],["bridge_connected","confirmed"])
                    self.assertEqual(events[-1]["session"],c.session)
                    self.assertEqual(s.engine.received[0][1:],(IMAGES,LOCAL,{"mint":[.5,.7]}))
                finally:
                    c.close()
                    c._worker.join(2)
                    s.shutdown()
                    worker.join(2)

    def test_network_stalls_cannot_block_field_offer_drain_or_exit(self):
        entered=threading.Event()
        resume=threading.Event()
        def wait_http(*_):
            entered.set()
            resume.wait(3)
            raise OSError("connection lost")
        with patch.object(bridge,"_post",side_effect=wait_http):
            c=bridge.DualClient(6,"http://10.230.20.47:12345/dual/"+"c"*48)
            group=tuple(zip([time.time()]*3,IMAGES))
            c.offer(group,LOCAL)
            self.assertTrue(entered.wait(2))
            start=time.monotonic()
            for _ in range(100): c.offer(group,LOCAL)
            self.assertEqual(c.drain(),[])
            c.close()
            self.assertLess(time.monotonic()-start,.3)
            resume.set()
            c._worker.join(2)
            self.assertFalse(c._worker.is_alive())

    def test_async_two_source_groups_reach_primary_inventory_over_http(self):
        import cv2
        import numpy as np
        from case3_counts import Case3Scene, Reading
        from dual_review import DualReview, merged_inventory

        calls = []
        def observe(images):
            calls.append((time.time(),images[0]))
            blank = dict.fromkeys(("red","blue","green","orange"),0)
            return {"yellow":blank,"mint":{**blank,"red":1},"left_grip":"empty","right_grip":"empty",
                    "mint_in_box":"outside","mint_released":True,
                    "evidence":dict.fromkeys(("head","left","right"),"Visible cube inside rim")}
        def factory(case,session,clock):
            return DualReview(case,session,observe,clock=clock)

        local = Case3Scene({"head":{"yellow":Reading({"red":1},True)}},{})
        s,endpoint=bridge.make_server(4,factory,host="127.0.0.1")
        with s:
            server_thread=threading.Thread(target=s.serve_forever,kwargs={"poll_interval":.02},daemon=True)
            server_thread.start()
            c=bridge.DualClient(4,endpoint,_test_host="127.0.0.1")
            try:
                events=[]
                merged=local
                until=time.monotonic()+5
                while time.monotonic()<until:
                    stamp=time.time()-.10
                    pixels=np.full((120,160,3),150+int(stamp*32)%45,dtype=np.uint8)
                    cv2.rectangle(pixels,(66,50),(83,67),(25,30,205),-1)
                    ok,jpg=cv2.imencode(".jpg",pixels)
                    self.assertTrue(ok)
                    group=tuple((stamp+i*.001,jpg.tobytes()) for i in range(3))
                    c.offer(group,local.report())
                    events.extend(c.drain())
                    confirmed=next((e for e in events if e["event"]=="confirmed"),None)
                    if confirmed is not None:
                        merged=merged_inventory(local,confirmed,4,c.session,time.time(),[x[0] for x in group],
                                                images=tuple(x[1] for x in group))
                        if merged is not local:break
                    time.sleep(.025)
                self.assertTrue(any(e["event"]=="pending" for e in events))
                self.assertIsNotNone(confirmed)
                self.assertGreater(min(confirmed["source_stamps"]),calls[0][0])
                self.assertGreaterEqual(len(calls),2)
                self.assertNotEqual(calls[0][1],calls[1][1])
                self.assertFalse(local.bowls["mint"].lower)
                self.assertEqual(merged.bowls["mint"],Reading({"red":1},False))
            finally:
                c.close()
                c._worker.join(2)
                s.shutdown()
                server_thread.join(2)


if __name__=="__main__":
    unittest.main()
