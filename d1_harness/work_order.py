"""D1 tabletop orders and deterministic observation rules. No network dependencies."""

from dataclasses import dataclass
from collections import Counter
import json
import math
import pkgutil


CASES = json.loads(pkgutil.get_data(__name__, "official_d1.json").decode())


@dataclass(frozen=True)
class Step:
    name: str
    instruction: str
    initial: tuple
    target: tuple
    deliver: bool = False


def steps(case):
    official = CASES[str(case)]["instruction"]
    if case in (1, 2):
        return [Step("入黄碗", official, (0, 0), (1, 0))]
    if case == 3:
        return [Step("分装", official, (0, 0), (2, 1))]
    pack = CASES["3"]["instruction"] + "放好后松开并退开夹爪，碗留在原位。"
    carry = "把装有一块蓝积木的薄荷绿碗端到右前方胶带框内，放稳松开，积木留在碗内。"
    if case == 6:
        pack += "橙色积木不要放。"
        carry += "橙色积木不要放。"
    delivery = Step("交付", carry, (2, 1), (2, 1), True)
    if case == 5:
        return [
            Step("裁判干扰前", "把两块红积木放进黄碗，再松开并退开夹爪。其余物品留在原位。", (0, 0), (2, 0)),
            Step("干扰后补回并分装", "把裁判从黄碗移回桌面的那块红积木补回黄碗，再把一块蓝积木放进薄荷绿碗。放稳后松开退爪。", (1, 0), (2, 1)),
            delivery,
        ]
    return [Step("分装", pack, (0, 0), (2, 1)), delivery]


def inventory(view, single):
    """Return (verified counts, ambiguity/fault). An obscured bowl has unknown inventory."""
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

    def __init__(self):
        self.reset()

    def reset(self):
        self.first = self.last = None
        self.centres = ()

    def update(self, stamp, centres, matches):
        if not matches:
            self.reset()
            return False
        if self.last is not None and stamp <= self.last:
            return False
        if (self.last is None or stamp - self.last > .65 or len(centres) != len(self.centres)
                or any(math.dist(a,b) > .015 for a,b in zip(centres,self.centres))):
            self.first, self.centres = stamp, centres
        self.last = stamp
        return stamp - self.first >= 1.0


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
