# D1 订单分装与载碗交付

XR Harness 在 425 的 EX001 Client 容器内按相机源时间配对头部、左腕和右腕画面，用 OpenCV 分别读出黄碗、薄荷绿碗内各色积木的数量。现场输入 `start` 后，官方 WALL-X Client 执行动作。Harness 负责起点检查、库存和阶段判断、停机确认与取证。Case 4、6 可在 106 加入百炼视觉复核。

## 从克隆目录开始

在仓库根目录打开 PowerShell，使用 Python 3.12。下面的工单、评分和测试可以离线运行。后续 PowerShell 示例都在 `d1_harness` 目录中执行。

```powershell
cd d1_harness
python -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
& $python -X utf8 . plan 4
& $python -X utf8 . plan 4 --recover
& $python -X utf8 . grade 1 4 6
& $python -m unittest discover -v
```

在 Linux 或 macOS 上，虚拟环境中的解释器为 `.venv/bin/python`。把 `plan` 后的数字换成 1 至 6，可以看到该题的摆场、官方原句、运行阶段、时限和评分项。`grade` 按公布顺序接受各项分数。尚未辨清的项目填 `'?'`，例如 `grade 4 6 '?' '?'`。[D1 工单](official_d1.json) · [A 榜原表](../bright-xr-harness-records-328d325/instructions/official_a.json)

## 425 安装与现场启停

106 通过有线访问工位 425，机器人地址为 `10.230.20.24`。在 106 的 PowerShell 从当前源码生成安装脚本并复制到剪贴板。

```powershell
& $python build_field.py
Get-Content -LiteralPath '.\425-准备D1.bash' -Raw -Encoding UTF8 | Set-Clipboard
```

在 425 的 `ex001_client-robot_client-1` 容器中，将剪贴板内容粘入 Bash。脚本校验程序包的 SHA-256，将其装入 `~/.local/share/bright-d1/`，并执行只读 `check 1`。容器沿用官方 ROS 2、Python 3.10+、OpenCV 与 NumPy。

首次测 Case 1 时，将两个开口朝上的碗放在桌中央、一块红积木放在左侧、交付框放在右前方。由现场确认原会话已停、设备无告警、工作区已清空且急停可用，再在同一终端运行所选工单。

```bash
~/.local/share/bright-d1/d1 check 1 && ~/.local/share/bright-d1/d1 run 1
```

在隐藏输入提示下输入 WALL-X 密钥。预检读取三路新画面和推理空闲状态；配对的三个源时间相差最多 80 毫秒。输入 `status` 可看阶段、推理状态和两碗库存。输入 `start` 才会启动本轮，`stop` 或 Ctrl+C 结束。程序将停止信号交给本轮启动的 Client 进程组，依次确认 Client 退出和两次新的空闲状态。需要交付时，由现场确认整只薄荷绿碗已入框且夹爪已经松开，再输入 `placed`。[官方 EX001 Client](https://x2robot.com/docs/quantax1pro/v1/model-development/wallx-api/client-run)

## 六个 Case

在上面的 `check` 和 `run` 命令中替换题号。每题从首次启动起计 480 秒。相机持续看不清时，`status` 会显示可见下限或上次确认的库存及时间。每只碗独立计数，连续新画面达到 1 秒可确认稳定数量；裁判移走积木后，读数也可以减少。

| Case | 摆场与工单 | Harness 如何判断 |
| --- | --- | --- |
| 1 | 桌面一块红积木，放进黄碗 | 黄碗稳定出现一红后请求停机。回放复核夹起、入碗。 |
| 2 | 红 3、蓝 2、绿 1；最右红块入黄碗，其余不动 | 以机器人视角确定最右红块，记录其余积木相对两碗的位置。入碗后逐块核对，含同色干扰。 |
| 3 | 两红入黄碗，一蓝入薄荷绿碗 | 输入一次 `start`。任意一碗先满都继续等另一碗。两碗同时达标并稳定 1 秒后请求停机，空闲后用新画面复核。 |
| 4 | 两碗在桌后两端，相距 350 mm。完成分装后把薄荷绿碗端到右前方 | 输入一次 `start` 完成分装与端碗。现场报告 `placed` 后，核对停机、库存和碗的位置持续稳定 1 秒。 |
| 5 | 两红入黄碗后，裁判取回一红放到桌上 | 首段结束且现场确认双臂已远离、无待执行动作，裁判才介入。人员退出、黄碗降为一红后输入 `start 2` 补回并分装，`start 3` 交付。 |
| 6 | 深灰桌垫上另有橙色积木。完成分装并交付，橙块留在原位 | 起点检查橙块。输入一次 `start` 完成整题，保留“橙色积木不要放”的约束。交付后由现场输入 `placed`。 |

Case 3 还检查松爪前的目标碗。同一腕持续夹着蓝块从黄碗外进入碗口，或夹着红块进入薄荷绿碗口时，程序用连续两帧的位置及碗沿大小变化确认接近，再请求停机。若其他机位已证实某色足额，同一腕松开后再次夹起该色也会触发复核。[松爪前错碗判断的录像验证](runs/local-observation-20261128190914-VcaEFL/case3-prerelease-replay.json)

## Case 4、6 的纠错与百炼复核

在 425 已安装当前版本后，可直接使用本地视觉和单会话纠错工单。

```bash
~/.local/share/bright-d1/d1 check 4 && ~/.local/share/bright-d1/d1 run 4 --recover
```

将题号换为 `6` 可测 Case 6。`--recover` 将逐块核对、配额和取回规则追加在官方原句后，一次传给 WALL-X。错放的红块或蓝块优先补入缺额的目标碗，多余积木逐块退回已确认的桌面空处。Harness 输出具体的来源碗、颜色、目的地，再用新画面核对实际转移。起点只有数量下限时，取回确认还需要跟踪同一只夹爪取出、移动和释放的证据。运行中的观察结果写进日志，模型执行启动时收到的整句。

要并行使用百炼，在 Windows 106 接入 `10.230.20.47` 的工位有线链路后，运行下列命令。首次配置会在本机提示输入北京业务空间 ID 和隐藏的百炼 Key。配置器将 `qwen3.8-flash`、对应工作空间的接口和密钥保存在当前 Windows 用户环境变量 `AGENT_MODEL`、`AGENT_CHAT_URL`、`AGENT_API_KEY`。

```powershell
& $python configure_bailian.py
& $python start_dual.py 4 --recover
```

保持 106 终端打开，将它打印的整条 Bash 粘进 425 Client 容器，再由现场输入 `start`。106 检查配置并提供本次下载地址、SHA-256 和复核端点，模型密钥保存在 106。改测 Case 6 时，将 106 命令中的题号换成 `6`。

XR Harness 先使用本地库存；百炼若发现疑似错放，106 会在首答返回后选取更新的三路画面再次询问。两次确认同一只碗、同一颜色，且当前图像和本地证据仍一致时，才补记可见下限。遮挡、过期答复和本地确数冲突分别写入事件记录。普通运行在持续确认错放或超量后结束；纠错运行保留同一 Client 会话继续核验。

## 录像回放与评分

机器人端录像目录为 `~/d1-runs/<轮次>/`。`frames.jsonl` 索引三路 JPEG，并记录各碗分色下限 `bowls`、连续确认状态 `stable_stock` 和适用工单的夹持、接近证据 `grasps`、`placements`。`events.jsonl` 保存现场操作、开始、停止与库存修正。106 的采集目录另用 `samples.jsonl` 保存各机位源时间和接收时间。

下面的 Case 3 命令读取仓库中的三路录像。Case 4 示例按源时间选取同一组图像，并对 19:55 一轮做本地回放；添加 `--send` 会把所选图像发送给已配置的百炼服务并产生 API 用量。

```powershell
& $python -X utf8 . replay 3 './runs/local-observation-20261128190914-VcaEFL'
& $python -X utf8 bailian_review.py 4 './runs/20261128-195506-c4-retry' --at '2026-11-28T19:55:35+08:00'
& $python -X utf8 dual_replay.py './runs/20261128-195506-c4-retry'
```

回放 20:40 的 Case 4 主录与续录，检查第二块蓝积木及第一条纠错计划，可运行下列命令。它读取仓库 `field_pack/425_d4` 下的两段实拍，将 JSON 写到标准输出，并用退出码报告与存档结果是否相符。录像放在其他目录时，可传入 `--data-root`，指向同时包含 `field_pack` 和 `d1_harness` 的目录。

```powershell
& $python -X utf8 replay_case4_recovery.py
```

右爪在相机源时间 20:41:38.944 放下第二块蓝积木。新版在 20:41:39.956 连续确认薄荷绿碗至少两蓝，比旧版提前 21.54 秒。续录里的蓝块相贴，90 组三路画面中有 73 组能辨出至少两块。该轮的第一个纠错计划是从薄荷绿碗取一红补入黄碗，原录像中验证成功的取回次数为 0。[源时间、逐轮对照与三路证据](runs/20261128-203912-c4-8f5tjmb5/mint-replay.json)

A 榜每题满分 10 分。评分结合三路录像逐项填写，包括 Case 2 其他积木是否移动、Case 5 裁判干扰后的补回、交付时是否松手及积木是否洒出。B 榜盲测按现场工单核对目标物、数量和评分项。
