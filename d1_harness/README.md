# D1 红积木入黄碗 · Case 1 / Case 2

两题使用同一条 EX001 → WALL-X 同步推理链路。harness 在 425 上配对头部和双腕的带时间戳画面，用头部图判断碗内库存和积木位置。现场输入 `start` 后，它把官方指令交给 Client；达到收尾条件后请求 Client 停止，并等待两次新的空闲状态回报。

| 工单 | 发给 WALL-X 的原句 | 现场判分 |
| --- | --- | --- |
| Case 1 | 把红积木放进黄碗。 | 夹起 4 分，放进黄碗 6 分 |
| Case 2 | 把最右边那块红积木放进黄碗；其他积木不要动。 | 选对最右红块 4 分，放进黄碗 4 分，其余积木未移动 2 分 |

## 用实机版本复现

从本分支取出 `d1_harness` 目录。普通电脑可先用 Python 3.10+ 查看工单，也可以把运行包解开逐行对比。以下命令均从该目录执行。

```bash
python3 field-versions/case2.pyz plan 2
python3 -m zipfile -e field-versions/case2.pyz ./case2-source
```

| 实机包 | SHA-256 |
| --- | --- |
| [Case 1](field-versions/case1.pyz) | `4258c0ea333a9d1c9a8d83be9eddc680181c39c1db0dee1f771e8ddc1767af62` |
| [Case 2](field-versions/case2.pyz) | `e883ab0866a519bcf0627c0dad6f910fb907eacf20a2c5f727873b9beac800eb` |

实机入口在 425 的 `ex001_client-robot_client-1` 容器，依赖官方 ROS 2 环境、Client、OpenCV 和 NumPy。把目录放入容器后选一题运行。以 Case 2 为例：

```bash
source /opt/xr/bot/setup.bash
python3 field-versions/case2.pyz run 2
```

Case 1 对应 `python3 field-versions/case1.pyz run 1`。密钥由 `WALLX_API_KEY` 或终端隐藏输入提供。看到「工单已载入」后，在同一终端输入 `status`。确认摆场、人员退出、设备停稳后输入 `start`；输入 `stop` 结束当前会话。

## 按失败时刻排查

| 终端现象 | 对照成功试次时看什么 |
| --- | --- |
| 提示「本容器已有 D1 harness 占控」 | 回到先前显示「工单已载入」的终端查看 `status`。`ready` 的 harness 也持有锁。遇到来源不明的会话，先找原操作者确认。 |
| 预检没有通过 | 检查头部和双腕的**源时间戳**。三路要能配成时间差 ≤80 ms 的一组，帧龄 ≤1.2 秒，还要收到两次新的空闲回报。 |
| Case 1 在 `start` 后仍处于准备状态 | 黄碗清楚可见且为空，台面上应只辨出一块散放的红积木。上一轮留在黄碗里的红块会改变起点库存。 |
| Case 2 在 `start` 后仍处于准备状态 | 用 `status` 对照实物计数。两只空碗、目标和其余积木需连续至少三组且跨度 ≥0.5 秒保持可辨。最右红块按机器人头部图的横坐标判定，与次右红块至少相差图宽的 2%。实机包支持额外的蓝色干扰块。 |
| 黄碗已经有一块红积木，却提示其余积木未核实 | 找到头部图中原先最右的红块，检查黄碗新增红块的那一帧。程序按颜色和相对两碗的位置重新匹配其余每一块；夹爪遮挡、选错红块和碰动旁块都值得逐帧看。 |
| Client 启动后退出，机械臂没有完成抓取 | 使用下方诊断版，对照 `events.jsonl` 的退出码、ROS 状态、是否曾进入运行态和 Client 阶段标记。先定位失败发生在模式切换、推理启动还是运行中。 |

每次运行会打印 `~/d1-runs/<轮次>/`。先在 `events.jsonl` 找「现场启动本段」及停机原因，再在 `frames.jsonl` 用源时间找相邻三视图。Case 2 的一轮实机记录有 82 组三视图，启动后 15.718 秒首次记录到黄碗一红。核对“其他积木未移动”时，需回看动作经过。Case 1 的历史头部录像在 27.259 秒出现库存稳定的停机候选。[验证数据](verification.json)

## 诊断版源码

目录内的 Python 源码和 [安装脚本](install-425.bash) 是增加 Client 故障日志后的版本。脚本把程序装在容器用户目录并执行只读预检，随后可在现场终端运行 `~/.local/share/bright-d1/d1 run 2`。本地装有 OpenCV 和 NumPy 后，可运行：

```bash
python3 -m unittest -q
python3 build_field.py
```

视觉识别见 [rsi_vision.py](rsi_vision.py)，目标选择、库存与旁块位置匹配见 [work_order.py](work_order.py)，三视图预检、Client 启停和记录见 [field.py](field.py)。
