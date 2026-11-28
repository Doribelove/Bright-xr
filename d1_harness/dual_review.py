"""Asynchronous second opinions for D1: one worker, two independent image groups."""
from collections import deque
from dataclasses import dataclass
import math
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from time import time

from case3_counts import Case3Scene, Reading


ALLOWED = {"yellow": ("blue", "green", "orange"), "mint": ("red", "green", "orange")}
FRAME_AGE = 1.2
FRAME_SKEW = .080
CENTER_TOLERANCE = .025
CORRECTION_LIFETIME = 1.5
MAX_SOURCE_AGE = 6.


def _timestamps(stamps):
    try:
        values = tuple(stamps)
        if len(values) == 3 and all(type(t) in (int,float) and math.isfinite(t) for t in values):
            if max(values)-min(values) <= FRAME_SKEW:
                return values
    except (TypeError, ValueError):
        pass
    return None


def _fresh(stamps, now):
    return stamps and max(stamps) <= now+.1 and min(stamps) >= now-FRAME_AGE


def _guards(local, centers):
    """Only compare trusted local observations; exclude cached review evidence."""
    out = {}
    for bowl in ALLOWED:
        row = local[bowl]
        if type(row["exact"]) is not bool or not isinstance(row["minimum"], dict):
            raise ValueError("invalid local bowl")
        counts = row["minimum"]
        if any(type(n) is not int or n < 0 for n in counts.values()):
            raise ValueError("invalid local count")
        center = (centers or {}).get(bowl)
        if center is not None:
            if len(center) != 2 or not all(math.isfinite(v) and 0 <= v <= 1 for v in center):
                raise ValueError("invalid bowl center")
            center = list(center)
        out[bowl] = {"exact":row["exact"], "minimum":{k:n for k,n in counts.items() if n}, "center":center}
    return out


def _same(a,b):
    if a["exact"] != b["exact"] or a["minimum"] != b["minimum"]:
        return False
    ca,cb = a["center"],b["center"]
    if ca is None or cb is None:
        return ca is cb
    return math.dist(ca,cb) <= CENTER_TOLERANCE


def _wrong_colors(observation):
    # The transport validates the complete schema and per-camera evidence.
    grips = (observation["left_grip"],observation["right_grip"])
    if "unknown" in grips:
        return set()
    return {(b,c) for b,colors in ALLOWED.items() for c in colors
            if (observation[b][c] or 0) >= 1 and c not in grips}


def _witness(images, center, color):
    """Retain projected color components for detecting later movement or occlusion.

    These are change indicators, never an independent claim of an object in a bowl.
    """
    import cv2
    import numpy as np
    from rsi_vision import paint
    if images is None or len(images) != 3:
        return None
    evidence = []
    for i, jpeg in enumerate(images):
        if not isinstance(jpeg,bytes) or not jpeg:
            return None
        try:
            pixels = cv2.imdecode(np.frombuffer(jpeg,np.uint8),cv2.IMREAD_REDUCED_COLOR_4)
        except cv2.error:
            return None
        if pixels is None:
            return None
        small = cv2.resize(pixels,(144,84),interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small,cv2.COLOR_BGR2HSV)
        mask = paint(*cv2.split(hsv))[color].astype(np.uint8)
        if i == 0 and center is not None:
            # Broad vicinity of a known head-view rim. Outside tracks may keep moving.
            cx,cy = round(center[0]*144),round(center[1]*84)
            mask[:max(0,cy-15),:] = mask[min(84,cy+16):,:] = 0
            mask[:,:max(0,cx-18)] = mask[:,min(144,cx+19):] = 0
        _,_,stats,centroids = cv2.connectedComponentsWithStats(mask)
        parts = [[round(float(x),1),round(float(y),1),int(stat[4])] for stat,(x,y) in zip(stats[1:],centroids[1:])
                 if 5 <= stat[4] <= 1800 and stat[2]>=2 and stat[3]>=2]
        if len(parts)>32:
            return None
        evidence.append(parts)
    return evidence


def _same_parts(old,new):
    if len(old)!=len(new) or len(old)>32:
        return False
    for p in old:
        if (not isinstance(p,list) or len(p)!=3 or
                not all(type(v) in (int,float) and math.isfinite(v) for v in p) or
                not (0<=p[0]<144 and 0<=p[1]<84 and 5<=p[2]<=1800)):
            return False
    remaining = list(new)
    for x,y,area in sorted(old,key=lambda p:p[2],reverse=True):
        closest = min(range(len(remaining)), key=lambda j: math.dist((x,y),remaining[j][:2]))
        nx,ny,narea = remaining.pop(closest)
        if math.dist((x,y),(nx,ny))>2.8 or abs(narea-area)>max(4,.35*area):
            return False
    return True


def _unchanged(witness, images, center, color):
    if not isinstance(witness,list) or len(witness)!=3:
        return False
    current = _witness(images,center,color)
    if current is None or not all(isinstance(parts,list) for parts in witness):
        return False
    same = [_same_parts(a,b) for a,b in zip(witness,current)]
    if not same[0]:
        return False
    if center is not None and witness[0]:
        return True
    # Without a located head-view bowl, require a second, informative wrist view.
    return any(witness[i] and same[i] for i in (1,2))


@dataclass
class _Request:
    phase: str
    stamps: tuple
    images: tuple
    guards: dict
    revisions: dict
    sent: float


class DualReview:
    """One active field session. offer() and drain() never await network I/O.

    clock returns seconds in the same epoch as the camera stamps. Local is
    Case3Scene.report(), with optional normalized head-view bowl centers.
    Each emitted confirmed event can supplement one current inventory frame.
    """

    def __init__(self, case, session, observe, *, clock=time, normal_interval=8.,
                 suspect_interval=2., max_age=6., confirmation_window=15.):
        if type(case) is not int or case not in (4,6) or not isinstance(session,str) or not session:
            raise ValueError("a named D1 Case 4 or 6 session is required")
        if not all(isinstance(t,(float,int)) and math.isfinite(t) and t > 0
                   for t in (normal_interval,suspect_interval,max_age,confirmation_window)):
            raise ValueError("review intervals must be positive")
        if max_age > MAX_SOURCE_AGE:
            raise ValueError("maximum age exceeds the field correction limit")
        self.case,self.session,self.observe = case,session,observe
        self.clock = clock
        self.normal_interval,self.suspect_interval = normal_interval,suspect_interval
        self.max_age,self.confirmation_window = max_age,confirmation_window
        self.requests,self.results = Queue(maxsize=1),Queue(maxsize=1)
        self.closed = Event()
        self.lock = Lock()
        self.events = deque(maxlen=128)
        self.last_stamps = None
        self.last_images = None
        self.guards = {}
        self.anchors = {}
        self.revisions = dict.fromkeys(ALLOWED,0)
        self.last_sent = float("-inf")
        self.changed_since_request = True
        self.flight = None
        self.pending = None
        self.worker = Thread(target=self._work,name="d1-bailian-review",daemon=True)
        self.worker.start()

    def _work(self):
        while not self.closed.is_set():
            req = self.requests.get()
            if req is None or self.closed.is_set():
                return
            try:
                from bailian_review import validate
                observation = validate(self.observe(req.images))
                total = sum(n or 0 for bowl in ALLOWED for n in observation[bowl].values())
                if total > 8:
                    raise ValueError("impossible inventory")
                candidates = _wrong_colors(observation)
                failed = False
            except Exception:
                # Transport exceptions or arbitrary model text must not enter event logs.
                failed,candidates = True,set()
            received = self.clock()
            if not self.closed.is_set():
                self.results.put_nowait((req,received,failed,candidates))

    def _event(self, kind, at, **fields):
        self.events.append({"event":kind,"case":self.case,"session":self.session,"at":at,**fields})

    def offer(self, stamps, images, local, *, centers=None):
        now = self.clock()
        stamps = _timestamps(stamps)
        if (not _fresh(stamps,now) or len(images)!=3 or
                not all(isinstance(x,bytes) and 0 < len(x) <= 4_000_000 for x in images)):
            return
        guards = _guards(local,centers)
        with self.lock:
            if self.closed.is_set():
                return
            if self.last_stamps and any(a<=b for a,b in zip(stamps,self.last_stamps)):
                return
            gap = self.last_stamps and min(stamps)-min(self.last_stamps) > FRAME_AGE
            for bowl in ALLOWED:
                if gap or bowl not in self.anchors or not _same(self.anchors[bowl],guards[bowl]):
                    self.revisions[bowl] += 1
                    self.anchors[bowl] = guards[bowl]
                    self.changed_since_request = True
            self.last_stamps,self.last_images,self.guards = stamps,tuple(images),guards
            self._collect(now)
            if self.flight:
                return
            if self.pending:
                first,received,candidates = self.pending
                eligible = {key for key in candidates
                            if first.revisions[key[0]] == self.revisions[key[0]]}
                if not eligible or now-received > self.confirmation_window:
                    self._event("dismissed",now,reason="scene_changed_or_confirmation_expired")
                    self.pending = None
                    return
                if min(stamps) <= received or min(stamps)-max(first.stamps) < 1.:
                    return
                phase = "recheck"
            else:
                uncertain = any(not row["exact"] for row in guards.values())
                interval = self.suspect_interval if self.changed_since_request or uncertain else self.normal_interval
                if now-self.last_sent < interval:
                    return
                phase = "initial"
            req = _Request(phase,stamps,tuple(images),guards,dict(self.revisions),now)
            self.flight,self.last_sent = req,now
            self.changed_since_request = False
            self.requests.put_nowait(req)
            self._event("requested",now,phase=phase,source_stamps=list(stamps))

    def _collect(self, now):
        try:
            req,received,failed,candidates = self.results.get_nowait()
        except Empty:
            return
        if req is not self.flight:
            return
        self.flight = None
        timing = {"phase":req.phase,"source_stamps":list(req.stamps),"returned_at":received,
                  "latency_s":round(received-req.sent,4),
                  "result_age_s":round(received-min(req.stamps),4)}
        if (failed or not max(req.sent,max(req.stamps)) <= received <= now or now-min(req.stamps) > self.max_age or
                (req.phase == "recheck" and now-received > CORRECTION_LIFETIME) or
                not _fresh(self.last_stamps,now)):
            self._event("error" if failed else "expired",now,**timing)
            self.pending = None
            return
        stable = {key for key in candidates if req.revisions[key[0]]==self.revisions[key[0]]}
        if req.phase == "initial":
            if stable:
                self.pending = req,received,stable
                self._event("pending",now,candidates=[list(k) for k in sorted(stable)],**timing)
            else:
                self._event("reviewed",now,reason="no_stable_wrong_color",**timing)
            return
        pending,self.pending = self.pending,None
        if pending is None:
            return
        first,first_returned,initial = pending
        if now-first_returned > self.confirmation_window:
            self._event("expired",now,**timing)
            return
        matched = {key for key in (stable & initial)
                   if first.revisions[key[0]]==self.revisions[key[0]]}
        if not matched:
            self._event("dismissed",now,reason="new_images_do_not_confirm",**timing)
        for bowl,color in sorted(matched):
            guard = self.guards[bowl]
            visual = None
            if guard["minimum"].get(color,0):
                kind = "corroborated"
            elif guard["exact"]:
                kind = "local_conflict"
            else:
                visual = _witness(req.images,guard["center"],color)
                if not _unchanged(visual,self.last_images,guard["center"],color):
                    self._event("dismissed",now,reason="changed_or_unverifiable_images",bowl=bowl,color=color,**timing)
                    continue
                kind = "confirmed"
            self._event(kind,now,bowl=bowl,color=color,minimum=1,local_guard=guard,witness=visual,
                        first_source_stamps=list(first.stamps),first_returned_at=first_returned,
                        expires_at=min(received+CORRECTION_LIFETIME,min(req.stamps)+self.max_age),
                        **timing)

    def drain(self):
        with self.lock:
            if self.closed.is_set():
                return []
            self._collect(self.clock())
            out = list(self.events)
            self.events.clear()
            return out

    def close(self):
        with self.lock:
            self.closed.set()
            self.pending = self.flight = None
            self.last_images = None
            self.events.clear()
            try:
                self.requests.put_nowait(None)
            except Full:
                pass


def merged_inventory(scene, event, case, session, now, stamps, centers=None, *, images=None):
    """Return a new scene only for a live correction compatible with the raw frame.

    Call with the authenticated result for this session and the source stamps
    of the latest group. No confirmed totals, motion commands or cached counts
    are derived from the external opinion.
    """
    if case not in (4,6) or not isinstance(event,dict):
        return scene
    try:
        if (event["event"]!="confirmed" or event["case"]!=case or event["session"]!=session or
                type(event["minimum"]) is not int or event["minimum"]!=1):
            return scene
        b,c = event["bowl"],event["color"]
        if c not in ALLOWED[b]:
            return scene
        first = _timestamps(event["first_source_stamps"])
        second = _timestamps(event["source_stamps"])
        current = _timestamps(stamps)
        if not first or not second or not _fresh(current,now):
            return scene
        first_returned,returned,expires = event["first_returned_at"],event["returned_at"],event["expires_at"]
        if (not max(first)<=first_returned<min(second) or min(second)-max(first)<1. or
                first_returned-min(first)>MAX_SOURCE_AGE or returned-min(second)>MAX_SOURCE_AGE or
                not max(second)<=returned<=now<=expires<=returned+CORRECTION_LIFETIME or
                any(s<t for s,t in zip(current,second))):
            return scene
        raw = {k:v for k,v in scene.sources.items() if k != "bailian_recheck"}
        local = Case3Scene(raw,scene.grasps,scene.placements) if len(raw)!=len(scene.sources) else scene
        guard = _guards(local.report(),centers)[b]
        if (guard["exact"] or guard["minimum"].get(c,0) or not _same(event["local_guard"],guard) or
                scene.bowls[b].lower.get(c,0) or not _unchanged(event.get("witness"),images,guard["center"],c)):
            return scene
    except (KeyError,TypeError,AttributeError,ValueError):
        return scene
    confirmed = dict(scene.sources.get("bailian_recheck",{}))
    lower = dict(confirmed[b].lower) if b in confirmed else {}
    lower[c] = 1
    confirmed[b] = Reading(lower,False)
    return Case3Scene({**raw,"bailian_recheck":confirmed},scene.grasps,scene.placements)
