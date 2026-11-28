"""Nonblocking 425 client and single-session 106 image review relay for D1."""
import argparse
from collections import deque
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
from pathlib import Path
import re
import secrets
import struct
import sys
import threading
import time
from urllib.parse import urlsplit


HOST = "10.230.20.47"
ROBOT = frozenset(("10.230.20.24", "10.230.24.121"))
BOWLS = ("yellow", "mint")
COLORS = {"red", "blue", "green", "orange", "purple"}
JPEG_LIMIT = 2 * 1024 * 1024
HEADER_LIMIT = 8192
BODY_LIMIT = 3 * JPEG_LIMIT + HEADER_LIMIT + 4
REPLY_LIMIT = 256 * 1024
CLOCK_RTT_LIMIT = .20
FRAME_ERRORS = {"frame_skew", "frame_age", "frame_order", "frame_jpeg"}
REVIEW_ERRORS = FRAME_ERRORS | {"clock_offset", "clock_rtt", "probe_expired", "probe_mismatch",
                                 "post_age", "session_busy", "session_retired", "invalid_request",
                                 "invalid_reply", "http_status", "timeout", "transport"}


class BridgeError(ValueError):
    def __init__(self, reason, *, ms=None, status=None):
        super().__init__(reason)
        self.reason = reason
        self.details = {"reason":reason}
        if _number(ms):
            self.details["ms"] = round(ms, 1)
        if type(status) is int:
            self.details["http_status"] = status


def _number(v):
    return type(v) in (int, float) and math.isfinite(v)


def _connection(endpoint, allowed_host=HOST):
    u = urlsplit(endpoint)
    if (u.scheme != "http" or u.hostname != allowed_host or not u.port or
            u.netloc != f"{allowed_host}:{u.port}" or u.query or u.fragment or
            not re.fullmatch(r"/dual/[a-f0-9]{48}", u.path)):
        raise ValueError("复核地址需使用 106 打印的本轮局域网地址")
    return u.hostname, u.port, u.path


def _post(address, body):
    host, port, path = address
    conn = HTTPConnection(host, port, timeout=2)
    try:
        conn.request("POST", path, body, {"Content-Type":"application/octet-stream"})
        reply = conn.getresponse()
        if reply.status != 200:
            data = reply.read(2049)
            try:
                fault = json.loads(data) if len(data)<=2048 else {}
            except (ValueError, UnicodeError):
                fault = {}
            if (not isinstance(fault,dict) or not isinstance(fault.get("reason"),str)
                    or fault["reason"] not in REVIEW_ERRORS):
                raise BridgeError("http_status", status=reply.status)
            raise BridgeError(fault["reason"], ms=fault.get("ms"), status=reply.status)
        data = reply.read(REPLY_LIMIT + 1)
        if len(data) > REPLY_LIMIT:
            raise ValueError("复核回复超出上限")
        return json.loads(data)
    finally:
        conn.close()


def _encode(meta, images=()):
    head = json.dumps(meta, separators=(",",":"), allow_nan=False).encode()
    if len(head) > HEADER_LIMIT or any(len(img) > JPEG_LIMIT for img in images):
        raise ValueError("复核帧超出上限")
    return b"".join((struct.pack("!I", len(head)), head, *images))


class DualClient:
    """Call offer on new synchronized frames, drain on the control loop, close at session end."""
    def __init__(self, case, endpoint, *, _test_host=None):
        if case not in (4, 6):
            raise ValueError("视觉复核仅用于 Case 4 和 6")
        if _test_host not in (None, "127.0.0.1"):
            raise ValueError("本地测试只允许回环接口")
        self.address = _connection(endpoint, _test_host or HOST)
        self.case = case
        self.session = secrets.token_hex(16)
        self._cv = threading.Condition()
        self._latest = None
        self._closed = False
        self._events = deque(maxlen=64)
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def offer(self, group, local, *, centers=None):
        # JPEG bytes are already immutable. The worker serialises only the latest group.
        compact = {b: {"minimum":dict(local[b]["minimum"]), "exact":local[b]["exact"]} for b in BOWLS}
        with self._cv:
            if not self._closed:
                self._latest = (tuple(group), compact, dict(centers or {}))
                self._cv.notify()

    def drain(self):
        with self._cv:
            events = list(self._events)
            self._events.clear()
        return events

    def close(self):
        with self._cv:
            self._closed = True
            self._latest = None
            self._events.clear()
            self._cv.notify()

    def _run(self):
        ident = {"case":self.case,"session":self.session}
        connected = None
        previous_fault = None
        last_notice = 0.
        acknowledged = 0
        calibration = None
        next_at = 0.
        while True:
            with self._cv:
                while not self._closed:
                    delay = next_at - time.monotonic()
                    if self._latest is not None and delay <= 0:
                        break
                    self._cv.wait(delay if self._latest is not None else None)
                if self._closed:
                    break
                group, local, centers = self._latest
                self._latest = None
            try:
                stage = "hello" if calibration is None else "frame_post"
                if calibration is None:
                    sent = time.time()
                    hello = _post(self.address, _encode({**ident, "hello":True, "sent":sent}))
                    received = time.time()
                    if (not isinstance(hello,dict) or any(hello.get(k)!=v for k,v in ident.items())
                            or not re.fullmatch("[a-f0-9]{32}",str(hello.get("probe","")))):
                        raise BridgeError("invalid_reply")
                    if not 0 <= received-sent <= CLOCK_RTT_LIMIT:
                        raise BridgeError("clock_rtt", ms=1000*(received-sent))
                    calibration = {"probe":hello["probe"], "received":received}
                    with self._cv:
                        if self._closed:
                            break
                        if self._latest is not None:
                            group, local, centers = self._latest
                            self._latest = None
                stage = "frame_post"
                stamps, images = zip(*group)
                body = _encode({**ident, **calibration, "sent":time.time(), "ack":acknowledged,
                                "stamps":stamps, "lengths":list(map(len, images)),
                                "local":local,"centers":centers}, images)
                reply = _post(self.address, body)
                if (not isinstance(reply, dict) or any(reply.get(k) != v for k,v in ident.items())
                        or not isinstance(reply.get("events"), list)):
                    raise BridgeError("invalid_reply")
                events = [e for e in reply["events"] if isinstance(e,dict) and
                          isinstance(e.get("event"),str) and e.get("session")==self.session and
                          e.get("case")==self.case and type(e.get("bridge_seq")) is int and
                          e["bridge_seq"] > acknowledged]
                if events:
                    acknowledged = max(e["bridge_seq"] for e in events)
                fault, up = None, True
            except (OSError, HTTPException, ValueError, TypeError) as exc:
                if isinstance(exc, BridgeError):
                    error = exc
                elif isinstance(exc, TimeoutError):
                    error = BridgeError("timeout")
                elif isinstance(exc,(OSError,HTTPException)):
                    error = BridgeError("transport")
                else:
                    error = BridgeError("invalid_reply")
                if error.reason == "probe_expired":
                    calibration = None
                fault = {"stage":stage, **error.details}
                # The relay answered a valid request about unusable frames. This
                # proves transport is alive but cannot establish a first session.
                up = connected if error.reason in FRAME_ERRORS else False
                events = []
            with self._cv:
                if not self._closed:
                    if fault is None and connected is not True:
                        self._events.append({**ident,"event":"bridge_connected"})
                    if fault is not None:
                        signature = (fault["stage"],fault["reason"])
                        if signature != previous_fault or time.monotonic()-last_notice >= 15:
                            name = "bridge_frame_rejected" if fault["reason"] in FRAME_ERRORS else "bridge_unavailable"
                            self._events.append({**ident,"event":name,**fault})
                            last_notice = time.monotonic()
                        previous_fault = signature
                    else:
                        previous_fault = None
                    self._events.extend(events)
            connected = up
            next_at = time.monotonic() + (.3 if fault is None or fault["reason"] in FRAME_ERRORS else 1.)
        try:
            _post(self.address, _encode({**ident,"close":True}))
        except (OSError, HTTPException, ValueError, TypeError):
            pass


def _unpack(body, case):
    if len(body) < 4:
        raise ValueError()
    n = struct.unpack("!I", body[:4])[0]
    if not 0 < n <= min(HEADER_LIMIT, len(body)-4):
        raise ValueError()
    meta = json.loads(body[4:4+n])
    if (not isinstance(meta, dict) or type(meta.get("case")) is not int or meta["case"] != case or
            not re.fullmatch(r"[a-f0-9]{32}", str(meta.get("session","")))):
        raise ValueError()
    pos = 4 + n
    if meta.get("close") is True or meta.get("hello") is True:
        if pos != len(body):
            raise ValueError()
        return meta, ()
    if type(meta.get("ack")) is not int or meta["ack"] < 0:
        raise ValueError()
    stamps = meta["stamps"]
    if not isinstance(stamps,list) or len(stamps)!=3 or not all(_number(t) for t in stamps):
        raise ValueError()
    if max(stamps)-min(stamps) > .080:
        raise BridgeError("frame_skew", ms=1000*(max(stamps)-min(stamps)))
    sizes = meta["lengths"]
    if (not isinstance(sizes,list) or len(sizes)!=3 or
            not all(type(s) is int and 4 <= s <= JPEG_LIMIT for s in sizes) or pos + sum(sizes)!=len(body)):
        raise ValueError()
    local, centers = meta["local"], meta["centers"]
    if not isinstance(local,dict) or set(local)!=set(BOWLS) or not isinstance(centers,dict) or set(centers)-set(BOWLS):
        raise ValueError()
    for b in BOWLS:
        count = local[b]["minimum"]
        if (not isinstance(count,dict) or set(count)-COLORS or type(local[b]["exact"]) is not bool or
                any(type(v) is not int or not 0 <= v <= 20 for v in count.values())):
            raise ValueError()
    if any(not isinstance(pair,list) or len(pair)!=2 or
           not all(_number(x) and 0 <= x <= 1 for x in pair) for pair in centers.values()):
        raise ValueError()
    images = []
    for index, size in enumerate(sizes):
        buf = body[pos:pos+size]
        if index == 0 and size % 8 == 0 and buf.endswith(b"\x00"):
            # EX001's head camera pads its compressed buffer to eight bytes.
            # Remove only the observed 1..7 zeros *after* a complete JPEG.
            end = buf.rfind(b"\xff\xd9", max(0,size-9))
            if end >= 0 and buf[end+2:] == b"\x00"*(size-end-2):
                buf = buf[:end+2]
        if not buf.startswith(b"\xff\xd8") or not buf.endswith(b"\xff\xd9"):
            raise BridgeError("frame_jpeg")
        images.append(buf)
        pos += size
    return meta, tuple(images)


class ReviewServer(HTTPServer):
    engine = None
    session = None
    def log_rejection(self, fault):
        reason, now = fault["reason"], time.monotonic()
        count, previous = self.rejections.get(reason,(0,None))
        count += 1
        if previous is None or now-previous>=15:
            print(json.dumps({"event":"bridge_rejection","utc":time.time(),"case":self.case,
                              **fault,"total":count}),file=sys.stderr,flush=True)
            previous = now
        self.rejections[reason] = (count,previous)

    def release(self):
        if self.engine is not None:
            self.engine.close()
            self.retired.append(self.session)
            self.engine = self.session = None

    def server_close(self):
        self.release()
        super().server_close()

    def exchange(self, body):
        meta, images = _unpack(body, self.case)
        session = meta["session"]
        reply = {"case":self.case, "session": session,"events":[]}
        if meta.get("hello") is True:
            if not _number(meta.get("sent")):
                raise BridgeError("invalid_request")
            offset = time.time()-meta["sent"]
            if abs(offset)>2:
                raise BridgeError("clock_offset", ms=1000*offset)
            nonce = secrets.token_hex(16)
            self.probes.append((nonce,session,meta["sent"],time.monotonic()))
            return {**reply,"probe":nonce}
        if meta.get("close") is True:
            if session == self.session:
                self.release()
            return reply
        if session != self.session:
            if session in self.retired:
                raise BridgeError("session_retired")
            if self.engine is not None and time.monotonic()-self.seen < 5:
                raise BridgeError("session_busy")
            probe = next((p for p in self.probes if p[:2]==(meta.get("probe"),session)),None)
            upper = meta.get("received")
            if probe is None or time.monotonic()-probe[3]>5:
                raise BridgeError("probe_expired")
            if not _number(upper) or not 0<=upper-probe[2]<=CLOCK_RTT_LIMIT:
                raise BridgeError("clock_rtt", ms=1000*(upper-probe[2]) if _number(upper) else None)
            # The robot had already received our probe reply by 'upper'. This
            # bound points late within the handshake interval. It is independent
            # of camera capture and transmission latency.
            clock = lambda: upper + .02 + (time.monotonic()-probe[3])
        else:
            if self.probe != meta.get("probe"):
                raise BridgeError("probe_mismatch")
            clock = self.clock
        now = clock()
        sent = meta["sent"]
        if not _number(sent):
            raise BridgeError("invalid_request")
        if not 0<=now-sent<=.65:
            raise BridgeError("post_age",ms=1000*(now-sent))
        for stamp in meta["stamps"]:
            if not -.1 <= now-stamp <= 1.2:
                raise BridgeError("frame_age",ms=1000*(now-stamp))
        if session != self.session:
            self.release()
            self.engine = self.factory(self.case, session, clock)
            self.clock, self.probe = clock, meta["probe"]
            self.session = session
            self.last_stamp = 0.
            self.pending = deque(maxlen=64)
            self.last_seq = meta["ack"]
        if min(meta["stamps"]) <= self.last_stamp:
            raise BridgeError("frame_order", ms=1000*(min(meta["stamps"])-self.last_stamp))
        self.last_stamp = max(meta["stamps"])
        self.seen = time.monotonic()
        self.engine.offer(tuple(meta["stamps"]), images, meta["local"], centers=meta["centers"])
        while self.pending and self.pending[0]["bridge_seq"] <= meta["ack"]:
            self.pending.popleft()
        for event in self.engine.drain():
            self.last_seq += 1
            self.pending.append({**event,"bridge_seq":self.last_seq})
        reply["events"] = list(self.pending)
        return reply


class _Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def log_message(self, *args):
        pass

    def send_bytes(self, payload, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(payload)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(payload)

    def allowed(self, route):
        return (route is not None and self.client_address[0] in self.server.peers and
                hmac.compare_digest(self.path.encode(), route.encode()))

    def do_GET(self):
        if self.allowed(self.server.setup_path):
            self.send_bytes(self.server.installer,"application/octet-stream")
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.allowed(self.server.review_path):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length","0"))
            if not 4 <= length <= BODY_LIMIT or self.headers.get("Transfer-Encoding"):
                raise ValueError()
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError()
            reply = self.server.exchange(body)
            self.send_bytes(json.dumps(reply,ensure_ascii=False,allow_nan=False).encode(),"application/json")
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            fault = exc.details if isinstance(exc,BridgeError) else {"reason":"invalid_request"}
            # Keep the path, session, frames, credentials and upstream text out
            # of both the audit and the bounded machine-readable error response.
            self.server.log_rejection(fault)
            try:
                self.send_bytes(json.dumps(fault).encode(),"application/json",400)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass


def make_server(case, engine_factory, host=HOST, port=0, installer=None):
    if case not in (4,6) or host not in (HOST,"127.0.0.1"):
        raise ValueError("视觉复核只在106本机为 Case 4 和 6 服务")
    data = Path(installer).read_bytes() if installer is not None else None
    server = ReviewServer((host,port), _Handler)
    server.case, server.factory, server.retired = case, engine_factory, deque(maxlen=128)
    server.probes = deque(maxlen=16)
    server.rejections = {}
    server.peers = {host} if host=="127.0.0.1" else ROBOT | {HOST}
    server.review_path = "/dual/"+secrets.token_hex(24)
    base = f"http://{host}:{server.server_port}"
    server.installer = data
    server.setup_path = "/install/"+secrets.token_hex(24) if data is not None else None
    server.setup_url = base+server.setup_path if data is not None else None
    server.setup_sha256 = hashlib.sha256(data).hexdigest() if data is not None else None
    return server, base+server.review_path


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case",type=int,choices=[4,6])
    parser.add_argument("--port",type=int,default=0)
    parser.add_argument("--installer",type=Path)
    args=parser.parse_args()
    from bailian_review import cloud_config, observe_jpegs, ReviewError
    from dual_review import DualReview
    try:
        cloud_config()
    except ReviewError as error:
        sys.exit(str(error))
    def factory(case,session,clock):
        return DualReview(case,session,lambda images:observe_jpegs(case,images),clock=clock)
    server,url = make_server(args.case,factory,port=args.port,installer=args.installer)
    with server:
        print(json.dumps({"case":args.case,"endpoint":url,"setup_url":server.setup_url,
                          "setup_sha256":server.setup_sha256}),flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
