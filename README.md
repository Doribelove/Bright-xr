# BRIGHT · Agent + Harness + WALL-X

BRIGHT 是具亮计划黑客松的双臂机器人项目，用双臂折叠并收纳方巾，按颜色分拣积木。

## 实机演示

### D4 · 方巾折叠入框

双臂将方巾连续对折两次，右爪把折好的方巾放进黑框。动图以 2 倍速播放。

![双臂折叠方巾，右爪将方巾放入黑框后撤离](media/d4-towel-fold.gif)

### D1 · 红蓝积木分碗

机器人从混色积木中依次挑出两块红色积木放进黄碗，再把一块蓝色积木放进绿碗。动图以 2 倍速播放。

![两块红积木进入黄碗，一块蓝积木进入绿碗](media/d1-block-sorting.gif)

## 系统架构

| 组件 | 职责 |
| --- | --- |
| Agent | 把任务拆成可观察的阶段，根据当前画面选择下一步。以方巾一折为例，依次是夹住同一条边的两个角、翻向对边、放平松爪。[阶段定义](d4_harness/case_coach.py) |
| Harness | D1 编排分拣任务，检查起始库存与完成条件。人工启动后，Harness 向 EX001 Client 请求开始或停止推理，并等待空闲回报。D4 观察器以只读方式同步头部和双腕画面，标记抓取、翻边、松爪及重抓的时刻。 |
| WALL-X | 接收任务指令和机器人观测，返回双臂动作供机器人执行。D4 一折的实机流程由操作者把「把方巾对折一次。」交给 EX001 Client，Client 直接与 WALL-X 同步通信。 |

## 接口与配置

| 用途 | 接口与参数 |
| --- | --- |
| 动作推理 | EX001 Client 连接 `wss://maas-api.x2robot.com/v1/vla/wallx`。双臂配置为 `quanta_x1_pro/gripper-g`，同步推理参数为 `action_horizon=32`、`control_dt=0.005`、`interpolate_multiplier=7`。在现场终端的隐藏提示中输入密钥。[启动参数](d4_harness/425-现场启动.txt) · [官方 Client 文档](https://x2robot.com/docs/quantax1pro/v1/model-development/wallx-api/client-run) |
| 现场观察 | Node.js 22.4+。设置 `BRIGHT_ROBOT_ADDRESS` 和 `BRIGHT_PORTAINER_INSTANCE` 后，观察器通过 `ws://<station>:9090/` 订阅三路相机、推理和录制状态。[现场配置与启动](d4_harness/field/README.md) · [ROS 话题](d4_harness/field/Observe-D4.cjs) |
| 本机图像复核 | Ollama 接收主视、左腕、右腕拼图，返回对物体、夹持状态和遮挡的描述。适配器调用 `POST http://127.0.0.1:11434/api/chat`，无需 API 密钥。[适配器](d4_harness/qwen_local.py) · [Ollama API](https://docs.ollama.com/api/chat) |
| 云端图像复核 | 百炼使用 `/compatible-mode/v1/chat/completions`，对应配置为 `AGENT_CHAT_URL`、`AGENT_MODEL`（如 `qwen3.8-flash`）和 `AGENT_API_KEY`。DeepSeek 使用 `https://api.deepseek.com/chat/completions` 和 `DEEPSEEK_API_KEY`。[环境变量示例](.env.example) |

## 离线回放与测试

在仓库根目录打开 PowerShell，用 Python 3.12 建立环境。后续命令均在 `d4_harness` 目录运行。

```powershell
cd d4_harness
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -r requirements.txt
./.venv/Scripts/python.exe -m unittest discover -v
```

回放自己的采集目录时，输入目录需包含 `samples.jsonl` 和三路 JPEG。运行下面的命令，打开输出目录中的 `report.html`，即可按事件查看三个视角。

```powershell
./.venv/Scripts/python.exe replay.py ../recordings/trial-01 --out ../review/trial-01
```

需要用实拍数据运行回归测试时，将 `D4_RECORDINGS` 设为各次采集的父目录，将 `D4_REFERENCE_FRAMES` 设为对应的逐帧记录 `live-frames.jsonl`，再执行同一条测试命令。

### 用本机 Qwen 查看一帧

启动 Ollama 0.7.0 或更新版本的本机服务。使用命令行部署时，在单独的终端运行 `ollama serve`。首次使用先下载视觉模型，之后可离线复核。[Qwen2.5-VL 3B 模型](https://ollama.com/library/qwen2.5vl:3b)

```powershell
ollama pull qwen2.5vl:3b
./.venv/Scripts/python.exe qwen_local.py ./head.jpg ./left.jpg ./right.jpg
```

将三个文件名换成同一时刻的主视、左腕和右腕图片。默认模型为 `qwen2.5vl:3b`，默认端口为 `11434`。可通过 `BRIGHT_QWEN_MODEL` 和 `BRIGHT_OLLAMA_PORT` 调整。
