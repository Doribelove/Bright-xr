# 现场录制

在 Windows 观察电脑的 `d4_harness` 目录中准备 Python 3.12 和 Node.js 22.4 以上版本。

```powershell
py -3.12 -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -r requirements.txt
node --version
```

用工位当前 IPv4 和已登记的 Portainer 实例 ID 启动本地观察。两个参数使用现场值。也可以在本地设置环境变量 `BRIGHT_ROBOT_ADDRESS` 和 `BRIGHT_PORTAINER_INSTANCE` 后直接运行启动脚本。

```powershell
$address = Read-Host 'Station IPv4'
$instance = Read-Host 'Registered Portainer InstanceID'
./launch-local-observer.ps1 -RobotAddress $address -ExpectedInstanceId $instance
```

脚本先读取该地址的 Portainer 状态和三路整机页面，核对工位身份后再订阅推理状态。收到空闲状态后，采集器订阅头部、左右腕、推理和录制状态。终端显示 `cameraReady=True`、已见平铺时，现场人员可在 EX001 客户端 Bash 执行[推理命令](../425-现场启动.txt)。密钥在该终端提示时输入。任务指令为 **把方巾对折一次。** 一折结束，在原推理终端按 `Ctrl+C`。

原始录像默认写到仓库根目录的 `field_pack/425_d4`。可用 `-RawRoot` 指定其他目录。观察结果在 `d4_harness/runs` 下每轮独立保存。每路请求约 6 FPS，采集上限 600 秒（含准备时间）。原始采集结束后会生成三路 HTML 回放。

在上述目录中可进行离线语法检查。

```powershell
node --check ./field/Observe-D4.cjs
node ./field/Observe-D4.cjs --help
foreach ($script in './launch-local-observer.ps1','./field/Check-425.ps1') {
    $syntaxErrors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile(
        (Resolve-Path $script).Path, [ref]$null, [ref]$syntaxErrors)
    if ($syntaxErrors) { throw ($syntaxErrors -join [Environment]::NewLine) }
}
```
