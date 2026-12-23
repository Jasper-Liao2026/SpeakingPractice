# Python 后端开发环境

使用 Windows 11 x64 和 CPython 3.12 x64。在仓库根目录运行 `pwsh -File scripts/prepare-speech.ps1` 准备原版离线资源。以下 PowerShell 命令在 `backend/` 中执行。锁文件按该平台记录开发和运行依赖的版本及 wheel 散列。

```powershell
py -0p
# 常规 CPython 安装用 py -3.12。若列表显示 Astral 的解释器，按列表中的完整标识选择。
py -3.12 -m venv .venv
# 本开发机使用 py -V:Astral/CPython3.12.16 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install --require-hashes --only-binary=:all: -r requirements.lock
& $python -m pytest -q
& $python -m ruff check .
& $python -m mypy speaking_practice
& $python -m build --no-isolation
```

## T004 隔离宿主

在项目根目录准备好前端和上面的 Python 环境后运行以下命令。使用 Windows 11 x64、Rust、Node 和 WebView2。隔离测试直接从 `.venv/pyvenv.cfg` 解析基础解释器，使用标准库和源码入口。请先关闭其他隔离窗口。

```powershell
npm run build
Set-Location src-tauri
cargo test --locked --features python-sandbox --bin speaking-practice
cargo build --locked --features python-sandbox,tauri/custom-protocol
Set-Location ..
node scripts/check-python-host.cjs
```

最后一条命令通过 Playwright 操作刚构建的 WebView2 程序。脚本使用临时浏览器目录、静音播放和回环调试端口，重复启动后检查只有一个 Python 进程，再终止这次测试启动的子进程以验证恢复。若刚执行过默认构建，先重新运行上面的隔离构建命令。脚本会拒绝启动带有旧库路径标识的程序。

手动试用时，从仓库根目录运行 `npm run tauri -- dev --features python-sandbox`。带有「Python 隔离测试」标题的窗口只使用内存样本，模拟配置状态、回复、转写、评分和短测试音。请使用测试文本和合成样本，勿输入个人密钥。关闭窗口或后端重建后数据清空。默认构建和桌面快捷方式仍走原有后端。

## T002 语音冻结试验

```powershell
& $python freeze_speech.py
```

脚本从 [T001 资源清单](../specs/002-python-backend/baseline/environment.json) 选取同版模型、音色、词典和许可，校验散列后生成 `dist/speech-probe/` 和目录内的 `sha256.json`。PyInstaller 会重建该输出目录。脚本复制整个目录到包含中文和空格的临时路径，只保留系统目录作为 PATH，在不同工作目录执行以下两种自检，退出后清理副本。

- `speech-probe.exe --runtime` 检查 Python、内存 SQLite JSON 和系统根证书加载。耗时 `runtimeMs` 包括进程启动、检查和退出。
- `speech-probe.exe` 在上述检查后启动独立子进程。Kokoro 用 af_heart 合成固定英文，按旧版测试规则转为 16 kHz 并补静音至 10 秒。Silero 分别检测全静音与这段样本，Whisper 转写后对比原句。`elapsedMs` 包含子进程启动、加载、推理和退出。两项均不访问麦克风、个人练习数据、凭据或云服务。

目录式冻结包仍需整体复制到没有开发工具的 Windows 11 x64 进行断网复测。在目标机用 PowerShell 分别执行上述两项，核对退出码、输出与 `Get-Process -Name speech-probe -ErrorAction SilentlyContinue`。开发机限制 PATH 只能检查路径依赖。正式发布前还需审查 eSpeak NG 的 GPL 及对应源码义务、Python 与 NumPy 依赖、OpenSSL、Windows 运行库和冻结引导程序的再分发条款。

断网后从冻结目录运行 `powershell.exe -NoProfile -File .\verify-offline.ps1`。脚本核对目录清单、运行时、模型输出和进程退出，输出 JSON。请将报告保存到冻结目录以外。清单用于发现文件遗漏或损坏。目标机未安装开发环境及已断网这两项需单独核实。

Sherpa ONNX 1.12.36 的 Windows 绑定校验中文绝对路径时可能报告模型不存在。模型子进程按程序所在位置解析资源目录，在专用进程里切到此目录，再向绑定传递固定的 ASCII 文件名。后续接入常驻模型进程时也要隔离这一步，避免影响业务进程。
