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

## T016 候选安装包

**开发机只运行隔离检查。** 0.2.0 与旧版共用产品标识和升级标识。安装会影响原版。直接双击候选程序会使用原聊天目录、系统凭据和真实服务。请勿在日常练习账户中安装或直接启动。源码默认构建仍为 0.1.0。

准备好上述 Python 环境及根目录 README 所列前端、Rust 和 Windows 构建工具。在仓库根目录用 PowerShell 7 执行。首次准备依赖、WiX 和模型需要网络。构建前退出此前的候选窗口，以免占用输出文件。

```powershell
npm ci &&
    pwsh -NoProfile -File scripts/build-candidate.ps1 &&
    .\backend\.venv\Scripts\python.exe backend/verify_candidate.py --window
```

[构建脚本](../scripts/build-candidate.ps1) 用 `-ModelsOnly` 准备语音资源，再由 [冻结脚本](freeze_backend.py) 按 T001 清单校验并挑选模型、词典、音色和许可。PyInstaller 会重建 `backend/dist/sp-backend/`。业务进程和三个工作进程共用其中的解释器，最终安装目录无需 Node 或 Python 开发环境。只用 [候选配置](../src-tauri/tauri.candidate.conf.json) 和 `python-candidate` 一起构建。测试机须已安装 WebView2，MSI 不会自动下载。

[检查脚本](verify_candidate.py) 使用 Tauri 缓存的 WiX 3.14.1 解包，核对安装目录、版本、升级标识、架构、宿主封装标记和每个文件。MSI 和同名 `.files.json` 位于 `src-tauri/target/t016/release/bundle/msi/`。每次重新构建后须一起更新两份文件。`--window` 额外把解包内容放进临时中文路径，调用 WebView2 验证脚本。它只传入 `--isolated-test`，使用临时库、内存凭据和模拟响应。隔离窗口的虚拟凭据与源码版相同。

单独验证暂存程序和比较合成时，可用以下命令。旧版基准还需先运行不带 `-ModelsOnly` 的资源准备命令。基准只启动相应的语音进程，在静音 Edge 中测播放事件，默认将结果写入临时目录。去掉 `--smoke` 可跑全部样本。

```powershell
$candidate = (Resolve-Path src-tauri/target/t016/release/speaking-practice.exe).Path
node scripts/check-python-host.cjs --candidate $candidate
node scripts/benchmark-reply.cjs --backend node --smoke
node scripts/benchmark-reply.cjs --backend python --candidate $candidate --smoke
```

### 干净机离线走查

1. 使用没有个人数据、开发环境或云密钥的 Windows 11 x64 测试机，准备中文用户名和预装的 WebView2。旧版可在开发机的独立源码目录检出 `1df6e3b` 后按该版 README 执行 `npm ci`、`pwsh -File scripts/prepare-speech.ps1` 和 `npm run tauri -- build --bundles msi` 重建。保留旧版包与资源清单。
2. 将候选 MSI、同次生成的 `.files.json` 和 [只读核对脚本](../scripts/verify-candidate-files.ps1) 放在同一测试目录。断网后分别走全新安装和从旧版升级两条路径。升级前退出旧程序，仅使用合成历史和测试音频。在安装、修复、卸载重装之后，从测试目录运行下列命令，按实际安装目录调整参数。脚本仅核对文件完整性，无法证明文件来源或真实安装行为。

```powershell
$app = Join-Path $env:ProgramFiles 'SpeakingPractice'
powershell.exe -NoProfile -File .\verify-candidate-files.ps1 -Msi .\SpeakingPractice_0.2.0_x64_zh-CN.msi -InstallDir $app
if ($LASTEXITCODE -eq 0) {
    & (Join-Path $app 'speaking-practice.exe') --isolated-test
} else {
    throw '文件校验失败，停止测试'
}
```

3. 确认标题含「Python 隔离测试」，输入测试文字并回听合成。最小化后重新执行上述校验和启动命令，确认原窗口恢复并聚焦，没有新开窗口。仅在获准使用测试麦克风时录一段无个人信息的英语，检查预览、丢弃、确认和回听。记录控制台弹窗、额外下载、退出后 `Get-Process -Name speaking-practice,sp-backend -ErrorAction SilentlyContinue` 的结果。隔离库随窗口关闭清理，无法验证跨安装的数据保留。
4. 只在以上专用测试账户中用正常快捷方式核对升级后的合成历史、设置、回听及重启。旧版回退按[切换与回退](../specs/002-python-backend/plan.md#切换与回退)执行。不要用旧快照覆盖当前库。真实联网、计费与上传留到 T017 单独授权。

包内 `backend/speech/licenses/` 保存模型许可、来源和 Python、NumPy、PyInstaller 许可。发布前还需逐项核实 eSpeak NG 对应源码提供方式、OpenSSL、libffi、Windows 运行库与其他随包二进制的再分发条件。

## T017 识别对照与 T018 回退演练

从仓库根目录执行。先按上文准备完整旧版语音资源和匹配源码的候选 MSI。请等构建、原生窗口检查和其他负载结束再计时。此处只使用合成样本、临时库和模拟凭据状态。

```powershell
& .\backend\.venv\Scripts\python.exe -u backend/tests/benchmark_recognition.py "$env:TEMP\recognition.json"
Set-Location src-tauri
cargo test --locked --features python-candidate --test baseline frozen_rollback -- --ignored --nocapture
```

识别脚本核对 T001 资源和候选运行时清单，用本机合成的同一份 WAV 交替测试两端。每个时长各重新创建三次模型进程，再复用最后一组十次。冷启动包含语音进程和模型加载，系统文件缓存未清空。输出每轮耗时、进度、文本、单进程峰值工作集和 10 秒样本的容差判定。候选预览由 ASR 进程完成分段和转写，`vadMs` 为空。加 `--separate` 可单独测先调用 VAD、再调用 ASR 的旧顺序。脚本未计入界面、宿主和云请求时间。

回退测试由旧版 Store 创建临时库，每次关闭旧连接后，测试宿主通过私有管道驱动候选包对应的冻结后端。仅提供模拟配置状态和清钥响应。核对单写入者、原音、单侧删除、撤权、清空、重新升级及未知表拒写。测试不启动桌面宿主，不安装或卸载软件。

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
