"""D1 tabletop orders and deterministic observation rules. No network dependencies."""

from dataclasses import dataclass
from collections import Counter, deque
import json
import math
import pkgutil
from case3_counts import BOWLS, Case3Scene


CASES = json.loads(pkgutil.get_data(__name__, "official_d1.json").decode())
CASE3_ACTIVE_FRAME_INTERVAL = 0.10


@dataclass(frozen=True)
class Step:
    name: str
    instruction: str
    initial: tuple
    target: tuple
    deliver: bool = False


def steps(case, *, recover=False):
    official = CASES[str(case)]["instruction"]
    if recover:
        if case not in (4, 6):
            raise ValueError("错放和超量纠正仅支持 D1 Case 4、6")
        policy = (
            "每次只夹一块，松开后看两碗。黄碗有两红就停止补红，薄荷绿碗有一蓝就停止补蓝。"
            "碗里有错色或多出的积木时，先从碗中夹出一块。红块移到缺红的黄碗，蓝块移到缺蓝的薄荷绿碗。"
            "对应碗已够数，或夹出的是其他颜色，就把这一块放回桌面左侧原积木区的空处。"
            "放稳松爪，再核对两碗，只补缺的。黄碗只有两红、薄荷绿碗只有一蓝时，才端绿碗入框，放稳松手。"
        )
        if case == 6:
            policy += "桌面上的橙块留在原位。"
        return [Step("分装、纠错与交付", official + policy, (0, 0), (2, 1), True)]
    if case in (1, 2):
        return [Step("入黄碗", official, (0, 0), (1, 0))]
    if case == 3:
        return [Step("分装", official, (0, 0), (2, 1))]
    if case in (4, 6):
        return [Step("分装与交付", official, (0, 0), (2, 1), True)]
    carry = "把装有一块蓝积木的薄荷绿碗端到右前方胶带框内，放稳松开，积木留在碗内。"
    delivery = Step("交付", carry, (2, 1), (2, 1), True)
    if case == 5:
        return [
            Step("裁判干扰前", "把两块红积木放进黄碗，再松开并退开夹爪。其余物品留在原位。", (0, 0), (2, 0)),
            Step("干扰后补回并分装", "把裁判从黄碗移回桌面的那块红积木补回黄碗，再把一块蓝积木放进薄荷绿碗。放稳后松开退爪。", (1, 0), (2, 1)),
            delivery,
        ]
    raise ValueError("D1 Case 编号为 1 到 6")


def case3_stock(view, limits=(2, 1)):
    """A known wrong block is evidence even if a neighbour cannot be counted."""
    counts, faults = [], []
    for index,(bowl,color,limit) in enumerate(zip((view.yellow,view.mint), ("red","blue"), limits)):
        if bowl is None or not bowl.readable or bowl.coverage < .82:
            counts.append(None)
            continue
        cubes = bowl.cubes
        ambiguous = any(c in ("cluster","uncertain") for c in cubes)
        if any(c not in (color,"cluster","uncertain") for c in cubes):
            faults.append((index, "wrong_color"))
        if cubes.count(color) > limit:
            faults.append((index, "overflow"))
        counts.append(None if ambiguous else cubes.count(color))
    return tuple(counts), faults


def inventory(view, single, limits=None):
    """Return (verified counts, ambiguity/fault). An obscured bowl has unknown inventory."""
    if limits is not None:
        counts, faults = case3_stock(view, limits)
        if faults:
            return None, "碗中出现错误颜色" if faults[0][1] == "wrong_color" else "库存超量"
        if None in counts:
            return None, "碗沿遮挡或颜色不确定"
        return counts, None
    bowls = [(view.yellow, "red")]
    if not single or view.mint is not None:
        bowls.append((view.mint, "blue"))
    counts = []
    for bowl, color in bowls:
        if bowl is None or not bowl.readable or bowl.coverage < .82 or any(
                cube in ("cluster", "uncertain") for cube in bowl.cubes):
            return None, "碗沿遮挡或颜色不确定"
        if any(cube != color for cube in bowl.cubes):
            return None, "碗中出现错误颜色"
        counts.append(len(bowl.cubes))
    return tuple((counts + [0])[:2]), None


class Stable:
    """Require distinct source frames with continuous timing and stationary bowl centres."""

    def __init__(self, duration=1.0):
        self.duration = duration
        self.reset()

    def reset(self):
        self.first = self.last = None
        self.centres = ()
        self.samples = 0

    def update(self, stamp, centres, matches):
        if not matches:
            self.reset()
            return False
        if self.last is not None and stamp <= self.last:
            return False
        if (self.last is None or stamp - self.last > .65 or len(centres) != len(self.centres)
                or any(math.dist(a,b) > .015 for a,b in zip(centres,self.centres))):
            self.first, self.centres, self.samples = stamp, centres, 0
        self.last = stamp
        self.samples += 1
        return self.samples >= 3 and stamp - self.first >= self.duration


class DestinationApproach:
    """Track an uninterrupted held-cube approach in one moving wrist view."""

    def __init__(self):
        self.tracks = {hand:deque() for hand in ("left","right")}
        self.last = None
        self.reason = None

    def update(self, stamp, scene):
        self.reason = None
        if self.last is not None and stamp <= self.last:
            return None
        gap = self.last is None or stamp-self.last > .65
        self.last = stamp
        for hand, track in self.tracks.items():
            reading = scene.placements.get(hand)
            if gap:
                track.clear()
            if (reading is None or (reading.cube,reading.bowl) not in
                    (("blue","yellow"),("red","mint"))
                    or scene.grasps.get(hand) not in (None,reading.cube)):
                track.clear()
                continue
            if track and track[-1][1].cube != reading.cube:
                track.clear()
            while track and stamp-track[0][0] > 2:
                track.popleft()
            track.append((stamp,reading))
            if len(track) < 3:
                continue
            previous = track[-2][1]
            # Two distinct projections inside the rim, with continued motion
            # into the bowl and a growing apparent rim, rule out a single crossing.
            if (previous.distance > 1 or reading.distance > 1 or
                    reading.distance > previous.distance or reading.diameter < .95*previous.diameter):
                continue
            for t, start in track:
                if stamp-t >= .5 and start.distance >= 1.2 and reading.diameter >= 1.15*start.diameter:
                    self.reason = {"hand":hand, "cube":reading.cube, "bowl":reading.bowl,
                                   "first_source_s":t, "last_source_s":stamp,
                                   "first_distance":start.distance, "last_distance":reading.distance,
                                   "diameter_ratio":reading.diameter/start.diameter}
                    return "wrong_destination_"+reading.cube
        return None


class Case3Gate:
    """Use continuous source-time evidence from the same bowl for each decision."""

    def __init__(self):
        self.windows = {}
        self.empty_windows = {}
        self.opened = {}
        self.destination = DestinationApproach()

    def update(self, stamp, view, scene=None, *, motion=True):
        if scene is None:
            scene = Case3Scene.from_views(view)
        if motion:
            approach = self.destination.update(stamp,scene)
            if approach:
                return approach
        counts, _ = scene.stock()
        evidence = {}
        for name, color, quota in BOWLS:
            for camera, readings in scene.sources.items():
                if name not in readings:
                    continue
                lower = readings[name].lower
                if any(c != color and n > 0 for c,n in lower.items()):
                    evidence[("wrong_color", name, camera)] = ()
                if lower.get(color, 0) > quota:
                    evidence[("overflow", name, camera)] = ()

            for hand, grasp in (scene.grasps.items() if motion else ()):
                pair = (hand,color)
                quota_visible = any(readings[name].lower.get(color,0) >= quota
                                    for camera,readings in scene.sources.items()
                                    if camera != hand and name in readings)
                if pair not in self.empty_windows:
                    self.empty_windows[pair] = Stable(.5)
                if self.empty_windows[pair].update(stamp, (), quota_visible and grasp == "empty"):
                    self.opened[pair] = stamp
                known = scene.bowls[name]
                if known.exact and known.lower.get(color,0) < quota:
                    self.opened.pop(pair, None)
                # Only a new same-colour grasp counts. Require a recently seen
                # open gripper plus independent evidence of a full bowl.
                if quota_visible and grasp == color and 0 < stamp-self.opened.get(pair,float("-inf")) <= 5:
                    evidence[("extra_pick_"+color, name, hand)] = ()

        if not evidence and counts == (2,1):
            evidence[("complete",)] = tuple(b.center for b in (view.yellow, view.mint) if b is not None)
        for key in self.windows.keys() - evidence.keys():
            del self.windows[key]
        for key, centres in evidence.items():
            if key not in self.windows:
                self.windows[key] = Stable(.5 if key[0].startswith("extra_pick_") else 1.0)
            if self.windows[key].update(stamp, centres, True):
                return key[0]
        return None


def table_coordinates(view):
    """Use the yellow-to-mint baseline for in-plane camera translation, scale and roll."""
    if not view.yellow or not view.mint or not view.yellow.readable or not view.mint.readable:
        return []
    x,y = view.yellow.center
    dx,dy = view.mint.center[0]-x,view.mint.center[1]-y
    norm = dx*dx+dy*dy
    if norm < .015:
        return []
    out = []
    for color,(px,py) in view.centres:
        if any(math.dist((px,py),b.center) < b.radius*1.22 for b in (view.yellow,view.mint)):
            continue
        out.append((color,px,((dx*(px-x)+dy*(py-y))/norm,(dx*(py-y)-dy*(px-x))/norm)))
    return out


def protected_start(view):
    loose = table_coordinates(view)
    if any(c in ("cluster","uncertain") for c,_,_ in loose):
        return None
    reds = sorted((p for p in loose if p[0]=="red"),key=lambda p:p[1])
    if len(reds) < 2 or reds[-1][1] - reds[-2][1] < .02:
        return None
    return [(c,pos) for c,x,pos in loose if (c,x,pos)!=reds[-1]]


def same_objects(reference, observed, tolerance=.07):
    """One-to-one matching by colour and displacement, including repeated colours."""
    if reference is None or Counter(c for c,_ in reference) != Counter(c for c,_ in observed):
        return False
    owners = {}
    def assign(i, seen):
        colour, pos = reference[i]
        for j,(other, point) in enumerate(observed):
            if j in seen or other != colour or math.dist(pos, point) > tolerance:
                continue
            seen.add(j)
            if j not in owners or assign(owners[j], seen):
                owners[j] = i
                return True
        return False
    return all(assign(i,set()) for i in range(len(reference)))


def protected_match(reference,view):
    loose = [(c,pos) for c,_,pos in table_coordinates(view)]
    return same_objects(reference,loose)


class Case2Start:
    """Freeze the rightmost target and all bystanders only after consecutive observations."""
    def __init__(self):
        self.objects = None
        self.protected = None
        self.first = self.last = None
        self.samples = 0
        self.reason = "等待新画面"

    def update(self, view, stamp):
        loose = table_coordinates(view)
        objects = [(c,p) for c,_,p in loose]
        protected = protected_start(view)
        ready = protected is not None and inventory(view, False)[0] == (0,0)
        if not ready:
            self.objects = self.protected = self.first = self.last = None
            self.samples = 0
            self.reason = "请核对两只空碗、散放积木及最右红块是否可辨"
            return
        if self.last is not None and stamp <= self.last:
            return
        if (self.last is None or stamp-self.last > .65 or
                not same_objects(self.objects, objects, .05) or
                not same_objects(self.protected, protected, .05)):
            self.first, self.samples = stamp, 0
            self.objects, self.protected = objects, protected
        self.last = stamp
        self.samples += 1
        self.reason = "起点稳定" if self.reference is not None else "等待至少三组稳定画面"

    @property
    def reference(self):
        if self.samples >= 3 and self.last-self.first >= .50:
            return self.protected
        return None


def grade(case, entries):
    items = CASES[str(case)]["scores_dict"]
    if len(entries) != len(items):
        raise ValueError("请按官方顺序逐项填分，待确认填 ?")
    result = {}
    for (name, cap), raw in zip(items.items(), entries):
        values = [0, cap]
        if name.startswith("三块放对"):
            values = [cap*n/3 for n in range(4)]
        points = None if raw == "?" else float(raw)
        if points is not None and points not in values:
            raise ValueError(f"{name} 可填 {values} 或 ?")
        result[name] = points
    return {"items":result, "total":None if None in result.values() else sum(result.values())}
