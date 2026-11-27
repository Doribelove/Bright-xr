"""Read-only D4 Case 1 observer. There is no robot or model client in this module."""

from math import isfinite
import cv2

from head import HeadObserver
from wrist import WristObserver
from case_coach import CaseCoach
from cloth_motion import ClothMotion


INSTRUCTION = "把方巾对折一次。"
EVENT_TEXT = {
    "side_grip": "双爪已闭合，夹点落在侧边",
    "lift": "两爪持布，布边抬起",
    "turn": "布边已向对侧翻过",
    "release": "翻后两爪已松开",
    "settle": "释放后折层留在桌面",
    "to_flip": "同边两角夹起，切到翻边",
    "to_place": "两侧到达对应边，切到放下",
    "complete": "释放后折层稳定，本次结束",
    "lost_grasp": "到边前失去夹持，结束本次跟踪",
    "lost_alignment": "释放前再次看到两边错位，回到翻边",
    "grip_conflict": "已确认的取角与后续夹持画面冲突，需复核",
    "discontinuity": "视觉证据中断，需重新观察平铺起点",
}
MOTION = ("等待平铺起点", "已见平铺", "持布抬起", "已向对侧翻过", "翻后已松开", "折层已落桌", "翻过前失去夹持")
GAP_RESET = 2.25


class PhaseTracker:
    """Fuse camera observations in time order. One instance represents one attempt."""

    def __init__(self):
        self.stage = "夹角"
        self.motion = 0
        self.last_time = None
        self.last_triplet = None
        self._reset_history()

    def _reset_history(self):
        self.pending = {}
        self.corner_at = None
        self.saw_open = [False, False]
        self.last_material = [None, None]
        self.aligned_at = None
        self.release_aligned = False
        self.wrong_grip = False

    def _sustained(self, name, t, condition, dwell=.30):
        if not condition:
            self.pending.pop(name, None)
            return False
        first, last, count = self.pending.get(name, (t, t, 0))
        if t - last > .70:
            first, count = t, 0
        self.pending[name] = (first, t, count + 1)
        return count + 1 >= 2 and t - first >= dwell

    def _interrupt(self):
        tracking = self.motion > 0 or self.stage in ("翻边", "放下")
        if self.stage not in ("完成", "需复核"):
            self.stage, self.motion = "夹角", 0
        self._reset_history()
        self.last_triplet = None
        return tracking and self.stage not in ("完成", "需复核")

    def step(self, t, head, left, right, *, triplet_present=None):
        if not isfinite(t) or (self.last_time is not None and t <= self.last_time):
            raise ValueError("需要严格递增的有限时间戳")
        events = []
        if self.last_time is not None and t - self.last_time > GAP_RESET:
            if self._interrupt():
                events.append("discontinuity")
        if self.last_triplet is not None and t - self.last_triplet > GAP_RESET:
            if self._interrupt():
                events.append("discontinuity")
        self.last_time = t
        all_valid = all(bool(v.get("valid")) for v in (head, left, right))
        if triplet_present is None:
            triplet_present = all_valid
        if triplet_present:
            self.last_triplet = t
        wrists = (left, right)
        jaws = tuple(w.get("jaw_state") for w in wrists)
        for i, w in enumerate(wrists):
            if w.get("valid") and jaws[i] == "open":
                self.saw_open[i] = True
                self.corner_at = None
                self.last_material[i] = None
            elif w.get("cloth_near") is True or w.get("cloth_tracks_jaw") is True:
                self.last_material[i] = t
        if not all_valid:
            return self._result(events, "等待主视角和两路可辨夹口", head, left, right)

        opened = jaws == ("open", "open")
        shut = jaws == ("closed", "closed")
        held = all(self.saw_open) and shut and all(
            hit is not None and t - hit <= .85 for hit in self.last_material
        )
        if self.motion == 0 and self._sustained("flat", t, head.get("grippers_clear") is True and head.get("flat") is True):
            self.motion = 1
        lifted = held and head.get("lifted") is True
        if self.motion == 1 and self._sustained("lift", t, lifted):
            self.motion = 2
            events.append("lift")

        wrist_geometry = tuple(w.get("contact_geometry") for w in wrists)
        head_geometry = head.get("grip_geometry")
        veto = ("edge" in wrist_geometry or head_geometry == "edge" or head.get("same_edge") is False)
        if opened and self.motion < 2:
            self.wrong_grip = False
        if self._sustained("side_grip", t, shut and veto, dwell=.15) and not self.wrong_grip:
            self.wrong_grip = True
            if self.motion in (1, 2):
                events.append("side_grip")
            if self.stage in ("翻边", "放下"):
                self.stage = "需复核"
                events.append("grip_conflict")
        if veto or not shut:
            self.corner_at = None
        # Wrist corners identify tips locally. The wide view resolves whether
        # those tips are adjacent and on the same edge of the square.
        pair = (held and not veto and not self.wrong_grip and head.get("same_edge") is True
                and (wrist_geometry == ("corner", "corner") or head_geometry == "corner"))
        if self._sustained("corners", t, pair, dwell=.15):
            self.corner_at = t
        if (self.stage == "夹角" and self.motion == 2 and lifted and self.corner_at is not None
                and t - self.corner_at <= 1.5):
            self.stage = "翻边"
            events.append("to_flip")

        # This is visible turnover, including a turnover made with side grips.
        # Alignment and permission to place are assessed separately below.
        if self.motion == 2 and self._sustained("turn", t, shut and head.get("traversed") is True):
            self.motion = 3
            events.append("turn")
        if (self.stage == "翻边" and self.motion == 3 and self._sustained(
                "align", t, held and head.get("near_target") is True)):
            self.stage = "放下"
            self.aligned_at = t
            events.append("to_place")
        if self.stage == "放下":
            if held and head.get("near_target") is True:
                self.aligned_at = t
            if head.get("near_target") is False and shut:
                self.aligned_at = None
                self.pending.pop("align", None)
                self.stage = "翻边"
                events.append("lost_alignment")
        if self.motion == 3 and self._sustained("release", t, opened):
            self.motion = 4
            events.append("release")
            self.release_aligned = self.aligned_at is not None and t - self.aligned_at <= 1.8
            if self.stage == "放下" and not self.release_aligned:
                self.stage = "需复核"
        if self.stage == "翻边" and self._sustained("premature", t, "open" in jaws):
            self.stage = "需复核"
            events.append("lost_grasp")
        if self.motion == 2 and self._sustained("drop", t, "open" in jaws):
            if self.stage != "需复核":
                self.stage = "需复核"
                events.append("lost_grasp")
            self.motion = 6
        # A terminal-only recording cannot reach this gate. The complete fold
        # must have been preceded by a tracked lift, turnover and release.
        if self.motion == 4 and self._sustained(
                "settled", t, head.get("compact") is True and head.get("grippers_clear") is True, dwell=.65):
            self.motion = 5
            events.append("settle")
            if self.stage == "放下" and self.release_aligned:
                self.stage = "完成"
                events.append("complete")

        if self.stage == "完成":
            decision = "已观察到一次对折，结束。"
        elif self.stage == "需复核":
            decision = "夹持或到边证据已中断，保留录像复核。"
        elif self.stage == "夹角" and self.motion >= 2:
            decision = ("已提布，曾观测到夹在侧边，同边两角条件未满足。"
                        if self.wrong_grip else "已提布，同边两个角尖的夹持证据不足。")
        elif self.stage == "夹角":
            decision = "等待双腕夹持同边角尖，且主视角看见提布。"
        elif self.stage == "翻边":
            decision = "保持翻边阶段，等待上层两角分别到达对应底角。"
        else:
            decision = "等待双爪松开、退出，且折层稳定留在桌面。"
        return self._result(events, decision, head, left, right)

    def _result(self, events, decision, head, left, right):
        return {"instruction": INSTRUCTION, "stage": self.stage, "motion_phase": MOTION[self.motion],
                "event": "；".join(EVENT_TEXT[e] for e in events) or None, "events": events,
                "decision": decision, "evidence": {"head": head, "left": left, "right": right}}


class Observer:
    """update(t, head, left, right) takes a synchronized BGR triplet; missing views are None."""

    def __init__(self):
        self.phases = PhaseTracker()
        self._new_cameras()
        self.last_complete = None
        self.episode = 1
        self.empty_after_trial = False

    def _new_cameras(self):
        self.head = HeadObserver()
        self.left = WristObserver("left")
        self.right = WristObserver("right")
        self.cloth = ClothMotion()
        self.coach = CaseCoach()
        self.mirror = None

    def _wide_view(self, head, cloth):
        marker = cloth.get("metrics", {}).get("loop_xy_tilt")
        if self.mirror is None and marker and cloth.get("flat_reference") is True and marker[1] < .30:
            if marker[0] < .28 or marker[0] > .72:
                self.mirror = marker[0] < .28
                if self.mirror:
                    self.head = HeadObserver(allow_upright=True)
        if self.mirror is not True or getattr(head, "ndim", 0) != 3:
            return self.head.update(head)
        result = self.head.update(cv2.flip(head, 1))
        def undo(point):
            return None if point is None else [639 - point[0], point[1]]
        corners = result.get("corners_px")
        if corners:
            for prefix in ("near_", "far_"):
                a, b = prefix + "left", prefix + "right"
                corners[a], corners[b] = undo(corners[b]), undo(corners[a])
        m = result["metrics"]
        if "tip_left" in m:
            m["tip_left"], m["tip_right"] = undo(m["tip_right"]), undo(m["tip_left"])
        if "tip_left_depth" in m:
            m["tip_left_depth"], m["tip_right_depth"] = m["tip_right_depth"], m["tip_left_depth"]
        if "tip_to_near_corner_relative" in m:
            m["tip_to_near_corner_relative"].reverse()
        return result

    def update(self, t, head, left, right):
        if self.last_complete is not None and t - self.last_complete > GAP_RESET:
            self._new_cameras()
            self.last_complete = None
        wrists = (self.left.update(left), self.right.update(right))
        cloth = self.cloth.update(t, head, *wrists)
        if self.coach.attempt and cloth.get("workspace_empty") is True:
            self.empty_after_trial = True
        if self.empty_after_trial and cloth.get("flat_reference") is True:
            self._new_cameras()
            self.phases = PhaseTracker()
            self.empty_after_trial = False
            self.episode += 1
            wrists = (self.left.update(left), self.right.update(right))
            cloth = self.cloth.update(t, head, *wrists)
        observations = (self._wide_view(head, cloth), *wrists)
        present = all(frame is not None for frame in (head, left, right))
        if present:
            self.last_complete = t
        row = self.phases.step(t, *observations, triplet_present=present)
        result = self.coach.update(t, row, cloth)
        result["episode"] = self.episode
        return result
