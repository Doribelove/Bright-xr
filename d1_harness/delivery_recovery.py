"""One-block recovery observations for the continuous D1 Case 4/6 session."""
import math

from case3_counts import BOWLS, COLORS, LABELS


GOALS = {name: (color, count) for name, color, count in BOWLS}
HOME = {color: name for name, color, _ in BOWLS}
FAULTS = {"wrong_color", "reviewed_wrong_color", "overflow"}


class DeliveryRecovery:
    """Emit a plan once; use fresh observations to verify its effect.

    The caller provides a Case3Scene.report() for each synchronized group. A
    fault comes from the local sustained-error gate or an accepted live review.
    table_available/table_released describe this plan's clear drop area and
    actual release of this block there. transfer_witness means one identified
    block was tracked from its named source to release at its named destination.
    The competition deadline and operator
    stop call stop() even when no new video group is available.
    """
    def __init__(self, case):
        if case not in (4, 6):
            raise ValueError("delivery recovery is available for Case 4 and 6")
        self.case = case
        self.active = False
        self.closed = False
        self.plan = None
        self.authorized = set()
        self.observed = {}
        self.last_stamp = None
        self.last_wait = None
        self.table_seen = False
        self.transfer_seen = False
        self.overflow_warned = {}

    def stop(self, reason="operator_stop"):
        if self.closed:
            return None
        self.closed = True
        self.active = False
        self.plan = None
        self.authorized.clear()
        self.observed.clear()
        return {"event":"timeout" if reason=="timeout" else "stopped", "reason":reason}

    def _stable(self, key, value, stamp):
        prior = self.observed.get(key)
        since, samples = prior[1:] if prior and prior[0]==value else (stamp, 0)
        self.observed[key] = value, since, samples+1
        return samples+1 >= 3 and stamp-since >= 1.0

    def _wait(self, reason):
        if self.last_wait == reason:
            return None
        self.last_wait = reason
        return {"event":"waiting", "reason":reason}

    def _finish(self, event):
        self.plan = None
        self.active = False
        self.authorized.clear()
        self.observed.clear()
        self.last_wait = None
        self.table_seen = False
        self.transfer_seen = False
        self.overflow_warned.clear()
        return event

    def _additional_overflow(self,stamp,bowls):
        plan = self.plan
        for name,(wanted,quota) in GOALS.items():
            counts,exact = bowls[name]
            count = counts.get(wanted,0)
            if name==plan["source"] and wanted==plan["color"]:
                quota = max(quota,plan["source_minimum"])
            extra = count if count>quota else 0
            if not self._stable(("additional_overflow",name),extra,stamp):
                continue
            if extra and self.overflow_warned.get(name)!=extra:
                self.overflow_warned[name]=extra
                return {"event":"additional_fault","reason":"overflow","source":name,
                        "color":wanted,"minimum":extra,"source_s":stamp}
            if not extra and exact:
                self.overflow_warned.pop(name,None)
        return None

    def _verify(self, stamp, bowls, table_released, transfer_witness):
        plan = self.plan
        src, dst, color = plan["source"], plan["destination"], plan["color"]
        self.transfer_seen |= transfer_witness is True
        alert = self._additional_overflow(stamp,bowls)
        if alert:
            return alert
        observed = tuple(counts.get(color,0) if exact else None for counts,exact in bowls.values())
        if None in observed:
            self.observed.pop("postcondition",None)
            return self._wait("postcondition_occluded")
        source = bowls[src][0].get(color,0)
        other = "mint" if src=="yellow" else "yellow"
        other_count = bowls[other][0].get(color,0)
        minimum_after = plan["source_minimum"]-1
        if source<minimum_after or (plan["source_exact"] and source!=minimum_after):
            self.table_seen = False
            self.observed.pop("postcondition",None)
            return None
        if not plan["source_exact"] and not self.transfer_seen:
            self.observed.pop("postcondition",None)
            return self._wait("source_was_only_a_lower_bound")
        if dst=="table":
            # Both bowls have to be readable. Seeing a block disappear from
            # the source alone is insufficient evidence for a table release.
            if other_count != plan["other_before"]:
                self.table_seen = False
                self.observed.pop("postcondition",None)
                return self._wait("other_bowl_changed")
            self.table_seen |= table_released is True
            if not self.table_seen:
                return self._wait("table_release_unverified")
        elif other_count != plan["other_before"]+1:
            self.observed.pop("postcondition",None)
            return self._wait("destination_not_confirmed")
        if self._stable("postcondition",observed,stamp):
            return self._finish({**plan,"event":"verified","verified_source_s":stamp})
        return None

    def update(self, stamp, report, *, fault=None, bowl=None, color=None,
               table_available=False, table_released=False, transfer_witness=False):
        if (self.closed or not math.isfinite(stamp) or
                self.last_stamp is not None and stamp<=self.last_stamp):
            return None
        if self.last_stamp is not None and stamp-self.last_stamp > 1.2:
            self.observed.clear()
            self.authorized.clear()
            self.table_seen = False
            self.transfer_seen = False
        self.last_stamp = stamp
        bowls = {}
        for name in GOALS:
            row = report.get(name,{})
            counts = row.get("minimum",{})
            if not isinstance(counts,dict) or any(c not in COLORS or type(n) is not int or n<0 for c,n in counts.items()):
                counts,exact = {}, False
            else:
                exact = row.get("exact") is True
            bowls[name] = counts,exact
        if self.plan:
            return self._verify(stamp,bowls,table_released,transfer_witness)

        candidates = {}
        certain = {}
        for name,(counts,exact) in bowls.items():
            wanted, quota = GOALS[name]
            for c in COLORS:
                n = counts.get(c,0)
                certain[name,c] = self._stable(("count",name,c),(exact,n),stamp) and exact
                is_wrong = c!=wanted and n>0
                is_extra = c==wanted and n>quota
                if is_wrong or is_extra:
                    candidates[name,c] = "wrong_color" if is_wrong else "overflow"
                # Use presence of the particular error, including its current
                # minimum, independently of a change in another bowl's count.
                self._stable(("fault",name,c), n if is_wrong or is_extra else 0, stamp)
        if fault in FAULTS:
            self.active = True
            reason = "wrong_color" if fault=="reviewed_wrong_color" else fault
            for key,current in candidates.items():
                if current==reason and (bowl is None and color is None or key==(bowl,color)):
                    self.authorized.add(key)
        self.authorized.intersection_update(candidates)
        if not self.active:
            return None
        if not candidates and all(exact for _,exact in bowls.values()):
            if self._stable("clear",True,stamp):
                return self._finish({"event":"cleared","reason":"fault_cleared_without_plan","verified_source_s":stamp})
        else:
            self.observed.pop("clear",None)

        for src,c in sorted(self.authorized):
            if c not in ("red","blue","green","orange"):
                continue
            count,since,samples = self.observed["fault",src,c]
            witnessed = fault in FAULTS and (bowl,color)==(src,c)
            if not witnessed and (stamp-since < 1.0 or samples<3):
                continue
            other = "mint" if src=="yellow" else "yellow"
            if not certain[other,c]:
                continue
            other_count = bowls[other][0].get(c,0)
            dst = other if HOME.get(c)==other and other_count<GOALS[other][1] else "table"
            if dst=="table" and table_available is not True:
                continue
            destination = LABELS[dst] if dst in LABELS else "已确认的桌面空位"
            instruction = f"只从{LABELS[src]}取出一块{COLORS[c]}色积木，放到{destination}并松开。"
            if c=="orange" and self.case==6:
                instruction += "桌面上的橙色积木保持原位。"
            self.plan = {"event":"plan","source":src,"color":c,"destination":dst,
                         "source_minimum":count,"source_exact":bowls[src][1],
                         "other_before":other_count,"source_s":stamp,
                         "reason":candidates[src,c],"instruction":instruction,
                         "orange_was_in_bowl": self.case==6 and c=="orange"}
            self.last_wait = None
            return self.plan.copy()
        return self._wait("await_identified_block_counts_or_clear_drop_area")
