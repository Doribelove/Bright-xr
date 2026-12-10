const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

test("a lost status connection interrupts the idle post-roll", t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "d4-status-"));
    const originalSocket = globalThis.WebSocket;
    const originalArgs = process.argv;
    const sockets = [];
    t.mock.timers.enable({ apis: ["Date", "setTimeout", "setInterval"], now: 1700000000000 });
    t.mock.method(console, "log", () => {});
    globalThis.WebSocket = class {
        constructor() { sockets.push(this); }
        publish(topic, msg) {
            this.onmessage({ data: JSON.stringify({ op: "publish", topic, msg }) });
        }
        close() { this.onclose(); }
    };
    process.argv = [process.execPath, "Observe-D4.cjs", "--robot-address", "127.0.0.1",
        "--output-root", root, "--wait-for-run"];
    t.after(() => {
        // Let the recorder close its files while all sockets are still fake.
        t.mock.timers.tick(600000);
        globalThis.WebSocket = originalSocket;
        process.argv = originalArgs;
        fs.rmSync(root, { recursive: true, force: true });
    });
    require("./Observe-D4.cjs");
    const summary = path.join(root, fs.readdirSync(root)[0], "summary.json");
    const [camera, status] = sockets;
    for (const topic of ["/camera_head_front/color/image_raw/compressed",
        "/camera1/usb_cam1/image_raw/image_compressed", "/camera3/usb_cam3/image_raw/image_compressed"]) {
        camera.publish(topic, { data: "/9j/2Q==" });
    }
    const inference = state => sockets.at(-1).publish("/x2robot_infer/inference_status", { infer_state: state });
    const recording = () => sockets.at(-1).publish("/recorder/bag_record_status", { bag_record_status: 1 });
    inference(3);
    inference(5);
    recording();
    t.mock.timers.tick(1500);
    inference(5);
    recording();
    status.close();
    t.mock.timers.tick(900);
    assert.equal(fs.existsSync(summary), false, "ended before reconnecting");

    t.mock.timers.tick(300);
    assert.equal(sockets.length, 3);
    inference(5);
    t.mock.timers.tick(600);
    recording();
    t.mock.timers.tick(1200);
    inference(5);
    recording();
    t.mock.timers.tick(600);
    assert.equal(fs.existsSync(summary), false, "counted idle before both topics resumed");
    t.mock.timers.tick(600);
    assert.equal(JSON.parse(fs.readFileSync(summary, "utf8")).reason, "idle with post-roll");
});
