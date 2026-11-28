"""Synchronised Case 3 bowl counts. A cube visible in two views counts once."""

from collections import Counter
from dataclasses import asdict, dataclass, field


BOWLS = (("yellow", "red", 2), ("mint", "blue", 1))
LABELS = {"yellow":"黄碗", "mint":"薄荷绿碗"}
COLORS = {"red":"红", "blue":"蓝", "green":"绿", "orange":"橙", "purple":"紫"}


def tally(counts):
    return "、".join(f"{counts[c]}{COLORS[c]}" for c in COLORS if counts.get(c)) or "空"


@dataclass
class Reading:
    lower: dict
    exact: bool


class Case3Scene:
    def __init__(self, sources, grasps, placements=None):
        self.sources = sources
        self.grasps = grasps
        self.placements = placements or {}
        self.bowls = {}
        for name, _, _ in BOWLS:
            readings = [s[name] for s in sources.values() if name in s]
            lower = Counter()
            for reading in readings:
                lower |= Counter(reading.lower)
            precise = [r for r in readings if r.exact]
            exact = bool(precise) and all(Counter(r.lower) == lower for r in precise)
            # When the head explicitly sees an unresolved pile, one apparent
            # lower count from one side cannot establish the full stack height.
            head = sources.get("head", {}).get(name)
            if head is not None and not head.exact and len(precise) < 2:
                exact = False
            self.bowls[name] = Reading(dict(lower), exact)

    @classmethod
    def from_views(cls, view, wrist_images=(), *, read_grippers=True, case4_head=None,
                   correction_head=None):
        head = {}
        for (name, _, _), bowl in zip(BOWLS, (view.yellow, view.mint)):
            if bowl is not None and bowl.readable and bowl.coverage >= .82:
                known = [c for c in bowl.cubes if c not in ("cluster", "uncertain")]
                head[name] = Reading(dict(Counter(known)), len(known) == len(bowl.cubes))
        if case4_head is not None:
            from case3_wrist_bowls import case4_mint_red_visible
            mint = head.get("mint")
            if (mint is None or not mint.lower.get("red")) and case4_mint_red_visible(case4_head):
                minimum = dict(mint.lower) if mint is not None else {}
                minimum["red"] = 1
                head["mint"] = Reading(minimum, False)
        sources = {"head": head}
        if correction_head is not None:
            from case3_wrist_bowls import mint_interior_minimum
            visible = mint_interior_minimum(correction_head)
            if visible:
                sources["head_mint_interior"] = {"mint": Reading(visible, False)}
        grasps = {}
        placements = {}
        if wrist_images:
            from case3_placement import placement_reading
            from case3_wrist import read_grasp
            from case3_wrist_bowls import wrist_counts
            from rsi_vision import decode_image
            for hand, image in zip(("left","right"), wrist_images):
                try:
                    frame = decode_image(image) if isinstance(image,bytes) else image
                except ValueError:
                    if read_grippers:
                        raise
                    continue
                sources[hand] = wrist_counts(frame)
                if read_grippers:
                    grasps[hand] = read_grasp(frame)
                    placement = placement_reading(frame)
                    if placement is not None:
                        placements[hand] = placement
        return cls(sources, grasps, placements)

    def placement_report(self):
        return {hand:asdict(placement) for hand,placement in self.placements.items()}

    def stock(self):
        counts = []
        for name, color, quota in BOWLS:
            reading = self.bowls[name]
            if any(c != color and n > 0 for c,n in reading.lower.items()):
                return None, "碗中出现错误颜色"
            count = reading.lower.get(color, 0)
            if count > quota:
                return None, "库存超量"
            counts.append(count if reading.exact else None)
        if None in counts:
            return None, "碗沿遮挡或数量未确认"
        return tuple(counts), None

    def report(self):
        return {name: {"minimum": r.lower, "exact": r.exact,
                       "total": sum(r.lower.values()) if r.exact else None,
                       "views": {s: {"minimum": v[name].lower, "exact": v[name].exact}
                                 for s,v in self.sources.items() if name in v}}
                for name,r in self.bowls.items()}

    def describe(self):
        parts = []
        for name, label in LABELS.items():
            r = self.bowls[name]
            if r.exact:
                parts.append(f"{label} {tally(r.lower)}")
            elif r.lower:
                parts.append(f"{label} 至少{tally(r.lower)}，总数待确认")
            else:
                parts.append(f"{label} 数量待确认")
        return " / ".join(parts)


@dataclass
class _BowlHistory:
    counts: dict | None = None
    confirmed_at: float | None = None
    state: str = "pending"
    minimum: dict = field(default_factory=dict)
    stable_minimum: dict = field(default_factory=dict)
    minimum_since: float = 0.
    exact_since: float | None = None
    uncertain_since: float | None = None

    def update(self, stamp, reading, gap):
        minimum = {c:n for c,n in reading.lower.items() if n}
        if gap or self.minimum != minimum:
            self.minimum_since = stamp
            self.exact_since = None
            self.stable_minimum = {}
        self.minimum = minimum
        if stamp-self.minimum_since >= 1:
            self.stable_minimum = minimum.copy()
        if not reading.exact:
            self.exact_since = None
            self.state = "obscured"
        else:
            if self.exact_since is None:
                self.exact_since = stamp
            if stamp-self.exact_since >= 1:
                self.counts = minimum.copy()
                self.confirmed_at = stamp
                self.state = "confirmed"
            else:
                self.state = "pending" if self.counts is None else "changing"
        if self.state == "confirmed":
            self.uncertain_since = None
        elif self.uncertain_since is None or gap:
            self.uncertain_since = stamp


class StableStockDisplay:
    """Independent source-time history per bowl, including decreases after removal."""

    def __init__(self):
        self.bowls = {name:_BowlHistory() for name in LABELS}
        self.last = None
        self.announcements = {}

    def update(self, stamp, scene):
        if self.last is not None and stamp <= self.last:
            return False
        gap = self.last is None or stamp-self.last > .65
        self.last = stamp
        changed = False
        for name, bowl in self.bowls.items():
            before = (bowl.state,bowl.counts,bowl.stable_minimum)
            bowl.update(stamp,scene.bowls[name],gap)
            changed |= before != (bowl.state,bowl.counts,bowl.stable_minimum)
        return changed

    def report(self, now):
        stale = self.last is not None and now-self.last > 2
        return {name: {"state":"stale" if stale else b.state,
                       "counts":b.counts, "confirmed_source_s":b.confirmed_at,
                       "visible_minimum":{} if stale else b.minimum,
                       "stable_minimum":{} if stale else b.stable_minimum}
                for name,b in self.bowls.items()}

    def confirmed_changes(self):
        """Announce settled values once; raw frame-by-frame noise stays in the journal."""
        changes = []
        for name,b in self.bowls.items():
            if b.state == "confirmed":
                key = ("exact",b.counts)
                value = tally(b.counts)
            elif b.state == "obscured" and b.stable_minimum:
                key = ("lower",b.stable_minimum)
                value = "至少" + tally(b.stable_minimum) + "，总数待确认"
            elif (b.uncertain_since is not None and self.last-b.uncertain_since >= 1
                  and self.last-b.minimum_since >= 1):
                key = ("unknown",b.counts)
                value = "总数待确认"
                if b.counts is not None:
                    value += "，上次确认" + tally(b.counts)
            else:
                continue
            if self.announcements.get(name) != key:
                changes.append(f"{LABELS[name]} {value}")
                self.announcements[name] = key
        return changes

    def describe(self, now):
        parts = []
        for name,r in self.report(now).items():
            if r["state"] == "confirmed":
                status = tally(r["counts"])
            else:
                status = {"pending":"待确认", "changing":"读数变化，待确认",
                          "obscured":"遮挡或叠块，待确认", "stale":"画面已过期"}[r["state"]]
                if r["stable_minimum"]:
                    status += "，可见至少" + tally(r["stable_minimum"])
                if r["counts"] is not None:
                    age = max(0,now-r["confirmed_source_s"])
                    status += f"，{age:.1f} 秒前确认{tally(r['counts'])}"
            parts.append(f"{LABELS[name]} {status}")
        return " / ".join(parts)
