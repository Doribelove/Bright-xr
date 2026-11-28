"""Local EX001 session supervisor. Import ROS only inside the field entry point."""

from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime
from itertools import product
from pathlib import Path
import getpass
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

from rsi_vision import inspect_front
from case3_counts import Case3Scene, StableStockDisplay
from dual_bridge import DualClient
from dual_review import merged_inventory
from delivery_recovery import DeliveryRecovery
from return_surface import ReturnSurface
from transfer_witness import TransferWitness
from work_order import CASES, CASE3_ACTIVE_FRAME_INTERVAL, Case2Start, Case3Gate, Stable, inventory, steps, protected_match, table_coordinates

CLIENT = Path("/opt/xr/bot/x2robot_client/share/x2robot_client/scripts/start_ex001.sh")
MODEL = "wss://maas-api.x2robot.com/v1/vla/wallx"
TOPICS = {"head": "/camera_head_front/color/image_raw/compressed",
          "left": "/camera1/usb_cam1/image_raw/image_compressed",
          "right": "/camera3/usb_cam3/image_raw/image_compressed"}
STATUS = "/x2robot_infer/inference_status"


def triplet(lanes, now, after):
    valid = [[f for f in lane if f[0] > after and -.1 <= now-f[0] <= 1.2]
             for lane in lanes.values()]
    for head in reversed(valid[0]):
        for left, right in product(reversed(valid[1]), reversed(valid[2])):
            group = (head, left, right)
            ts = [f[0] for f in group]
            if max(ts)-min(ts) <= .080:
                return group
    return None


class Feed:
    def __init__(self):
        import rclpy
        from rclpy.signals import SignalHandlerOptions
        from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy
        from sensor_msgs.msg import CompressedImage
        from protocol.msg import InferenceStatus
        self.ros = rclpy
        # Allow the supervisor's finally block to verify idle before ROS shuts down.
        rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
        self.node = rclpy.create_node("d1_case_observer_" + str(os.getpid()))
        self.lanes = {k: deque(maxlen=12) for k in TOPICS}
        self.states = deque(maxlen=20)
        qos = QoSProfile(depth=1, history=HistoryPolicy.KEEP_LAST, reliability=ReliabilityPolicy.BEST_EFFORT)
        def callback(lane, msg):
            ts = msg.header.stamp.sec + msg.header.stamp.nanosec / 1e9
            if -.1 <= time.time()-ts <= 1.2 and (not lane or ts > lane[-1][0]):
                lane.append((ts, bytes(msg.data)))
        for key, topic in TOPICS.items():
            self.node.create_subscription(CompressedImage, topic,
                lambda msg,lane=self.lanes[key]:callback(lane,msg), qos)
        self.node.create_subscription(InferenceStatus, STATUS,
            lambda msg:self.states.append((time.monotonic(),msg.infer_state)), qos)

    def pump(self):
        self.ros.spin_once(self.node, timeout_sec=.025)
        for _ in range(9):
            self.ros.spin_once(self.node, timeout_sec=0)

    def state(self):
        if self.states and time.monotonic()-self.states[-1][0] <= 2:
            return self.states[-1][1]
        return None

    def idle(self, after=0):
        recent = [s for s in self.states if s[0] > max(after,time.monotonic()-2)]
        since = None
        for stamp,state in recent:
            if state not in (0,5):
                since = None
            elif since is None:
                since = stamp
        return since is not None and recent[-1][0]-since >= .15

    def close(self):
        self.node.destroy_node()
        self.ros.try_shutdown()


def command(step, key):
    params = {"action_horizon":32, "control_dt":.005, "interpolate_multiplier":7,
              "async_params":{"algorithm":"sync", "api_key":key}}
    return ["bash", str(CLIENT), "--attach", "--model-address", MODEL,
            "--embodiment", "quanta_x1_pro/gripper-g", "--infer-type", "sync",
            "--return-body", '{"car_pose":false,"head_pose":false,"lift":false}',
            "--instruction", step.instruction, "--infer-params", json.dumps(params,ensure_ascii=False)]


def client_marker(line):
    # Only fixed descriptions and a one-digit mode can leave the pipe.
    # Model metadata and unrecognised output can contain credentials.
    if b"model info:" in line:
        return None
    mode = re.search(rb"\b(?:switch_controller_mode|controller mode)\s+([0-9])\b",line)
    if mode:
        number = int(mode[1])
        return f"控制模式 {number} 切换失败" if b"failed" in line else f"请求控制模式 {number}"
    for token, label in ((b"hardware enable","硬件使能阶段"),(b"inference running","官方 Client 报告运行中"),
                         (b"session failed","官方 Client 报告会话失败"),(b"unauthorized","鉴权被拒绝"),
                         (b"connection refused","连接被拒绝"),(b"connection timed out","连接超时")):
        if token in line.lower():
            return label
    return None


def watch_client(stream):
    markers = deque(maxlen=10)
    def read():
        with stream:
            for line in iter(lambda: stream.readline(4096), b""):
                label = client_marker(line)
                if label and (not markers or markers[-1]!=label):
                    markers.append(label)
    reader = threading.Thread(target=read,daemon=True)
    reader.start()
    return reader, markers


@contextmanager
def exclusive():
    import fcntl
    with (Path.home()/".bright-d1-control.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("本容器已有 D1 harness 占控") from None
        yield


def halt(child, feed, log):
    cutoff = time.monotonic()
    if child.poll() is None:
        try:
            os.killpg(child.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
    end = cutoff + 12
    exited_at = None
    while time.monotonic() < end:
        feed.pump()
        if exited_at is None and child.poll() is not None:
            exited_at = time.monotonic()
        if exited_at is not None and feed.idle(exited_at):
            log("本段 Client 已退出，收到两次新空闲状态")
            return True
    log("停机未确认，请在现场按工位停机流程处理；此次会话锁定结束")
    return False


def prerequisite():
    if os.name != "posix" or not CLIENT.is_file() or not re.search(r"(?:^|-)425(?:$|\.)",socket.gethostname()):
        raise RuntimeError("此入口需在 425 的 EX001 Client 容器运行，并 source /opt/xr/bot/setup.bash")


def preflight(feed):
    end = time.monotonic()+7
    while time.monotonic()<end:
        feed.pump()
        group = triplet(feed.lanes,time.time(),0)
        if group and feed.idle():
            print("425 空闲，头部及双腕源时间已核对。",flush=True)
            return
    raise RuntimeError(f"未取得新鲜三视图或设备空闲状态（当前 {feed.state()}）")


class Journal:
    def __init__(self, case):
        base = Path.home()/"d1-runs"
        base.mkdir(exist_ok=True)
        self.path = Path(tempfile.mkdtemp(prefix=f"{datetime.now():%Y%m%d-%H%M%S}-c{case}-",dir=base))
        self.file = (self.path/"events.jsonl").open("x",encoding="utf8",buffering=1)
        self.frames = (self.path/"frames.jsonl").open("x",encoding="utf8",buffering=1)
        print(f"三路证据与运行记录：{self.path}",flush=True)

    def event(self, message, **meta):
        self.file.write(json.dumps({"utc":time.time(),"event":message,**meta},ensure_ascii=False)+"\n")
        print(message,flush=True)

    def frame(self, group, counts, note, phase, scene=None, stable_stock=None):
        views = {}
        for name,(ts,data) in zip(TOPICS,group):
            filename = f"{name}-{round(ts*1e6)}.jpg"
            (self.path/filename).write_bytes(data)
            views[name] = {"source":ts,"file":filename}
        record = {"views":views, "counts":counts, "note":note, "phase":phase}
        if scene is not None:
            record.update(bowls=scene.report(), grasps=scene.grasps, stable_stock=stable_stock)
            if scene.placements:
                record["placements"] = scene.placement_report()
        self.frames.write(json.dumps(record,ensure_ascii=False)+"\n")

    def close(self):
        self.file.close()
        self.frames.close()


def run(case, check=False, *, recover=False):
    if recover and case not in (4,6):
        raise ValueError("错放与超量纠正仅用于 Case 4、6")
    prerequisite()
    if not check and not sys.stdin.isatty():
        raise RuntimeError("请在现场交互终端启动")
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt)
    with exclusive():
        feed = Feed()
        try:
            preflight(feed)
            if check:
                return
            key = os.getenv("WALLX_API_KEY") or getpass.getpass("WALL-X key（隐藏输入）: ")
            if not re.fullmatch(r"sk-[A-Za-z0-9_-]+", key):
                raise RuntimeError("WALL-X 密钥格式不符")
            journal = Journal(case)
            try:
                supervise(case,key,feed,journal,recover=recover)
            finally:
                journal.close()
        finally:
            feed.close()


def review_frame(client, group, local_scene, view, log):
    positions = {name:bowl.center for name,bowl in (("yellow",view.yellow),("mint",view.mint)) if bowl is not None}
    stamps = tuple(stamp for stamp,_ in group)
    client.offer(group,local_scene.report(),centers=positions)
    scene = local_scene
    for report in client.drain():
        kind = report["event"]
        if kind=="confirmed":
            revised = merged_inventory(scene,report,client.case,client.session,time.time(),stamps,positions,
                                       images=tuple(image for _,image in group))
            if revised is not scene:
                log("百炼用新画面确认错放，已修正库存下限",review=report,local=local_scene.report(),corrected=revised.report())
                scene = revised
            else:
                log("复核对应画面已过期或本地证据已变化，保留本地读数",review=report)
        else:
            messages = {"pending":"百炼发现疑似错放，等待更新的三路画面",
                        "local_conflict":"百炼与本地确数冲突，保留本地读数",
                        "error":"百炼本次未返回合格结果",
                        "expired":"百炼答复已过期",
                        "dismissed":"新画面未能证实这次错放",
                        "reviewed":"百炼首组复核结束，未确认稳定错放",
                        "requested":"已请求百炼复核",
                        "corroborated":"百炼和本地均已看到错放",
                        "bridge_frame_rejected":"106 忽略本组三路帧，等待新画面",
                        "bridge_unavailable":"106 复核连接暂不可用，XR Harness 继续判断",
                        "bridge_connected":"106 复核连接已就绪"}
            detail = " / ".join(str(report[k]) for k in ("stage","phase","reason") if report.get(k))
            message = messages.get(kind,"百炼复核记录")
            log(message+(f"（{detail}）" if detail else ""),review=report)
    return scene


def supervise(case,key,feed,journal, *, recover=False):
    plan = steps(case,recover=recover)
    recovery = DeliveryRecovery(case) if recover else None
    surface = ReturnSurface() if recover else None
    transfers = TransferWitness() if recover else None
    quota_windows = {}
    quota_notified = set()
    index = 0
    child = None
    mode = "ready"
    deadline = None
    last_frame = 0
    last_head = None
    stable = Stable()
    acquisition = time.monotonic()
    last_good = acquisition
    last_readable = acquisition
    reported_occlusion = False
    started = 0
    seen_running = False
    client_watch = None
    finish_time = 0
    counts = None
    protected = None
    view = None
    note = "等待新画面"
    case2_start = Case2Start() if case == 2 else None
    case3_gate = Case3Gate() if case == 3 else None
    delivery_inventory = Case3Gate() if case in (4,6) else None
    review_url = os.getenv("BRIGHT_D1_REVIEW_URL") if case in (4,6) else None
    review_client = DualClient(case,review_url) if review_url else None
    scene = None
    stock_display = StableStockDisplay()
    journal.event("工单已载入",case=case,official=CASES[str(case)]["instruction"],stage=plan[0].name)
    print("start＝确认摆场、已松爪停稳、现场净空后启动本段；stop 或 Ctrl+C＝结束；status＝查看。",flush=True)
    if case == 3:
        print("Case 3 输入一次 start，整轮使用同一会话。目标：黄碗两红、薄荷绿碗一蓝。",flush=True)
    elif case in (4,6):
        print(f"Case {case} 输入一次 start，分装后由同一会话端碗。整只薄荷绿碗入框、已松爪时输入 placed。",flush=True)
        journal.event("本地库存主判断，106 百炼异步复核已配置" if review_client else "本轮使用本地视觉识别")
        if recover:
            journal.event("本轮启动指令包含逐块纠错和限量规则；运行中按新画面核对结果")
    elif any(s.deliver for s in plan):
        print("交付到框且松爪时输入 placed。",flush=True)
    try:
        while True:
            feed.pump()
            now = time.monotonic()
            step = plan[index]
            if deadline is not None and now >= deadline:
                journal.event("480 秒整题到时"); return
            group = triplet(feed.lanes,time.time(),last_frame)
            settled = False
            case3_decision = None
            case3_active = case == 3 and mode == "running" and feed.state() == 3
            interval = CASE3_ACTIVE_FRAME_INTERVAL if case3_active else 0.2
            if group and min(x[0] for x in group) >= last_frame + interval:
                last_frame = max(x[0] for x in group)
                last_good = now
                if recover:
                    last_head = group[0][1]
                view = inspect_front(group[0][1],include_mint=True,case2=case==2,occupied_bowls=case in (3,4,6))
                stamp = min(f[0] for f in group)
                options = {"correction_head":group[0][1]} if recover else {}
                scene = Case3Scene.from_views(view,(group[1][1],group[2][1]),read_grippers=case==3 or recover,
                                              case4_head=group[0][1] if case==4 else None,**options)
                local_scene = scene
                if review_client is not None and mode=="running" and feed.state()==3:
                    scene = review_frame(review_client,group,local_scene,view,journal.event)
                stock_display.update(stamp,scene)
                changes = stock_display.confirmed_changes()
                if changes:
                    journal.event("库存读数更新　"+" / ".join(changes),source_s=stamp)
                if case in (3,4,6):
                    counts,note = scene.stock()
                else:
                    counts,note = inventory(view,case==1)
                if case2_start and mode=="ready":
                    case2_start.update(view, min(f[0] for f in group))
                journal.frame(group,counts,note,step.name,scene,stock_display.report(stamp))
                if counts is not None:
                    last_readable = now
                    reported_occlusion = False
                problem = note if note in ("碗中出现错误颜色","库存超量") else None
                if counts is not None and any(a>b for a,b in zip(counts,step.target)):
                    problem = "库存超量"
                if mode in ("running","confirmed_idle"):
                    if delivery_inventory is not None:
                        decision = delivery_inventory.update(stamp,view,local_scene,motion=False)
                        if recover and mode=="running" and feed.state()==3:
                            for bowl,color,limit in (("yellow","red",2),("mint","blue",1)):
                                reading = scene.bowls[bowl]
                                for threshold in (limit,limit+1):
                                    key = (bowl,threshold)
                                    if key not in quota_windows:
                                        quota_windows[key] = Stable(.6)
                                    if quota_windows[key].update(stamp,(),reading.lower.get(color,0)>=threshold) and key not in quota_notified:
                                        quota_notified.add(key)
                                        description = "黄碗红块" if bowl=="yellow" else "薄荷绿碗蓝块"
                                        journal.event(f"{description}已达配额，停止补此色" if threshold==limit else
                                                      f"{description}已确认超量，需从碗中取回",
                                                      bowl=bowl,color=color,minimum=threshold,source_s=stamp)
                            supplement = scene.sources.get("bailian_recheck",{})
                            faults = [(b,c) for b,row in supplement.items() for c in row.lower
                                      if c not in local_scene.bowls[b].lower]
                            b,c = faults[0] if faults else (None,None)
                            free,released = surface.observe(view,group[0][1],scene.grasps,recovery.plan)
                            moved = transfers.update(stamp,recovery.plan,scene.grasps,scene.placements,
                                                     (group[1][1],group[2][1]),table_released=released)
                            update = recovery.update(stamp,scene.report(),fault="reviewed_wrong_color" if faults else decision,
                                                     bowl=b,color=c,table_available=bool(free),table_released=released,
                                                     transfer_witness=moved)
                            if update:
                                kind = update["event"]
                                if kind=="plan":
                                    surface.reserved = free
                                label = {"plan":"本轮待核对的纠错动作","verified":"录像库存已验证单块纠正",
                                         "waiting":"错放或超量已记录，等待完整新画面",
                                         "additional_fault":"上一块纠错待验，另有错放或超量",
                                         "cleared":"新画面已确认错放消失"}[kind]
                                journal.event(label+("："+update["instruction"] if kind=="plan" else ""),
                                              recovery=update,source_s=stamp)
                        elif not recover and decision in ("wrong_color","overflow"):
                            journal.event("碗内错色或超量持续得到确认，结束本轮",reason=decision,bowls=scene.report()); return
                        if not recover and scene is not local_scene:
                            journal.event("两组独立画面确认错色，按本轮错色规则结束",reason="reviewed_wrong_color",bowls=scene.report()); return
                    elif case!=3 and problem:
                        journal.event("检测到错色或超量，终止本轮"); return
                centres = tuple(b.center for b in (view.yellow,view.mint) if b is not None)
                if mode=="running" and case==2 and counts==step.target and not protected_match(protected, view):
                    journal.event("黄碗已有红块，其余积木的位置或身份未核实，停机复核"); return
                if case3_gate is not None:
                    if case3_active or mode=="check_case3":
                        case3_decision = case3_gate.update(stamp,view,scene,motion=mode=="running")
                    elif mode=="running":
                        case3_gate = Case3Gate()
                else:
                    settled = stable.update(stamp, centres,
                        counts==step.target and ((mode=="running" and seen_running and not step.deliver)
                                                or mode=="confirmed_idle"))
            if mode=="running":
                state = feed.state()
                if state==3:
                    seen_running=True
                rc = child.poll()
                cause = None
                if rc is not None:
                    cause = f"Client 自行退出，退出码 {rc}"
                elif state is None:
                    cause = "推理状态回报超过 2 秒未更新"
                elif state in (4,6,7):
                    cause = f"收到停止或异常状态 {state}"
                elif seen_running and state in (0,5):
                    cause = "进入推理后提前回到空闲"
                elif not seen_running and now-started>30:
                    cause = "启动后 30 秒内未收到运行态"
                if cause:
                    journal.event(f"{cause}（耗时 {now-started:.1f}s，ROS={state}，曾进入运行态={seen_running}）",
                                  state=state,exit_code=rc,seen_running=seen_running,elapsed_s=round(now-started,2))
                    return
                if now-last_good>2:
                    journal.event("超过 2 秒未取得新鲜同步三视图，停止本段"); return
                if now-last_readable>8:
                    if case not in (3,4,6):
                        journal.event("超过 8 秒无法确认碗内库存，停止本段",reason=note); return
                    if not reported_occlusion:
                        journal.event("碗内库存暂不可确认，继续执行当前工单并观察" if case in (4,6) else "碗内库存暂不可确认，继续分装并观察",reason=note)
                        reported_occlusion = True
            if mode=="confirmed_idle":
                if not feed.idle() or now-finish_time>8:
                    journal.event("交付后的静置未确认"); return
                if settled:
                    journal.event("现场已确认松手入框，碗与库存连续稳定至少 1 秒，等录像复核"); return
            line = None
            if select.select([sys.stdin],[],[],0)[0]:
                value = sys.stdin.readline()
                line = value.strip().lower() if value else "stop"
            if line=="stop":
                journal.event("操作者结束"); return
            if line=="status":
                print(f"Case {case} / {step.name} / {mode} / 推理={feed.state()}",flush=True)
                print(stock_display.describe(time.time()),flush=True)
                if case2_start and view is not None and mode=="ready":
                    print(f"台面积木 {dict(Counter(c for c,_,_ in table_coordinates(view)))} / {note or case2_start.reason}",flush=True)
            expected_start = "start" if index==0 else f"start {index+1}"
            if line==expected_start and mode=="ready":
                if (now-last_good>.75 or time.time()-last_frame>1.2 or counts!=step.initial or
                        not feed.idle() or deadline is not None and now>=deadline):
                    journal.event(f"未启动：需要库存 {step.initial}，当前 {counts}，{note or '请核对画面新鲜度与空闲回报'}",required=step.initial,observed=counts); continue
                if case==2:
                    protected = case2_start.reference
                    if protected is None:
                        journal.event(f"未启动：{case2_start.reason}，输入 status 查看识别数量"); continue
                if index==0 and case==1 and view.loose_red!=1:
                    journal.event("Case 1 起点须辨清一块台面红积木，未启动"); continue
                if index==0 and case==6 and not any(p[0]=="orange" for p in table_coordinates(view)):
                    journal.event("未辨清台面的橙色干扰块，未启动"); continue
                if deadline is None:
                    deadline = now+CASES[str(case)]["timeout"]
                if surface is not None:
                    surface.learn(view,last_head)
                journal.event("现场启动本段",stage=step.name,instruction=step.instruction)
                child = subprocess.Popen(command(step,key),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT,start_new_session=True)
                client_watch = watch_client(child.stdout)
                mode,started,seen_running = "running",now,False
                stable.reset()
                if case==3:
                    case3_gate = Case3Gate()
                    last_readable = now
                    reported_occlusion = False
                continue
            if case3_decision in ("wrong_destination_blue","wrong_destination_red"):
                blue = case3_decision == "wrong_destination_blue"
                route = "蓝块接近黄碗口" if blue else "红块接近薄荷绿碗口"
                journal.event(f"夹爪仍夹着积木，{route}，请求结束本次推理；现场核对夹持状态",
                              reason=case3_decision,approach=case3_gate.destination.reason,
                              placements=scene.placement_report(),bowls=scene.report())
                return
            if case3_decision in ("wrong_color","overflow"):
                reason = "确认错色" if case3_decision=="wrong_color" else "确认超量"
                journal.event(f"{reason}，终止分装。{scene.describe()}",stage=step.name,bowls=scene.report())
                return
            if case3_decision in ("extra_pick_red","extra_pick_blue"):
                color = "红" if case3_decision=="extra_pick_red" else "蓝"
                journal.event(f"{color}块数量已够，检测到再次夹取{color}块，结束本次推理；现场核对夹持状态",
                              stage=step.name,reason=case3_decision,bowls=scene.report(),grasps=scene.grasps)
                return
            if mode=="check_case3":
                if not feed.idle() or now-finish_time>8:
                    journal.event("停后复核未能确认库存或空闲，现场复核"); return
                if case3_decision=="complete":
                    journal.event("停后复核：黄碗两红、薄荷绿碗一蓝，无额外积木，连续稳定至少 1 秒"); return
                continue
            if mode=="running" and case3_decision=="complete":
                journal.event("两红一蓝达到目标库存，结束当前 Client 并复核",stage=step.name)
                stopped = halt(child,feed,journal.event)
                child = None
                if not stopped:
                    return
                mode,finish_time = "check_case3",time.monotonic()
                case3_gate = Case3Gate()
                counts = None
                last_frame = time.time()
                continue
            placed = line=="placed" and mode=="running" and seen_running and step.deliver
            if mode=="running" and (settled or placed):
                journal.event("现场报告已松手入框" if placed else "碗内目标库存持续 1 秒，请复核夹爪已脱离")
                stopped = halt(child,feed,journal.event)
                child = None
                if not stopped:
                    return
                stable.reset()
                counts = None
                last_frame = time.time()
                if placed:
                    if recovery and recovery.active:
                        journal.event("已按现场指示结束，纠错尚未核实，交付留待录像复核")
                        return
                    mode,finish_time = "confirmed_idle",time.monotonic()
                elif index+1 == len(plan):
                    journal.event("目标库存触发停机，比赛分项留待复核"); return
                else:
                    index += 1
                    mode = "ready"
                    if case==5 and index==1:
                        journal.event("裁判窗口：现场确认无待执行动作、双臂停稳且夹爪离开后，裁判移回一块红积木。人员离开后输入 start 2")
                    else:
                        journal.event(f"进入下一段：{plan[index].name}。确认积木放稳、夹爪脱离并核对新画面，再输入 start {index+1}")
    finally:
        if review_client is not None:
            review_client.close()
        if child is not None:
            try:
                halt(child,feed,journal.event)
            finally:
                if client_watch:
                    reader, markers = client_watch
                    reader.join(timeout=.5)
                    summary = list(markers)
                    if summary:
                        journal.event("Client 阶段记录："+" → ".join(summary))
