# BRIGHT · Agent + Harness + WALL-X

具亮计划黑客松双臂操作项目。本仓库由 Doribelove 整理，主分支保留 D4 方巾一折的三视角观察器、离线判读代码和实拍回归结果。D1 分拣的现场包和验证数据保存在同一仓库的历史版本中。[D1 现场版本与记录](https://github.com/Doribelove/Bright-xr/tree/6601e0e6d5e0a6ca33b76335f39e503deb1ca0fb/d1_harness)

## 比赛实机精选 · 55 秒

[![D1 实拍末帧：黄碗内两块红积木、绿碗内一块蓝积木](media/bright-hardware-preview.jpg)](https://raw.githubusercontent.com/Doribelove/Bright-xr/main/media/bright-hardware.mp4)

[打开或下载实机视频（MP4，14.1 MiB）](https://raw.githubusercontent.com/Doribelove/Bright-xr/main/media/bright-hardware.mp4) · 720p · 2× 回放 · 无声

| 成片时间 | 实拍画面能核对的动作 |
| --- | --- |
| 00:00–00:34 · D4 | 双臂将方巾连续对折两次。右爪把折好的方巾放进黑框，松爪后方巾留在框中。 |
| 00:34–00:55 · D1 | 两块红积木先后进入黄碗，一块蓝积木进入绿碗。双爪撤离后可以核对两个碗的数量。 |

两段取自 106 观察器采集的实机头部相机画面。视频展示动作与落点；各环节的控制权和验证范围见下表。

## 指令、观察与控制权

| 路径 | 各层做什么 | 证据覆盖 |
| --- | --- | --- |
| D4 比赛实机基线 | 操作者把任务「把方巾对折一次。」交给 EX001 Client。Client 与 WALL-X 同步交换观测和动作，由机器人端执行。106 订阅头部、双腕、推理和录制状态。 | 425 同一次会话中有两轮实拍。回放可核对带布、翻边和松爪的时间。D4 观察器没有运动指令出口。[两轮验证](d4_harness/validation/README.md) |
| Agent + Harness 分阶段执行 | Agent 按工单和视觉证据选择阶段。Harness 检查三视角的时序、起始库存和完成条件。D1 现场版在人工启动后可请求 Client 开始或停止，等候空闲回报。WALL-X 负责动作推理。 | D1 C1 有历史回放证据。C2 现场记录含 82 组三视角，启动后 15.718 秒首次检出黄碗内的红块。记录包含两种碗的末态计数；其他赛题的得分需独立验收。[D1 分项验证](https://github.com/Doribelove/Bright-xr/blob/6601e0e6d5e0a6ca33b76335f39e503deb1ca0fb/d1_harness/verification.json) |
| Qwen 视觉复核 | 从保存的画面描述工件、夹持与遮挡。归档的 D4 Case 6 百炼复核记录包含模型名 `qwen3.8-flash` 和 HTTP 200。早期架构草案另列过 `qwen3-vl-plus` 候选。 | 前者有实拍素材的云端复核记录。比赛当时本地运行的 Qwen 权重、服务版本以及它是否参与控制均未核实。下面的本机适配器是此次公开整理新增的回放入口。 |

## 接口和配置

| 接口 | 传输、输入与配置位置 |
| --- | --- |
| WALL-X 动作推理 | 官方 WebSocket `wss://maas-api.x2robot.com/v1/vla/wallx`。EX001 Client 使用 `quanta_x1_pro/gripper-g`、同步推理，`action_horizon=32`、`control_dt=0.005`、`interpolate_multiplier=7`。凭据由 Client 现场隐藏提示读入。[实际启动参数](d4_harness/425-现场启动.txt) |
| 只读现场观察 | 工位 HTTP 路径 `:9000/api/status` 和 `/xr/config/ex001-cam3.html` 用于身份及页面检查。观察器通过 `ws://<station>:9090/` 订阅 ROS 消息。头部为 `/camera_head_front/color/image_raw/compressed`，左右腕分别为 `/camera1/usb_cam1/image_raw/image_compressed`、`/camera3/usb_cam3/image_raw/image_compressed`。状态来自 `/x2robot_infer/inference_status` 和 `/recorder/bag_record_status`。[采集实现](d4_harness/field/Observe-D4.cjs) |
| 历史云端复核 | 百炼以 HTTPS POST 调用部署方的 `/compatible-mode/v1/chat/completions`，配置名为 `AGENT_CHAT_URL`、`AGENT_MODEL`、`AGENT_API_KEY`。另有 DeepSeek 观察器使用 `DEEPSEEK_API_KEY` 访问 `https://api.deepseek.com/chat/completions`。本次发布仅核查归档，服务当前可用性和 DeepSeek 的现场参与情况未验证。 |
| 本机 Qwen 回放 | 新增适配器把同一时刻的三张图片按主视、左腕、右腕拼成一张，经 HTTP POST 发送到本机 `127.0.0.1:<port>/api/chat`，输出单帧描述。服务为 Ollama，示例视觉模型为 `qwen2.5vl:3b`。适配器通过了模拟服务的请求/应答检查；真实模型的输出与延迟尚未验证。[适配器](d4_harness/qwen_local.py) · [模型与服务要求](https://ollama.com/library/qwen2.5vl:3b) · [Ollama API](https://docs.ollama.com/api/chat) |

[无密钥配置清单](.env.example)列出各入口读取的环境变量。现场脚本分别读取 `BRIGHT_ROBOT_ADDRESS`、`BRIGHT_PORTAINER_INSTANCE`。私有实拍回归用 `D4_RECORDINGS` 和 `D4_REFERENCE_FRAMES` 指定采集目录及逐帧记录。示例文件供查阅，命令从当前进程读取变量。

## 用本机 Qwen 复核一组三视角

先按下文建立 Python 环境并安装依赖。准备同一时刻的三张本地 JPEG。以下命令在 `d4_harness` 目录执行，最后一行使用你自己的图片路径。模型页要求 Ollama 0.7.0 或更新版本。首次准备权重需要联网，推理使用本机服务。

```powershell
ollama pull qwen2.5vl:3b
# Ollama 桌面服务已启动时可跳过下一行，否则在单独的终端运行
ollama serve
# 在工作终端运行
$env:BRIGHT_QWEN_MODEL = 'qwen2.5vl:3b'
$env:BRIGHT_OLLAMA_PORT = '11434'
./.venv/Scripts/python.exe qwen_local.py ./head.jpg ./left.jpg ./right.jpg
```

## D4 一折怎样验收

| 阶段 | 工单内容 | 回放中检查的证据 |
| --- | --- | --- |
| 夹角 | 两爪各夹同一条边的一个角尖，一起提起。 | 双腕夹持位置、两侧布边是否一起抬起 |
| 翻边 | 保持夹持，把手中的两个角分别翻向对边对应的角。 | 两个夹点的移动方向、各自到对应目标角的距离 |
| 放下 | 把上层贴到下层，两边落稳后松开双爪。 | 双腕张开、双爪撤离、首次落桌后的布形 |

`observed_stage` 描述画面中实际发生的动作，`stage` 记录已满足取证条件的阶段。例如，夹住侧边也能把布翻过去，回放会保留翻动时间，并把角尖位置列为待核。三句小工单和切换逻辑见[工单实现](d4_harness/case_coach.py)。

## 启动与离线复现

在仓库根目录打开 PowerShell，创建 Python 3.12 环境并安装固定版本的依赖。

```powershell
cd d4_harness
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -r requirements.txt
./.venv/Scripts/python.exe -m unittest discover -v
```

- **现场采集**使用 Node.js 22.4 或更高版本。从 106 启动本地观察器后，在 425 Client 容器的 Bash 中运行现场命令。命令在终端隐藏输入密钥，使用 EndPose 对应的 EX001 Client、同步推理和双臂返回配置。完成一折后，在启动终端按 `Ctrl+C`。[观察器配置与启动](d4_harness/field/README.md) · [425 现场命令](d4_harness/425-现场启动.txt)
- **离线回放**读取采集目录中的 `samples.jsonl` 和三路 JPEG。下例中的输入目录由现场采集产生，输出目录选在录像目录之外。打开输出的 `report.html` 即可按事件时间回看三路画面。

```powershell
./.venv/Scripts/python.exe replay.py ../recordings/trial-01 --out ../review/trial-01
```

## 425 的两轮实拍与离线复核

第一轮识别到单侧带布、卷皱落桌和重抓。第二轮方巾挂环换到远左，机器人抓近边翻向远边。离线回放在 22:56:06.516 识别到双侧带布移动，22:56:07.020 两夹点进入对侧区域，22:56:08.524 确认双腕松开。同一段第二轮录像独立回放两次，逐帧输出的 SHA-256 一致。[验证数据与复核说明](d4_harness/validation/README.md)

现场曾用过的对边对齐提示为「把方巾对折一次，让同一条边的两个布角分别对齐对边对应的两个角，贴到桌面再松手。」本次备份的启动命令采用官方原句。[官方 Client 启动文档](https://x2robot.com/docs/quantax1pro/v1/model-development/wallx-api/client-run)
