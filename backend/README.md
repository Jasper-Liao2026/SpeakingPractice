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

## T004–T015 隔离宿主与模块验证

在项目根目录准备好前端和上面的 Python 环境后运行以下命令。使用 Windows 11 x64、Rust、Node 和 WebView2。隔离测试直接从 `.venv/pyvenv.cfg` 解析基础解释器，使用标准库和源码入口。请先关闭其他隔离窗口。

```powershell
npm run build
Set-Location src-tauri
cargo test --locked --features python-sandbox --bin speaking-practice
cargo test --locked --features python-sandbox --test baseline -- --nocapture
cargo build --locked --features python-sandbox,tauri/custom-protocol
Set-Location ..
node scripts/check-python-host.cjs
```

隔离版 `baseline` 包含旧库往返及 T015 的双目录会话对照。只跑会话对照时，在 `src-tauri/` 运行 `cargo test --locked --features python-sandbox --test baseline compare_isolated_sessions -- --nocapture`。Rust 在临时库执行旧版命令，通过标准输入把操作、结果和模拟服务调用交给 `backend/tests/compare_session.py`。Python 在另一个临时库重放，使用固定语音和正常报告解析，逐步比较请求次数、参数、快照、错误、事件和音频。两端都不访问云端。

最后一条命令通过 Playwright 操作刚构建的 WebView2 程序。脚本使用临时浏览器目录、静音播放和回环调试端口。它检查单实例和静音检测，再把本机 Kokoro 回复转换成 10 秒测试录音，在内存中走预览、重复确认、并发对话与评分、翻译和分句回听。换钥撤权后，脚本终止测试启动的 Python 进程，检查模型回收、重启前后音频逐字节一致和仅手动重发。无需麦克风。若刚执行过其他 Rust 构建或测试，先重新运行上面的隔离构建命令。脚本会拒绝启动带有旧库路径标识的程序。

手动试用时，从仓库根目录运行 `npm run tauri -- dev --features python-sandbox`。带有「Python 隔离测试」标题的窗口使用宿主创建的临时 SQLite 和 WAV 目录。后端断开重建时复用历史，未确认的预览只保留在内存。窗口正常退出后宿主清理临时目录。窗口使用本机 Silero、Whisper 和 Kokoro 完成人声检测、转写和合成。DeepSeek 与腾讯云 SOE 使用内存传输，运行实际请求组装和响应解析，不联网。模拟回复为 `Pretty good!`，语言评分与发音评测各保留一项零分，便于验证部分结果。请只使用测试内容，勿输入个人密钥。默认构建和桌面快捷方式仍走原有后端。

隔离窗口只接受下列虚拟凭据。每次新开宿主都使用独立的内存槽位，初始已放入两组虚拟值，腾讯云上传授权初始关闭。同一窗口中的 Python 进程重建后，仍保留该窗口的凭据变更。

| 设置 | 可用测试值 | 预期 |
| --- | --- | --- |
| DeepSeek | `mock-key` 或 `mock-new` | 离线验证成功，首次配置或测试成功只产生一次问候。 |
| DeepSeek | `mock-invalid` | 模拟验证失败，保留原值。 |
| 腾讯云 | SecretId 为 `mockId`，密钥为 `mock-key` 或 `mock-new` | 保存不会开启授权。开启后再换钥、关闭或清除都会撤销授权。 |

Rust 单元测试以固定参数 `--fixture-speech` 重放旧版命令样例，使用固定语音字节和旧样例报告字段。隔离窗口不带该参数，网页没有切换模型或直接读取密钥的入口。

旧库往返测试由 Rust 在临时目录建立两个话题，依次交给 Python、Rust、Python 读写。不要指定实际聊天目录。凭据测试只用虚拟值，Windows 往返测试使用随机的 `SpeakingPractice.Test.<UUID>` 服务名，窗口内使用内存凭据。HTTPS 测试以模拟连接替代远端服务。

在 `backend/` 运行以下命令，单独比对旧版 Node 和 Python 常驻语音进程。需要事先准备好 `src-tauri/speech/`。模型比对在内存中处理固定测试样本，输出文本、进度、帧数和耗时。脚本还会用同一段 60 秒测试录音走预览、确认和回读，仅在确认后写入临时目录，结束即清理。首次加载和复用的耗时分开看。

```powershell
& $python -u tests/compare_speech.py
```

隔离宿主的 Python 业务进程只加载标准库和项目源码。对照脚本另用 NumPy 构造和比较样本。开发期的模型子进程用基础解释器以 `-I -B -S` 启动，只追加仓库源码和项目虚拟环境的依赖目录，在指定资源目录加载模型。以下冻结试验仍是早期探针，独立于常驻语音进程。

## T002 语音冻结试验

```powershell
& $python freeze_speech.py
```

脚本从 [T001 资源清单](../specs/002-python-backend/baseline/environment.json) 选取同版模型、音色、词典和许可，校验散列后生成 `dist/speech-probe/` 和目录内的 `sha256.json`。PyInstaller 会重建该输出目录。脚本复制整个目录到包含中文和空格的临时路径，只保留系统目录作为 PATH，在不同工作目录执行以下两种自检，退出后清理副本。

- `speech-probe.exe --runtime` 检查 Python、内存 SQLite JSON 和系统根证书加载。耗时 `runtimeMs` 包括进程启动、检查和退出。
- `speech-probe.exe` 在上述检查后启动独立子进程。Kokoro 用 af_heart 合成固定英文，按旧版测试规则转为 16 kHz 并补静音至 10 秒。Silero 分别检测全静音与这段样本，Whisper 转写后对比原句。`elapsedMs` 包含子进程启动、加载、推理和退出。两项均不访问麦克风、个人练习数据、凭据或云服务。

目录式冻结包仍需整体复制到没有开发工具的 Windows 11 x64 进行断网复测。在目标机用 PowerShell 分别执行上述两项，核对退出码、输出与 `Get-Process -Name speech-probe -ErrorAction SilentlyContinue`。开发机限制 PATH 只能检查路径依赖。正式发布前还需审查 eSpeak NG 的 GPL 及对应源码义务、Python 与 NumPy 依赖、OpenSSL、Windows 运行库和冻结引导程序的再分发条款。

断网后从冻结目录运行 `powershell.exe -NoProfile -File .\verify-offline.ps1`。脚本核对目录清单、运行时、模型输出和进程退出，输出 JSON。请将报告保存到冻结目录以外。清单用于发现文件遗漏或损坏。目标机未安装开发环境及已断网这两项需单独核实。

Sherpa ONNX 1.12.36 的 Windows 绑定校验中文绝对路径时可能报告模型不存在。模型子进程按程序所在位置解析资源目录，在专用进程里切到此目录，再向绑定传递固定的 ASCII 文件名。三个常驻模型进程启动时将工作目录设为同一个资源目录，不改变业务进程的工作目录。
