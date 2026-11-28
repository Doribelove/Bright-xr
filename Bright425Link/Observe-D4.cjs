// Lenovo106 local observation. This program sends only ROS bridge subscriptions.
// Tail: node Observe-D4.cjs
// Start local observation before the field operator starts a trial:
// node Observe-D4.cjs --wait-for-run --seconds 480 --fps 6
const fs = require("node:fs");
const path = require("node:path");
const { parseArgs } = require("node:util");
const decodeCameraCbor = require("./camera-cbor.cjs");

const { values } = parseArgs({
    options: {
        "wait-for-run": { type: "boolean", default: false },
        "robot-feedback": { type: "boolean", default: false },
        "idle-tail-seconds": { type: "string" },
        "time-from-first-run": { type: "boolean", default: false },
        seconds: { type: "string" },
        fps: { type: "string" },
        address: { type: "string", default: "10.230.20.24" },
        render: { type: "string" },
        help: { type: "boolean", default: false },
    },
});
if (values.help) {
    console.log("node Observe-D4.cjs [--wait-for-run] [--robot-feedback] [--seconds 1..600] [--fps 1..10] [--address 10.230.20.24|10.230.24.121]");
    console.log("node Observe-D4.cjs --render <existing local observation folder>");
    console.log("Writes JPEGs, timestamped samples.jsonl, measured camera FPS and three-views.html.");
    process.exit(0);
}
if (values.render) {
    writeReplay(path.resolve(values.render));
    process.exit(0);
}
const waitForRun = values["wait-for-run"];
const idleTailMs = values["idle-tail-seconds"] === undefined ? 2300 : Number(values["idle-tail-seconds"]) * 1000;
if (!Number.isFinite(idleTailMs) || idleTailMs < 2300 || idleTailMs > 120000) {
    throw new Error("Invalid post-stop observation duration");
}
if (!["10.230.20.24", "10.230.24.121"].includes(values.address)) throw new Error("Unknown 425 address");
const seconds = Number(values.seconds ?? (waitForRun ? 480 : 18));
if (!Number.isInteger(seconds) || seconds < 1 || seconds > 600) {
    throw new Error("--seconds must be an integer from 1 to 600");
}
const fps = values.fps === undefined ? null : Number(values.fps);
if (fps !== null && (!Number.isInteger(fps) || fps < 1 || fps > 10)) {
    throw new Error("--fps must be an integer from 1 to 10");
}
const cameraIntervalMs = fps === null ? 330 : Math.round(1000 / fps);
const root = path.join(process.env.USERPROFILE, "BrightFinal", "field_pack", "425_d4");
fs.mkdirSync(root, { recursive: true });
const stamp = new Date().toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).replace(/[-: ]/g, "");
const dir = fs.mkdtempSync(path.join(root, "local-observation-" + stamp + "-"));
const samples = fs.openSync(path.join(dir, "samples.jsonl"), "wx");
const feedback = values["robot-feedback"] ? fs.openSync(path.join(dir, "robot-feedback.jsonl"), "wx") : null;
const feedbackTopics = ["left", "right"].flatMap(side => [
    { topic: "/" + side + "_gripper/joint_states", type: "sensor_msgs/msg/JointState", feedback: true },
    { topic: "/" + side + "_arm/end_pose", type: "geometry_msgs/msg/PoseStamped", feedback: true },
]);
const feedbackCounts = Object.fromEntries(feedbackTopics.map(item => [item.topic, 0]));
const input = [
    { name: "head", topic: "/camera_head_front/color/image_raw/compressed" },
    { name: "left", topic: "/camera1/usb_cam1/image_raw/image_compressed" },
    { name: "right", topic: "/camera3/usb_cam3/image_raw/image_compressed" },
    { name: "inference", topic: "/x2robot_infer/inference_status", type: "protocol/msg/InferenceStatus" },
    { name: "recording", topic: "/recorder/bag_record_status", type: "protocol/msg/BagRecordStatus" },
];
const counts = Object.fromEntries(input.map(({ name }) => [name, 0]));
const cameraTimes = {};
const cameraGapThreshold = Math.max(750, cameraIntervalMs * 3);
const maxSourceAgeMs = 1500;
const maxFutureMs = 500;
const cameras = new Map(input.filter(item => !item.type).map(({ name }) => [name, {
    freshFrames: 0, staleFrames: 0, lastRx: 0, lateFrames: 0, recent: [],
}]));
const cameraGroup = { epoch: 0, intervalMs: cameraIntervalMs, retries: 0, opened: 0, alignedRx: 0, recover: null };
const receiveTimes = Object.fromEntries(input.map(({ name }) => [name, []]));
const states = { inference: null, recording: null };
const statusTimes = { inference: 0, recording: 0 };
const errors = [];
const started = Date.now();
const sockets = new Set();
const reconnectTimers = new Set();
let sawRun = false;
let firstRunAt = null;
let idleSince = 0;
let finished = false;
let ready = false;

function coverageGaps(name, end) {
    const times = receiveTimes[name];
    const limit = name === "inference" || name === "recording" ? 2200 : cameraGapThreshold;
    const gaps = [];
    let previous = started;
    for (const next of [...times, end]) {
        if (next - previous > limit) {
            gaps.push({ fromUtc: new Date(previous).toISOString(), toUtc: new Date(next).toISOString(), intervalMs: next - previous });
        }
        previous = next;
    }
    return { thresholdMs: limit, gaps };
}

function finish(reason) {
    if (finished) return;
    finished = true;
    clearInterval(ticker);
    for (const timer of reconnectTimers) clearTimeout(timer);
    for (const socket of sockets) socket.close();
    fs.closeSync(samples);
    if (feedback !== null) fs.closeSync(feedback);
    const cameraReceiveFPS = {};
    for (const [name, times] of Object.entries(cameraTimes)) {
        if (times.last > times.first) {
            cameraReceiveFPS[name] = Number(((counts[name] - 1) * 1000 / (times.last - times.first)).toFixed(2));
        }
    }
    const end = Date.now();
    const summary = {
        startUtc: new Date(started).toISOString(), endUtc: new Date(end).toISOString(),
        reason, waitForRun, sawRun, counts, states, errors,
        ...(feedback !== null && { feedbackCounts }),
        cameraRequestedIntervalMs: cameraIntervalMs, cameraReceiveFPS, bridgeAddress: values.address, cameraEncoding: "cbor",
        cameraFreshness: { maxSourceAgeMs, maxFutureMs },
        cameraTransport: Object.fromEntries([...cameras].map(([name, camera]) => [name, {
            connections: cameraGroup.epoch, finalIntervalMs: cameraGroup.intervalMs,
            freshFrames: camera.freshFrames, staleFrames: camera.staleFrames,
        }])),
        coverageGaps: Object.fromEntries(input.map(({ name }) => [name, coverageGaps(name, end)])),
    };
    fs.writeFileSync(path.join(dir, "summary.json"), JSON.stringify(summary, null, 2) + "\n");
    writeReplay(dir);
    console.log(JSON.stringify({reason, counts, states, cameraReceiveFPS, gapCounts: Object.fromEntries(
        Object.entries(summary.coverageGaps).map(([name, coverage]) => [name, coverage.gaps.length])
    )}));
}

function observe(item, msg, now, camera) {
    const sample = { rxUtc: new Date(now).toISOString(), stream: item.name };
    if (!item.type) {
        const image = msg.data;
        if (!Buffer.isBuffer(image)) return;
        if (image[0] !== 0xff || image[1] !== 0xd8 || image.lastIndexOf(Buffer.from([0xff, 0xd9])) < 2) return;
        sample.file = item.name + "-" + now + "-" + counts[item.name] + ".jpg";
        if (msg.header?.stamp) sample.sourceStamp = msg.header.stamp;
        const sourceMs = sourceTimeMs(sample.sourceStamp);
        sample.sourceAgeMs = sourceMs === null ? null : now - sourceMs;
        sample.sourceFresh = sourceMs !== null && sample.sourceAgeMs >= -maxFutureMs && sample.sourceAgeMs <= maxSourceAgeMs;
        sample.cameraEpoch = cameraGroup.epoch;
        fs.writeFileSync(path.join(dir, sample.file), image);
        if (!cameraTimes[item.name]) cameraTimes[item.name] = { first: now, last: now };
        cameraTimes[item.name].last = now;
        camera.lastRx = now;
        if (sample.sourceFresh) {
            camera.freshFrames++;
            if (camera.recent.length && sourceMs <= camera.recent.at(-1).sourceMs) camera.recent = [];
            camera.recent.push({ rx: now, sourceMs });
            if (camera.recent.length > 8) camera.recent.shift();
            const other = [...cameras.values()].filter(lane => lane !== camera);
            if (other[0].recent.some(a => Math.abs(a.sourceMs - sourceMs) <= 80 &&
                other[1].recent.some(b => Math.max(sourceMs, a.sourceMs, b.sourceMs) -
                    Math.min(sourceMs, a.sourceMs, b.sourceMs) <= 80))) {
                cameraGroup.alignedRx = now;
                if (now - cameraGroup.opened >= 2000) cameraGroup.retries = 0;
            }
        } else {
            camera.staleFrames++;
            camera.recent = [];
        }
    } else {
        const lane = item.name === "recording" ? (msg.task_statuses?.find(t => t.task_type === 0) ?? msg) : null;
        const state = lane ? lane.bag_record_status : msg.infer_state;
        if (typeof state !== "number") return;
        sample.state = state;
        states[item.name] = state;
        statusTimes[item.name] = now;
        if (states.inference === 3) {
            sawRun = true;
            firstRunAt ??= now;
        }
        const fresh = now - Math.min(statusTimes.inference, statusTimes.recording) <= 2200;
        const idle = [0, 5].includes(states.inference) && states.recording === 1;
        if (fresh && idle && (!waitForRun || sawRun)) {
            if (!idleSince) idleSince = now;
        } else {
            idleSince = 0;
        }
    }
    counts[item.name]++;
    receiveTimes[item.name].push(now);
    fs.writeSync(samples, JSON.stringify(sample) + "\n");
    return sample;
}

function subscribe(items, name) {
    const isCamera = name === "camera";
    let retired = false;
    const socket = new WebSocket("ws://" + values.address + ":9090/");
    if (isCamera) socket.binaryType = "arraybuffer";
    sockets.add(socket);
    function reconnect(event, detail = {}) {
        if (retired || finished) return;
        retired = true;
        let delayMs = 1200;
        if (isCamera) {
            cameraGroup.recover = null;
            cameraGroup.alignedRx = 0;
            for (const camera of cameras.values()) camera.recent = [];
            if (event === "source backlog" || event === "camera silence") {
                cameraGroup.intervalMs = Math.min(cameraGroup.intervalMs * 2, Math.max(500, cameraIntervalMs));
            }
            delayMs = Math.min(4000, 250 * 2 ** Math.min(cameraGroup.retries++, 4));
        }
        errors.push({ atUtc: new Date().toISOString(), stream: name, event, ...detail,
            ...(isCamera && { cameraEpoch: cameraGroup.epoch, nextIntervalMs: cameraGroup.intervalMs, delayMs }) });
        const timer = setTimeout(() => {
            reconnectTimers.delete(timer);
            if (!finished) subscribe(items, name);
        }, delayMs);
        reconnectTimers.add(timer);
        if (event !== "disconnected") socket.close();
    }
    if (isCamera) {
        cameraGroup.epoch++;
        cameraGroup.opened = Date.now();
        cameraGroup.recover = reconnect;
        for (const camera of cameras.values()) {
            camera.lastRx = cameraGroup.opened;
            camera.lateFrames = 0;
        }
    }
    socket.onopen = () => {
        if (finished || retired) return;
        for (const item of items) {
            socket.send(JSON.stringify({
                op: "subscribe", topic: item.topic,
                type: item.type ?? "sensor_msgs/msg/CompressedImage",
                ...(isCamera && { compression: "cbor" }),
                throttle_rate: item.feedback ? 40 : (isCamera ? cameraGroup.intervalMs : 300), queue_length: 1,
            }));
        }
    };
    socket.onmessage = ({ data }) => {
        if (finished || retired) return;
        const now = Date.now();
        let message;
        try { message = isCamera ? decodeCameraCbor(data) : JSON.parse(data); } catch { return; }
        if (!message || typeof message !== "object") return;
        const { op, topic, msg } = message;
        const item = items.find(item => item.topic === topic);
        if (op !== "publish" || !item || !msg) return;
        if (item.feedback) {
            fs.writeSync(feedback, JSON.stringify({ topic, rxUtc: new Date().toISOString(), msg }) + "\n");
            feedbackCounts[topic]++;
        } else {
            const camera = cameras.get(item.name);
            const sample = observe(item, msg, now, camera);
            if (camera && sample) {
                camera.lateFrames = sample.sourceAgeMs > maxSourceAgeMs ? camera.lateFrames + 1 : 0;
                // rosbridge's one-message queue cannot discard bytes already sent over TCP.
                if (camera.lateFrames >= 2 || sample.sourceAgeMs > 2 * maxSourceAgeMs) {
                    reconnect("source backlog", { trigger: item.name, sourceAgeMs: sample.sourceAgeMs });
                }
            }
        }
    };
    socket.onerror = () => { if (!finished && !retired) errors.push({ atUtc: new Date().toISOString(), stream: name, event: "connection error" }); };
    socket.onclose = () => {
        sockets.delete(socket);
        reconnect("disconnected");
    };
}

console.log(dir);
const ticker = setInterval(() => {
    const now = Date.now();
    const timingOrigin = values["time-from-first-run"] && firstRunAt !== null ? firstRunAt : started;
    if (now - timingOrigin >= seconds * 1000) return finish("time limit");
    const fresh = now - Math.min(statusTimes.inference, statusTimes.recording) <= 2200;
    for (const [name, camera] of cameras) {
        const silentMs = now - camera.lastRx;
        if (silentMs > Math.max(4000, 6 * cameraGroup.intervalMs)) cameraGroup.recover?.("camera silence", { trigger: name, silentMs });
    }
    const lanesFresh = [...cameras.values()].every(camera => {
        const previous = camera.recent.at(-2);
        return previous && now - previous.rx <= Math.max(750, 3 * cameraGroup.intervalMs)
            && now - previous.sourceMs <= maxSourceAgeMs;
    });
    const unsyncedMs = now - (cameraGroup.alignedRx || cameraGroup.opened);
    if (lanesFresh && unsyncedMs > 3000) cameraGroup.recover?.("camera phase drift", { unsyncedMs });
    const camerasFresh = lanesFresh && cameraGroup.alignedRx > 0 && now - cameraGroup.alignedRx <= maxSourceAgeMs;
    if (ready !== (fresh && camerasFresh)) {
        ready = fresh && camerasFresh;
        console.log(JSON.stringify({ localCapture: ready ? "ready" : "stale", atUtc: new Date(now).toISOString(), counts, states }));
    }
    if (idleSince && fresh && now - idleSince >= idleTailMs && counts.head && counts.left && counts.right) {
        finish("idle with post-roll");
    }
}, 150);
process.on("SIGINT", () => finish("operator stopped local observation"));
subscribe(input.filter(item => !item.type), "camera");
subscribe(input.slice(3), "status");
if (feedback !== null) subscribe(feedbackTopics, "robot-feedback");

function* readRows(file) {
    const rows = fs.readFileSync(file, "utf8").split(/\r?\n/);
    for (const [index, line] of rows.entries()) {
        if (!line) continue;
        let row;
        try { row = JSON.parse(line); }
        catch (error) {
            if (index === rows.length - 1) break;
            throw error;
        }
        yield row;
    }
}

function sourceTimeMs(stamp) {
    if (!stamp || !Number.isInteger(stamp.sec) || !Number.isInteger(stamp.nanosec)) return null;
    if (stamp.sec < 0 || stamp.nanosec < 0 || stamp.nanosec >= 1e9 || (!stamp.sec && !stamp.nanosec)) return null;
    return stamp.sec * 1000 + stamp.nanosec / 1e6;
}

function writeReplay(folder) {
    const series = { head: [], left: [], right: [], inference: [], recording: [] };
    for (const row of readRows(path.join(folder, "samples.jsonl"))) {
        if (!Object.hasOwn(series, row.stream)) continue;
        const time = Date.parse(row.rxUtc);
        if (!Number.isFinite(time)) continue;
        if (row.file && /^(head|left|right)-[\d-]+\.jpg$/.test(row.file)) {
            series[row.stream].push([time, row.file, sourceTimeMs(row.sourceStamp)]);
        } else if (Number.isInteger(row.state)) {
            series[row.stream].push([time, row.state]);
        }
    }
    const grippers = { left: [], right: [] };
    const gripperPath = path.join(folder, "grippers.jsonl");
    if (fs.existsSync(gripperPath)) {
        for (const row of readRows(gripperPath)) {
            if (!Object.hasOwn(grippers, row.stream)) continue;
            const time = Date.parse(row.rxUtc);
            const position = Array.isArray(row.position) ? row.position[0] : row.position;
            if (Number.isFinite(time) && Number.isFinite(position)) {
                grippers[row.stream].push([time, position, sourceTimeMs(row.sourceStamp)]);
            }
        }
        for (const samples of Object.values(grippers)) samples.sort((a, b) => a[0] - b[0]);
    }
    const hasGrippers = grippers.left.length + grippers.right.length > 0;
    function wrist(side, label) {
        const feedback = hasGrippers ? '<div>夹爪位置反馈 <output id="' + side + '-position">缺失</output></div>' : '';
        return '<figure><figcaption>' + label + '</figcaption><img id="' + side + '" alt="">' + feedback + '</figure>';
    }
    const metaPath = path.join(folder, "summary.json");
    const meta = fs.existsSync(metaPath) ? JSON.parse(fs.readFileSync(metaPath, "utf8")) : {};
    const windowStart = Date.parse(meta.startUtc);
    const windowEnd = Date.parse(meta.endUtc);
    const holdMs = Math.max(750, (Number(meta.cameraRequestedIntervalMs) || 330) * 3);
    const output = path.join(folder, "three-views.html");
    const html = `<!doctype html><html lang="zh"><meta charset="utf-8">
<title>425 方巾试次本地回放</title>
<style>
body{margin:24px;background:#141923;color:white;font:17px system-ui,sans-serif}main{display:grid;grid-template-columns:2fr 1fr 1fr;gap:12px}figure{margin:0;min-width:0}img{width:100%;height:45vh;object-fit:contain;background:#090d12}figcaption{margin-bottom:8px}section{margin:18px 0;display:flex;align-items:center;gap:16px;flex-wrap:wrap}input{flex:1;min-width:160px}button{font:inherit;padding:5px 16px}output{font-variant-numeric:tabular-nums}
</style>
<h1>425 方巾试次本地回放</h1>
<section><button id="play">播放</button><input id="seek" type="range" min="0" value="0" aria-label="回放位置"><output id="clock"></output></section>
<main><figure><figcaption>主视角</figcaption><img id="head" alt=""></figure>${wrist("left", "左腕")}${wrist("right", "右腕")}</main>
${hasGrippers ? "<p>position[0] 记录夹爪位置。接触力需要单独测量。</p>" : ""}<p id="states"></p>
<script>
const series=${JSON.stringify(series)};
const grippers=${JSON.stringify(grippers)};
const gripperBySource={}, gripperWithoutSource={};
for(const key of ["left","right"]){
  gripperBySource[key]=grippers[key].filter(sample=>sample[2]!==null)
    .map(sample=>[sample[2],sample[1]]).sort((a,b)=>a[0]-b[0]);
  gripperWithoutSource[key]=grippers[key].filter(sample=>sample[2]===null);
}
const keys=Object.keys(series).filter(k=>series[k].length);
const el=id=>document.getElementById(id);
const start=${Number.isFinite(windowStart) ? windowStart : "null"}??(keys.length?Math.min(...keys.map(k=>series[k][0][0])):0);
const stop=${Number.isFinite(windowEnd) ? windowEnd : "null"}??(keys.length?Math.max(...keys.map(k=>series[k][series[k].length-1][0])):0);
el("seek").max=stop-start;let playing=false,anchor=0;
function latest(data,t){let a=0,b=data.length;while(a<b){const m=(a+b)>>>1;if(data[m][0]<=t)a=m+1;else b=m;}return a?data[a-1]:null;}
function positionAt(key,frame,t){
  const frameSource=frame[2];
  if(frameSource!==null){
    const match=latest(gripperBySource[key],frameSource);
    if(match && (frameSource-match[0])+(t-frame[0])<=500) return match[1];
  }
  const fallback=frameSource===null?grippers[key]:gripperWithoutSource[key];
  const match=latest(fallback,frame[0]);
  return match&&t-match[0]<=500?match[1]:null;
}
function draw(){
  const t=start+Number(el("seek").value);
  el("clock").textContent=new Date(t).toLocaleTimeString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false,fractionalSecondDigits:3,hour:"2-digit",minute:"2-digit",second:"2-digit"});
  for(const key of ["head","left","right"]){
    const frame=latest(series[key],t), img=el(key);
    const visible=frame&&t-frame[0]<=${holdMs};
    if(visible){if(img.getAttribute("src")!==frame[1])img.src=frame[1];}else{img.removeAttribute("src");}
    const output=el(key+"-position");
    if(output){
      const position=visible?positionAt(key,frame,t):null;
      output.textContent=position===null?"缺失":String(Number(position.toPrecision(7)));
    }
  }
  const state=key=>{const sample=latest(series[key],t);return sample&&t-sample[0]<=2200?sample[1]:"—";};
  const infer=state("inference"),record=state("recording");
  const iv=["未初始化","初始化中","已就绪","推理中","停止中","已关闭","需要接管","恢复中"];
  const rv=["未知","未录制","录制中","已暂停","封包中","处理音频中"];
  el("states").textContent="推理 "+(iv[infer]??infer)+"　　录制 "+(rv[record]??record);
}
function pause(){playing=false;el("play").textContent="播放";}
function tick(){if(!playing)return;el("seek").value=Math.min(stop-start,performance.now()-anchor);draw();if(Number(el("seek").value)>=stop-start){pause();return;}requestAnimationFrame(tick);}
el("play").onclick=()=>{if(playing){pause();return;}if(Number(el("seek").value)>=stop-start)el("seek").value=0;playing=true;el("play").textContent="暂停";anchor=performance.now()-Number(el("seek").value);tick();};
el("seek").oninput=()=>{anchor=performance.now()-Number(el("seek").value);draw();};draw();
</script></html>`;
    fs.writeFileSync(output, html);
}
