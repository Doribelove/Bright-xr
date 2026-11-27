# D4 Case 1 验证记录

425 的两次摆布发生在同一次 WALL-X 会话中，指令为「把方巾对折一次。」观察器使用主视角与双腕的同步图像。下表的时间取自新版对已有录像的回放，使用北京时间。

| 工单证据 | 第一轮 | 第二轮 |
| --- | --- | --- |
| 取角或带布 | 22:52:19.186 提示侧边夹持，22:52:23.197 识别到右侧单独带布 | 双爪夹住近边后向远边移动，于 22:56:06.516 确认 |
| 翻向对边 | 单侧带布后撤爪，于 22:53:10.499 检出卷皱 | 22:56:07.020 两夹点进入对侧区域 |
| 放下 | 重试后于 22:54:02.315 观察到首次稳定半幅折层候选 | 22:56:08.524 确认双腕松开，两角对齐程度需结合原图复核 |

[两轮回放的阶段事件、历史对照及逐帧 SHA-256](verification.json) · [起始投影比较](start-comparison.json) · [先前录像的人工标注](ground-truth.json) · [历史回放验证](historical-comparison.json)

第二轮同一段录像独立运行两次，逐帧输出的 SHA-256 相同。两轮的起点比较分别使用 7 组稳定三路画面。第二轮挂环位于远左角，第一轮位于远右角。四角最大投影位移为参考近边宽度的 42.72%，挂环位移为 94.83%。

## 运行测试

安装 `requirements.txt` 后，在 `d4_harness` 目录执行以下命令。

```sh
python -m unittest discover -v
```

测试包含合成布、模拟双爪、时间配对、状态转换及开闭夹判读。4 项实拍回归需要原始采集包。设置以下两个环境变量后，同一条测试命令即可同时运行实拍回归。

| 环境变量 | 内容 |
| --- | --- |
| `D4_RECORDINGS` | 存放各次 `local-observation-*` 采集目录的父目录，含每路 JPEG 与 `samples.jsonl`。 |
| `D4_REFERENCE_FRAMES` | 425 在 22:48 开始的这次完整采集所对应的 `observation/live-frames.jsonl`。 |

对独立录像运行 `replay.py` 可生成本机三路报告。已保存验证用回放输出时，可运行以下命令重算两份验证结果。

```sh
python validate_microcases.py /path/to/verified
python validate_425.py --outputs /path/to/historical-replays
```

第一个目录包含 `round1`、`round2`、`round2-repeat`、`both`、`previous`、`negative`、`terminal` 这七份回放输出。第二个目录包含 `fold`、`full`、`end-only`、`no-run`。验证程序读取这些目录中的阶段日志与摘要，独立重复性检查额外读取第二轮的逐帧结果。
