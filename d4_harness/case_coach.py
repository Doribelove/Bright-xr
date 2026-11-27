"""Per-grip coaching for a single D4 fold. Outputs are observations and local work orders."""

WORK_ORDERS = {
    "夹角": "两爪各夹同一条边的一个角尖，一起提起。",
    "翻边": "保持夹持，把手中的两个角分别翻向对边对应的角。",
    "放下": "把上层贴到下层，两边落稳后松开双爪。",
}


class CaseCoach:
    def __init__(self):
        self.ready = False
        self.active = False
        self.had_wrong_grip = False
        self.attempt = 0
        self.last_closed = [None, None]
        self.was_open = [False, False]
        self.opened_at = [None, None]
        self.pending = {}
        self.observation = None
        self.candidate = False
        self.was_bunched = False
        self.saw_turn = False
        self.transfer_seen = False
        self.open_after_transfer = False

    def confirmed(self, key, t, signal, duration=.35):
        if not signal:
            self.pending.pop(key, None)
            return False
        first, last = self.pending.get(key, (t, t))
        if t - last > .65:
            first = t
        self.pending[key] = (first, t)
        return t - first >= duration

    def update(self, t, row, cloth):
        events = []
        h = row["evidence"]["head"]
        wrists = [row["evidence"][key] for key in ("left", "right")]
        self.ready |= row["motion_phase"] == "已见平铺" or cloth.get("flat_reference") is True
        for i, wrist in enumerate(wrists):
            jaw = wrist.get("jaw_state")
            if jaw in ("open", "partial"):
                self.was_open[i] = True
                if jaw == "open":
                    self.opened_at[i] = t
            elif jaw == "closed" and self.was_open[i] and wrist.get("cloth_near") is True:
                self.last_closed[i] = t
                self.was_open[i] = False
        recent_grip = any(v is not None and t-v <= 2.0 for v in self.last_closed)
        near = h.get("grippers_clear") is False or cloth.get("clear") is False
        if self.ready and not self.active and not self.candidate and recent_grip and near:
            self.active = True
            self.attempt += 1
            self.was_bunched = False
            self.observation = None
            self.had_wrong_grip = False
            self.saw_turn = False
            self.transfer_seen = False
            self.open_after_transfer = False
            self.opened_at = [None, None]

        def mark(code, label):
            if self.observation != label:
                self.observation = label
                events.append((code, label))

        if self.active:
            self.had_wrong_grip |= "side_grip" in row["events"]
            if not self.transfer_seen and self.confirmed("asym", t, cloth.get("partial_lift") is True and cloth.get("asymmetric") is True):
                side = {"left": "左侧", "right": "右侧"}.get(cloth.get("side"), "一侧")
                mark("uneven_pickup", side + "布边被带动，两角共同提起待确认")
            if cloth.get("bilateral_transfer") is True and not self.transfer_seen:
                self.transfer_seen = True
                direction = "近边向远边" if cloth.get("transfer_direction") == "near_to_far" else "远边向近边"
                mark("observed_transfer", "双侧持布，" + direction + "移动")
            if cloth.get("bilateral_turn") is True and not self.saw_turn:
                self.saw_turn = True
                mark("observed_turn", "两侧夹点已向对侧翻过，到边待核")
            if "turn" in row["events"]:
                self.saw_turn = True
            both_open = all(w.get("jaw_state") == "open" for w in wrists)
            released = self.confirmed("open", t, both_open, .20)
            if (self.transfer_seen or self.saw_turn) and not self.open_after_transfer and released:
                self.open_after_transfer = True
                mark("observed_release", "翻动后双腕已张开，等待布层落稳")
            withdrawn = all(w.get("valid") for w in wrists) and cloth.get("clear") is True
            if self.confirmed("bunch", t, withdrawn and cloth.get("bunched") is True, .50):
                self.active = False
                self.was_bunched = True
                self.last_closed = [None, None]
                mark("bunched_release", "双爪撤开，布有卷皱，回看取角")
            elif self.confirmed("folded", t, withdrawn and cloth.get("compact_fold_like") is True
                                and all(v is not None and t-v < 12 for v in self.opened_at), .50):
                self.active = False
                self.candidate = True
                mark("first_fold_candidate", "双爪撤开，出现半幅折层，保留本轮首折候选")
        if "discontinuity" in row["events"] and not self.candidate:
            self.__init__()

        stage = row["stage"]
        hint = WORK_ORDERS.get(stage, "本次结束，复核录像。")
        if self.was_bunched:
            hint = "两爪已离开，记录卷皱位置；重新取角须从当前布形判断。"
        elif self.candidate:
            hint = "保留这次落桌画面，核对两层边线和四角，停止本次一折工单。"
        elif self.open_after_transfer:
            hint = "翻后已松手，保留此时布形核对首折，结束本轮动作。"
        elif self.saw_turn:
            hint = "已翻向对侧，核对两角和下层对应位置，记录首次松手。"
        elif self.transfer_seen:
            hint = "双侧布边正在移动，分别核对两侧到边情况。"
        elif self.active and self.had_wrong_grip and stage == "夹角":
            hint = "查看伸出夹点的角尖；两侧角尖夹持未确认前，保留取角工单。"
        observed = ("首折候选" if self.candidate else "放下" if self.saw_turn or self.open_after_transfer
                    else "翻边" if self.transfer_seen else "夹角")
        row["work_order"] = {"stage": stage, "observed_stage": observed, "text": WORK_ORDERS.get(stage),
                             "attempt": self.attempt, "observation": self.observation,
                             "hint": hint, "first_fold_candidate": self.candidate}
        row["evidence"]["cloth_motion"] = cloth
        if self.observation and stage != "完成" and row["motion_phase"] in ("等待平铺起点", "已见平铺"):
            row["motion_phase"] = self.observation
            row["decision"] = hint
        elif self.ready and stage == "夹角" and row["motion_phase"] == "等待平铺起点":
            row["motion_phase"] = "取角中，两侧夹持待确认" if self.active else "已见平铺"
        if events:
            row["events"].extend(code for code, _ in events)
            row["event"] = "；".join(filter(None, (row["event"], *(label for _, label in events))))
        return row
