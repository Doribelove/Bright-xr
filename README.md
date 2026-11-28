# Bright-xr

[D1 六个 Case 的工单、425 安装脚本与启动命令](d1_harness/README.md) · [7 轮三路实机记录](d1_harness/runs) · [Case 3 松爪前错碗判定的录像验证](d1_harness/runs/local-observation-20261128190914-VcaEFL/case3-prerelease-replay.json)

425 号机的 D4 Case 1 方巾对折 harness。它读取 EX001 的主视角和左右腕相机，按时间戳配对三路画面，记录夹角、翻边、放下和重抓的时刻。WALL-X Client 接收的官方任务指令为 **「把方巾对折一次。」**

## 三个小工单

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

## 425 两轮实拍验证

第一轮识别到单侧带布、卷皱落桌和重抓。第二轮方巾挂环换到远左，机器人抓近边翻向远边。观察器在 22:56:06.516 识别到双侧带布移动，22:56:07.020 两夹点进入对侧区域，22:56:08.524 确认双腕松开。同一段第二轮录像独立回放两次，逐帧输出的 SHA-256 一致。[验证数据与复核说明](d4_harness/validation/README.md)

现场曾用过的对边对齐提示为「把方巾对折一次，让同一条边的两个布角分别对齐对边对应的两个角，贴到桌面再松手。」本次备份的启动命令采用官方原句。[官方 Client 启动文档](https://x2robot.com/docs/quantax1pro/v1/model-development/wallx-api/client-run)
