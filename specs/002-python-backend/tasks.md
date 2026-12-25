# 002 · Python 后端迁移更新计划

**第四阶段 · 开发任务 14 / 18 · T017 识别对照与 T018 临时库回退已完成，待实机验收**　[迁移规格](spec.md) · [技术方案与接口清单](plan.md) · [001 更新进度](../001-voice-chat/update-voice-preview.md) · [原版验收记录](../001-voice-chat/tasks.md#验收记录)

目标是让维护者能用 Python 直接修改全部后端业务。现有 Windows 客户端、聊天体验和数据格式保持兼容。发布时 Python 负责业务和本地推理，Tauri 只保留桌面和系统能力。用户不需要安装 Python。**0.2.0 候选包只含 Python 业务后端，14 个命令已接入。已完成源码级会话对照和解包后的原生窗口验证。测试使用临时 SQLite 和 WAV、本地语音模型、模拟云端响应。现有桌面程序继续使用旧后端，未打开实际聊天库或使用个人密钥。**

## 如何使用

1. 从 [T001](#第一阶段先证明迁移可行) 开始。先做隔离测试，在候选程序通过整体验证前，现有应用仍由原后端运行。不要将分步开发理解成向真实用户同时启用两套后端。
2. 每项任务的验收编号均对应 [002 规格](spec.md#需求与验收标准)，旧版编号另见[回归对应表](#回归对应表)。任务完成时记录可复现的命令、环境、输入、结果及证据。勾选表示该开发步骤完成，产品验收另看记录。
3. 依据 [项目约定](../../AGENTS.md)，每一步由未参与该步实现的子代理独立验证。非简单代码改动完成后另请独立审查者只读检查正确性、边界、回归与测试缺口，逐条列明文件位置、严重程度及失败场景。修复后复测，重大修复独立复审。主代理核对后仅在本文件记证据。
4. 按依赖推进。T002 与 T003 可并行。T004 完成后，存储、凭据和模型可分开开发。先把各模块接入同一套隔离测试，再构建单一后端的候选版本。未经验证的原生、云端或性能项目一律保留“未验证”。

## 第一阶段　先证明迁移可行

- [x] **T001 冻结旧版对照样本。** 记录实际基线提交、锁文件、模型散列、打包工具及系统条件。按 14 个命令保存参数、成功值、错误、通道事件和音频样本。生成隔离旧库，含两话题、单侧删除、旧语音、问候、部分评分和已撤销授权。跑原版基准并冻结比较条件。确认本次架构评估仍适用于实施时源码。（依赖无 · AC-001、AC-003、AC-014）
- [ ] **T002 验证 Python 离线打包。** 建立最小工程和可复现依赖清单。用相同的 Silero、Whisper 和 Kokoro 处理静音、10 秒英文和一句合成文本。将冻结产物复制到无开发环境的 Windows x64，断网验证 DLL、模型、语音数据及子进程回收。记录体积、启动和许可风险。（依赖 T001 · AC-002、AC-006、AC-009、AC-013）
- [x] **T003 验证全双工通信。** 用假后端和真实 Tauri 桥演示先出增量、再发句序号。扣住后文，确认首句音频可先返回。并发发起快照和取消，覆盖半帧、非法长度、超时、退出及版本不匹配。确认错误可恢复且无正式目录写入。（依赖 T001 · AC-001、AC-002、AC-009、AC-012）

**进入下一阶段的条件**　有可复用的原版样本、能独立启动的 Python 运行时、能在长请求中处理其他命令的管道。三者有一项不成立就先修正方案，保留原版运行路径。

## 第二阶段　建立可独立测试的后端

- [x] **T004 建立宿主和协议。** 按[进程与通信](plan.md#进程与通信)实现握手、单实例、双向请求、通道、二进制、取消、脱敏错误和进程树回收。提供隔离测试入口，启动时明确选择一个后端。所有 14 项命令都能路由到测试实现。验证失败握手、超时和过期事件。（依赖 T002、T003 · AC-001、AC-002、AC-012）
- [x] **T005 实现旧库兼容与只读预检。** 在隔离目录验证 SQLite、JSON、设置、消息、UUID、seq 和音频引用。新建空白库测试初值，未知格式禁止自动初始化。对比升级前后可读内容与文件清单。模拟写事务中断，在唯一写入者条件下由 SQLite 恢复并复检。区分缺音频、损坏记录和无历史的新安装。（依赖 T004 · AC-003、AC-015）
- [x] **T006 迁移持久化和清理。** 完成快照、文字保存、问候与回复事务、音频读写、删除与清空。测试文件占用、磁盘满、写临时文件后中止、改名后中止、提交后断开及重启清理。验证不同用户消息可含相同正文，结果未知时不会自动补发。（依赖 T005 · AC-003、AC-004、AC-007、AC-012）
- [x] **T007 接通系统凭据和网络适配。** 使用隔离账户验证原版与新后端双向读写、缺失、清除、不可用和替换失败。覆盖凭据请求与普通任务并发、HTTPS 限制、超时、敏感信息过滤和零自动重试。限定测试只使用虚拟凭据。（依赖 T004 · AC-005、AC-011、AC-012）
- [x] **T008 移植三个本地模型进程。** 对照旧版参数、音色、WAV 格式和累计转写。覆盖静音、空结果、英文字母或数字、停顿、多句、60 秒首中尾、损坏模型、卡死和重建。保留处理时间、采样率、时长和差异样本，区分浮点差异与内容退化。（依赖 T004 · AC-002、AC-006、AC-009、AC-014）

**进入业务集成的条件**　只读预检不会清理旧音频。故障注入后库、文件和任务状态能核对。测试凭据与模型子进程隔离，文字请求不会等待模型加载。

## 第三阶段　完整接管业务

- [x] **T009 迁移设置、授权和任务状态。** 接入所有 configure 操作、水平、原文开关、首次问候、换题、阶段资格、版本检查及取消。启用、关闭、换钥、清除要正确更新授权。用延迟写入验证设置和其他阶段互不覆盖。（依赖 T006、T007 · AC-004、AC-005、AC-011、AC-012）
- [x] **T010 迁移录音预览与确认。** 实现 begin、preview、discard、confirm，全程只在内存中处理未确认的草稿。覆盖连点、迟到转写、空转写重试、草稿作废、确认写失败、确认回包丢失及旧语音恢复。核对确认前后文件、历史和请求计数。（依赖 T008、T009 · AC-006、AC-007、AC-012）
- [x] **T011 迁移 DeepSeek 聊天与上下文。** 复用现有角色和预算。完成 SSE 解码、文本增量、分句、正常结束提交、断流与手动重试。比较 12 轮、长中文、换题、删问或删答的出站消息。首句出现时即可请求合成。（依赖 T009 · AC-005、AC-008、AC-009、AC-012）
- [x] **T012 迁移分句合成、回听与示范。** 按句序处理请求、合并 WAV、保存完整回复。覆盖音频格式不一致、第二句合成失败、重复序号、命令返回与回调交错。核对原有逐字符显示、暂停、录音打断和回听不受影响。（依赖 T008、T011 · AC-009、AC-010、AC-012）
- [x] **T013 迁移语言评分和按需翻译。** 对照原有报告解析、评分理由、引用、改写、部分结果保留和错误分类。测试超时、无效响应、有效零分、评分晚于下一条、翻译重试。验证评分不进入聊天上下文，重试不触发对话。（依赖 T009、T011 · AC-008、AC-010、AC-012）
- [x] **T014 迁移腾讯云 SOE。** 用固定时间和虚拟凭据验证原有服务请求兼容性。用模拟服务核对分片、状态及分项舍入。分别在排队、首片后和结果返回前撤权、删除或清空，断言无后续片与失效写入。历史录音不补传。（依赖 T009、T010 · AC-004、AC-010、AC-011、AC-012）

**进入整体验证的条件**　14 个命令及各阶段已有 Python 实现。对照样本可复跑。每条有效语音的对话、语言评分和获准的 SOE 各按预期启动一次。出现重复上传、隐私泄漏、历史丢失或进程僵死时停止切换。

## 第四阶段　验证、切换与回退

- [x] **T015 全链路集成与独立审查。** 以独立目录启动候选程序。对原版和候选版输入同一组样本，比较快照、错误、事件先后、网络计数和音频。执行下方已有的前端、Rust 和 Python 源码级检查。正式安装包与性能对照留到后续步骤。浏览器验证交互，真实 Tauri 通道验证二进制、并发与进程恢复。修复后复审复测。（依赖 T010、T012、T013、T014 · AC-001 至 AC-012）
- [ ] **T016 制作单后端候选安装包。** 从候选版运行路径去掉旧 Rust 业务和 Node 推理资源，保留可重建的旧版基线。同步构建、资源脚本、许可、基准工具和开发说明。在干净 Windows 11 验证离线安装、升级、修复、重装、中文用户名、无控制台和无残留进程。（依赖 T015 · AC-001、AC-002、AC-013）
- [ ] **T017 实机体验、性能与真实服务验收。** 实体麦克风和扬声器走查完整会话。先仅启用 DeepSeek，再在用户授权和知晓费用下独立验证 SOE。完成基线对照和退化归因。记录账号条件与服务类型，不记录密钥或可识别的个人录音。（依赖 T016 · AC-005 至 AC-011、AC-013、AC-014）
- [ ] **T018 回退演练与交付核查。** 用隔离数据执行原版→候选版→原版→候选版，核对新增、删除、清空、撤权、问候和音频。检查正式运行路径无第二写入者，核对独立复审结果、剩余问题、恢复入口、开发与构建说明。所有范围内验收通过才标记已验收。（依赖 T016、T017 · AC-001 至 AC-015）

回退演练可在 T016 后提前准备，最终交付需核对 T017 的实测证据。原版遗留的未验收事项保持原状态。详见[切换与回退](plan.md#切换与回退)。

## 回归对应表

每次测试使用当前 001 规格中的预期。早期“松键即发”“转写折叠”“英文逐词显示”的历史结果仅作背景。

| 新版验收 | 旧版必须复查的场景 | 参照 001 验收编号 |
| --- | --- | --- |
| AC-001、AC-002、AC-013 | 单窗、安装、离线能力、标题栏、真实云端 | AC-012、AC-014、AC-016、AC-024、AC-026 |
| AC-003、AC-004、AC-005、AC-015 | 话题、删除、上下文、重启、凭据与问候 | AC-008、AC-013、AC-015、AC-016、AC-017、AC-021、AC-022 |
| AC-006、AC-007 | 权限、停止、只读预览、气泡与确认 | AC-002、AC-003、AC-004、AC-018、AC-027 至 AC-030 |
| AC-008、AC-009、AC-012 | 连续对话、失败恢复、分句播放与逐字符显示 | AC-001、AC-005、AC-010、AC-011、AC-019、AC-020、AC-031、AC-032、AC-034、AC-035 |
| AC-010、AC-011 | 自动分析、授权及分项有效性 | AC-006 至 AC-011、AC-014、AC-023 |
| AC-014 | 绝对耗时和分句播放对照 | AC-025、AC-033 |

## 执行检查

Python 环境按 [开发说明](../../backend/README.md) 准备。当前冻结程序仅供隔离试验，正式安装包在 T016 制作。

| 范围 | 工作目录与命令 | 需要留存的证据 |
| --- | --- | --- |
| 前端 | 根目录依次运行 `npm ci`、`npm test`、`npm run lint`、`npm run build`、`npm run e2e -- --reporter=line` | build 包括 TypeScript 检查。记录模拟 IPC 覆盖及失败截图，不能代替原生联调。 |
| Rust 宿主 | `src-tauri/` 下执行 `cargo fmt -- --check`、`cargo test --locked`、`cargo clippy --locked --all-targets -- -D warnings`、`cargo build --release --locked` | 原版离线模型测试另跑 `cargo test --locked -- --ignored`，先核对测试清单与所需资源。迁移后由 Python 集成测试接替。 |
| Python 业务 | 在 `backend/` 的锁定环境中运行 `python -m pytest -q`、`python -m ruff check .`、`python -m mypy speaking_practice`、`python -m build --no-isolation` | 记录 Python 与绑定版本、跳过项、测试用例和类型检查结果。源码包构建与 Windows 冻结程序分开验证。 |
| 原生与打包 | 根目录先按候选构建说明准备 Python 发行目录和模型，再执行 `npm run tauri -- build --bundles msi`。用新 MSI 在隔离 Windows 环境操作应用。 | 记录散列、文件表、资源和许可证、系统依赖、真实进程树、安装和回退结果。 |
| 体验与性能 | 原版用 `node scripts/benchmark-reply.cjs` 跑已有样本。候选版使用 T016 适配后的同口径脚本，另在真实设备手动测量。 | 按[交付与性能对照](plan.md#交付与性能对照)记录分段时间、设备、模型、音频时长、网络和包体。 |

### 最低故障注入清单

| 制造条件 | 必查结果 |
| --- | --- |
| 断开命令管道、重复响应、写入后立即杀进程 | 界面解除等待，旧代请求不复活，重新读取快照，不自动重发。 |
| 存储目录只读、磁盘满、文件被占用、有 WAV 无数据库 | 原件不被误删，未提交预览仍可恢复或明确提示，清理状态可追踪。 |
| 预览 A 晚于 B、连续点击确认、首次配置并发 | 只保留 B，音频与文字匹配，确认一次，问候一次。 |
| 模型超时、流中断、第二句合成失败、下一条先完成评分 | 可重试对应阶段，已完成部分不被覆盖，后续消息能处理，旧音频不插播。 |
| SOE 首片后停用、替换密钥、删除消息、清空再重启 | 后续切片发送次数为零，已撤销授权不恢复，无迟到写入。 |

## 验收记录

本节为 002 唯一验收记录。文档核对与产品验收分开。开发时每项补充任务编号、执行人、命令或操作、环境、实际输入与输出、证据位置、结论和修复复测结果。结论使用“通过”“未通过”“未验证”。

| 任务或验收 | 现状及原因 | 结论 |
| --- | --- | --- |
| D01 · 整理旧更新书 | 独立验收者对照 001 任务和实测记录，保留 T026、T031 待实测状态。初查发现 README 简介被误替换，恢复后用 `git diff -- README.md` 复核，只有更新计划导航为新增内容。 | 通过 |
| D02 · 规格与技术方案 | 独立架构评估、兼容性核查及文档复测。对照基线 f0266f0 的 main.rs、commands.rs、store.rs、cloud、语音脚本及 session.ts，核对 14 个命令和 7 项需求。采纳长流并发、唯一写入者、提交后对账、离线打包试验。补明同一请求的帧顺序、SQLite 自行恢复和复检，独立复核通过。 | 通过 |
| D03 · 执行计划 | 初审发现 T015 将安装包检查提前，已将源码集成、打包、性能分到 T015–T017。独立验收者复测。按任务编号检查 18 项依赖无环，逐项比对 15 条新版验收和 35 条旧版回归映射。检查本地链接、标题锚点、表格与空白，运行 `git diff --check -- README.md specs`，无格式错误。 | 通过 |
| T001 · 对照样本 | 独立架构评估确认沿用 f0266f0。复核 [环境清单](baseline/environment.json) 的 57 项大小和 SHA-256，包括锁文件、基准脚本、character-reveal 程序、WebView2 和 52 个语音资源。已有 MSI 较旧，未混入基线。 | 通过 |
| T001 · 命令与旧库 | 独立运行 `cargo test --locked --offline --test baseline` 10/10。补齐授权与草稿前置动作后复核 [27 条样例](baseline/commands.json)，覆盖 14 个命令、5 个错误、两类通道事件及 16/24 kHz 方波。旧版命令直接调用，模型、服务及凭据使用模拟实现。临时旧库重启后两话题 5 条消息、3 个 WAV，含问候、孤立回复、缺转写语音、中文长文、零分与部分评分，当前授权为空。 | 通过 |
| T001 · 基准 | 根目录运行 `node scripts/benchmark-reply.cjs specs/002-python-backend/baseline/reply.json`，独立核对 [24 轮原始数据](baseline/reply.json)。Edge 静音 playing 事件计时，每组 1 冷 3 热。A、B、C 整段预热首声中位数分别 5398、4240、1599 毫秒，分句分别 1557、1202、1520 毫秒。T017 仍须同机每版 3 冷 10 热交替测量，允许增加量取旧中位数的 10% 与 100 毫秒中较大者。 | 通过 |
| T002 · 开发机 | Windows 11 x64、CPython 3.12.16、sherpa-onnx 1.12.36、PyInstaller 6.22.3。运行 `python freeze_speech.py`，独立模型进程切换资源目录修复中文绝对路径问题。中文目录限制 PATH，最终包 387265340 字节，运行时自检 754 毫秒，含三模型自检 5238 毫秒。静音 0 段，24 kHz 合成后转 16 kHz 补静音至 10 秒，检测 1 段，转写 Yesterday I go shopping.。独立运行 `powershell.exe -NoProfile -File .\dist\speech-probe\verify-offline.ps1`，121 项散列、内存 SQLite JSON、系统证书与进程退出通过，缺少 Silero 文件的临时副本返回 1。 | 通过 |
| T002 · 干净机 | 此机为有开发环境的 Windows 11 家庭版，未找到可用沙箱或干净虚拟机。无开发工具的 Windows x64 断网复测、再分发条款和对应源码义务仍待核实。 | 未验证 |
| T003 · 通信试验 | 独立执行 `cargo test --locked --offline --test duplex -- --ignored` 3/3。Tauri 测试运行时以实际命令处理器、Channel 及二进制 Response 连接 Python 模拟服务。两个流挂起时可读快照、取消其中一个，收到 4844 字节首句 WAV 后才放行第二句。半帧、超长帧、版本不符、退出和超时使旧连接失效，新进程可恢复，临时目录无写入。 | 通过 |
| T003 · 修复与复测 | 独立审查发现嵌套数字溢出和同步写入阻塞。正负 1e400 用例先复现再通过。使用容量 8 的队列和独立写线程，停读时并发 4 个约 64 KB 请求，200 毫秒超时后其他请求均解除等待，3 秒内回收。独立复测 Python 18/18、Ruff、mypy、源码包及 wheel 构建、pip check、`cargo fmt -- --check`、两个集成测试目标的 Clippy 均通过。Rust 使用 rsproxy 离线缓存，MinGW 仍提示多个非默认清单。 | 通过 |
| T004 · AC-001、002、012 隔离宿主 | 实现前独立评估确认 T001、T003 与 T002 的开发机独立运行结果支持隔离开发。沿用默认后端，编译时单选 `python-sandbox`。在 `src-tauri` 执行 `cargo test --locked --offline --features python-sandbox --bin speaking-practice`，12/12 通过。实际 Tauri 处理器经 Python 子进程重放全部 27 条旧版样例，另测大于 256 KiB 的快照和 PCM、缺参数拒绝清空、流中删除、错误握手、超时、旧代号、重复终态、Windows Job 回收两级子进程及仅恢复一次。 | 通过 |
| T004 · 代码复核 | 按 [开发说明](../../backend/README.md) 独立执行 Python 测试 22/22、Ruff、mypy、源码包与 wheel 构建，Rust 格式与隔离 Clippy 通过。默认 `cargo test --locked --offline` 通过 35 项，按默认规则跳过 1 项模型及 3 项 T003 试验。隔离构建提示 6 项旧后端依赖未用，MinGW 仍提示多个非默认清单。 | 通过 |
| T004 · WebView2 | `npm run build` 后用 `cargo build --locked --offline --features python-sandbox,tauri/custom-protocol` 构建并执行 `node scripts/check-python-host.cjs`。第二次启动退出且原 Python 进程唯一。窗口发送 Hello, test! 后得到 Pretty good! 和 4844 字节测试 WAV。终止后台，下一次提交保留草稿，恢复后空快照无自动补发。手动回车后仅一问一答，关窗退出码 0，无残留 Python 子进程。使用静音和模拟内容，未单独测系统前台焦点。 | 通过 |
| T004 · 断线与回归 | 独立审查发现空闲断线后没有触发快照、旧预览无法恢复、单个进度通道失效导致整代断开。修复后独立复审，补测失败通道与并发终态、文字及语音草稿恢复。运行 `npm test` 22/22、`npm run lint`、`npm run build` 通过。Edge 首轮有页面加载超时和重试按钮定位冲突，改用按钮角色后 `npm run e2e -- --reporter=line` 全套复测通过。原生脚本独立复测通过。 | 通过 |
| T005 · AC-003、015 旧库预检 | 独立架构评估后分模块实现。Windows 11 x64、CPython 3.12，按[开发说明](../../backend/README.md)在 backend 运行 `python -m pytest tests/test_preflight.py -q`，20/20。未知表结构、损坏字段、无库有音频和已有空库均停止写入。热回滚日志和 WAL 的隔离预演前后原件字节不变，SQLite 独占恢复后保留已提交内容。独立审查发现合并 SQL 词界会误认唯一约束、已关闭 WAL 会新建配套文件、首次建库失败会遗留空库，均先复现再修复，复测通过。 | 通过 |
| T005、T006 · 旧版往返 | 在 src-tauri 运行 `cargo test --locked --offline --features python-sandbox --test baseline old_commands_and_upgrade_fixture`。Rust 创建两话题、5 条消息、3 个 WAV。Python 只读核对文件并打开库，旧版读回快照一致。Python 单删旧语音、改为 C1、添加语音，Rust 校验并追加文字，Python 重开共 6 条、3 个 WAV，删除项未复活，授权仍为空。正式有日志的目录恢复和安装切换另验。 | 通过 |
| T006 · AC-003、004、007、012 事务和清理 | 独立执行 `python -m pytest tests/test_storage.py tests/test_server.py -q`，20/20。验证问候和回复回滚、阶段合并、缺音频提示、Windows 占用后重试、磁盘满注入及预览恢复。在写临时文件、改名、提交后分别中止子进程，重开仅保留已提交的 WAV。另在确认回包前断开，重启仅一条且旧草稿失效。独立补测同一预览并发 8 次只成功 1 次、合成写入时删除和清空。 | 通过 |
| T006 · 隔离窗口 | `cargo test --locked --offline --features python-sandbox --bin speaking-practice` 16/16，含 27 条命令样例。按开发说明构建后执行 `node scripts/check-python-host.cjs`。单实例窗口收到 2 条消息和 4844 字节音频，终止 Python 后历史逐字段一致，手动再发才增加到 4 条。关窗退出码 0，无残留子进程。该结果取代 T004 的空快照行为。 | 通过 |
| T006 · 断线后暂停提交 | 独立复核发现核对快照期间仍可回车再发。Edge 用例修复前复现，修复后等待期间保留草稿并禁止提交，读取失败可手动再核对。执行 `npm run e2e -- --reporter=line -g '断线'`，首次模拟麦克风等待授权超时，重跑 2/2 通过。修复重新核对后仍残留读取失败提示，单独复测 `-g '断线期间'` 1/1，只有一次提交和两次快照读取。独立执行 `npm test` 22/22、`npm run lint`、`npm run build` 及重新构建隔离 WebView2 实测通过。 | 通过 |
| T007 · AC-005、011、012 凭据和网络 | 独立执行同一 Rust 测试目标加 `vault` 过滤，5/5。随机 Windows 服务域用虚拟值对照旧 keyring 格式双向读写、清除，窗口使用内存槽位。运行 `python -m pytest tests/test_http.py tests/test_vault.py tests/test_server.py -q`，36/36。模拟帧与内存 HTTPS 连接验证并发、固定目标、证书检查、连接及整体时限、禁止跳转和重试、错误脱敏。修复异常数字、重复字段及孤立代理字符通过验证的问题，复测旧值保留。未用个人凭据或调用实际服务。 | 通过 |
| T008 · AC-002、006、009、014 进程 | 独立执行 `python -m pytest tests/test_speech.py tests/test_speech_probe.py -q`，22/22。复核 52 项语音资源，基础解释器运行时父进程没有加载 NumPy 和 Sherpa。验证格式、空结果、英文数字判定、卡死、损坏资源、取消、过期帧、回收。修复空闲退出后首个请求失败，真实 VAD 再次调用直接重建且请求号只增 1。 | 通过 |
| T008 · 开发机单次对照 | 独立运行 `python -u tests/compare_speech.py`。16 kHz 下 Node/Python 10 秒静音检测 146/408 ms，10 秒英文、停顿两句、60 秒首中尾检测加转写分别 871/1147、287/290、702/789 ms，累计和终值一致。Kokoro af_heart 24 kHz 的 Yesterday I go shopping. 为 37604/37604 帧（约 1.57 秒），Pretty good! 为 20172/20246 帧（约 0.84 秒）。逐样本平均绝对差分别为 156.665、599.984，原版重复也有波动，回转文字一致。未做听感和整机性能判定。 | 通过 |
| T005 至 T008 · 集中检查 | 主代理执行 `python -m pytest -q` 110/110，`python -m ruff check .`、`python -m mypy speaking_practice`（19 个模块）、`python -m build --no-isolation`、`python -m pip check` 通过。独立复核 Rust 格式、隔离 Clippy 和构建，仍有 MinGW 多清单及隔离构建未用依赖提示。 | 通过 |
| T009 · AC-004、005、011、012 设置与阶段 | 实施前独立评估了锁范围、宿主隔离、任务取消和草稿过期。Windows 11 x64、CPython 3.12，按[开发说明](../../backend/README.md)在 backend 执行 `python -m pytest tests/test_settings.py tests/test_jobs.py -q`，12 项设置及 5 项阶段测试通过。验证全部 configure 操作、慢验证与设置并行、一次问候、消息阶段资格及版本、有效零分、删除和撤权。复现迟到任务吞掉取消后写回、旧凭据状态与新问候或授权混合，修复后独立复测通过。另测 12 次并发换题到话题 13，停用、换钥、清除均阻止迟到 SOE 结果。 | 通过 |
| T009、T010 · 宿主与窗口 | `cargo test --locked --offline --features python-sandbox --bin speaking-practice` 20/20，含 27 条旧命令样例。独立执行 `cargo fmt -- --check`、隔离 Clippy、`npm run build`、隔离 custom-protocol 构建及 `node scripts/check-python-host.cjs`。WebView2 单实例，真实 VAD 对全零样本返回静音，无新增消息。C1、开启、换钥撤权、清除后终止 Python，子进程回收，跨代保留两条历史、C1 和已清除状态，手动重发才变四条。关窗退出码 0。仍有 MinGW 多清单和隔离构建未使用依赖提示。 | 通过 |
| T010 · AC-006、007、012 录音 | 独立运行 `python -m pytest tests/test_preview.py tests/test_server.py tests/test_jobs.py tests/test_speech.py -q` 47/47。包含 8 路确认、空结果和失败重试、确认回包丢失、旧录音手动恢复、清空换题、迟到进度及模型中断。修复队列等待未计入超时的问题，3 路卡死、单次时限 0.5 秒的故障注入从依次约 0.5、1、1.5 秒改为均约 0.5 秒，排队超时不终止另一录音。 | 通过 |
| T010 · 本机模型与保存 | 独立执行 `python -u tests/compare_speech.py`，60 秒 16 kHz 的首中尾三句返回两次累计转写，终值与旧版一致。单次 Node/Python 检测加识别 729/819 ms。复用同一输入走命令层，预览前后临时目录为空，确认后只有一条，原始 WAV 逐字节一致，VAD、ASR 请求计数未增加。未使用真实麦克风或云服务。 | 通过 |
| T010 · 浏览器录音流程 | Edge 假设备首次长按超时。计时发现麦克风请求 640 ms，开发服务器下首次加载录音工作线程约 28.2 秒。Playwright 改用构建产物和 Vite preview，冷启动单次测得 5.4 ms。保留原 5 秒断言，独立执行 `npm run e2e -- --reporter=line -g '长按松开'` 1/1，随后 `npm run e2e -- --reporter=line` 18/18，40.6 秒、未重试。覆盖按键、停止、录满、迟到转写、静音、丢弃、保存失败、断线、重试和播放。仅为测试环境定位数据，未测真实设备延迟。 | 通过 |
| T009、T010 · 集中检查 | 主代理执行 `python -m pytest -q` 143/143、Ruff、mypy 22 个模块、sdist 和 wheel 构建、`pip check`、`npm test` 22/22、`npm run lint` 通过。独立复核的范围和命令见上。 | 通过 |
| T011 · AC-005、008、009、012 | 独立核对三档水平各 12 轮文字和语音、13,998 字节中文。命令层删问、删答、换题后检查出站 JSON，仅含预算内最近十轮完整问答和当前输入。拆分 UTF-8、缩写、小数和断流后手动重试通过。独立运行 `python -m pytest -q tests/test_deepseek.py tests/test_stream.py tests/test_server.py tests/test_jobs.py tests/test_storage.py tests/test_pipeline.py` 共 76/76。 | 通过 |
| T012 · AC-009、010、012 | 在内存管道扣住后文，首句已返回 4,844 字节，快照仍只有问题，放行后双句合并为 9,644 字节。覆盖重复序号、错采样率、缺片、第二句失败、超限、重启回听和改写示范。独立审查复现回复提交后取消回包导致重试合成失败。修复后在首块应答及终态后分别取消，重试成功，迟到分句不能覆盖结果。 | 通过 |
| T013 · AC-008、010、012 | 独立核对旧版提示词、引文、部分结果、有效零分和异常分类。临时库两条语音交错执行，首条评分晚到，评分和翻译各失败一次后手动重试，共 3 次评分、2 次聊天、2 次翻译。核对结果归属和出站正文，重试未触发聊天。 | 通过 |
| T014 · AC-004、010、011、012 | 独立核对固定时间及虚拟凭据的旧版请求、四片上传、状态和舍入。排队、首片后、末片返回前分别关闭、换钥、清钥、删除或清空，15 组分别停在 0、1、2 片，重新授权不补发。审查发现存储已提交但宿主取消等待时排队录音仍可发出。改为先取消再写库。单线程网络池和内存套接字复测 10 组均发出 0 字节，无迟到写回。独立运行 `python -m pytest -q tests/test_scoring.py tests/test_tencent.py tests/test_http.py tests/test_deepseek.py tests/test_jobs.py tests/test_server.py tests/test_settings.py tests/test_storage.py tests/test_pipeline.py` 共 163/163。 | 通过 |
| T011–T014 · 宿主与窗口 | 独立执行 `cargo test --locked --offline --features python-sandbox --bin speaking-practice` 20/20，含 27 条旧命令样例。Rust 格式、隔离 Clippy、`npm run build`、隔离 custom-protocol 构建通过。修复后再跑 `node scripts/check-python-host.cjs`，WebView2 读回 Kokoro 合成的 40,524 字节 24 kHz WAV，静音检测、撤权、进程重建、手动重发和退出回收通过。保留 MinGW 多清单及旧依赖未用警告。 | 通过 |
| T011–T014 · 前端与集中检查 | 独立执行 `npm test` 22/22、`npm run lint`、`npm run e2e -- --reporter=line` Edge 18/18，42 秒无重试，覆盖逐字符、打断、暂停、慢放、回听及评分晚到。另用 Playwright 模拟翻译超时，取消不发请求，确认后仅重试翻译。主代理执行 `python -m pytest -q --tb=short` 266/266、Ruff 检查及格式、mypy 36 个源码及测试文件、`python -m pip check`、`python -m build --no-isolation` 通过，复核 wheel 含错误表和新模块。 | 通过 |
| T015 · AC-001 至 012 源码对照 | 独立评估后保留 T001 固定契约，并增加[旧版操作记录](../../src-tauri/tests/baseline/session.rs)与[Python 会话重放](../../backend/tests/compare_session.py)。独立执行 `cargo test --locked --offline --features python-sandbox --test baseline -- --nocapture` 11/11。两个临时库的 33 步、7 个 UUID、快照、错误、事件、固定 WAV 一致。逐步核对共 6 次模拟调用，语言评分、SOE、首次对话、翻译各一次，下一条对话中断和手动重试各一次。重复确认、文字评分、单独重试合成、撤权后的 SOE 和重启均无额外请求。复审发现仅按返回值类型识别音频会误收同形 JSON，改按命令强制校验二进制和样本名。复测原音、分句和示范接口，分别传同形 JSON 或错误 WAV，6 项反例全部拒绝。 | 通过 |
| T015 · 前端 | 独立使用 Node 24.15.0、npm 11.12.1 执行 `npm ci`、`npm test` 22/22、`npm run lint`、`npm run build` 及 `npm run e2e -- --reporter=line` Edge 18/18，无重试。另用 Playwright 模拟首次拒绝后打字、重新授权、假麦克风停止、音轨释放和丢弃，输入草稿恢复，未提交或评分。浏览器使用模拟 IPC。 | 通过 |
| T015 · Rust | 采用本机 rsproxy 离线缓存。独立执行 `cargo fmt -- --check`、`cargo test --locked --offline` 默认 35/35。核对清单后 `cargo test --locked --offline -- --ignored` 另过原版模型 1 项和双工 3 项。隔离版 `cargo test --locked --offline --features python-sandbox --bin speaking-practice` 20/20，含 27 条旧命令样例。`cargo clippy --locked --offline --all-targets -- -D warnings` 及增加 `--features python-sandbox` 的隔离检查均通过。默认 `cargo build --release --locked --offline --target-dir target/t015-release` 使用独立目录，未覆盖原版程序。仍有 MinGW 多清单及隔离构建 5 个旧依赖未用提示。 | 通过 |
| T015 · Python 与本地模型 | CPython 3.12.16、sherpa-onnx 1.12.36。独立执行 `python -m pytest -q` 266/266、`ruff check .`、`ruff format --check .`、`mypy speaking_practice tests/compare_session.py`、`pip check`、`python -m build --no-isolation` 通过。另跑 `python -u tests/compare_speech.py`，静音、10 秒、停顿、60 秒和回读合成样本的检测、累计进度与终值一致。两条合成均 24 kHz，旧版与 Python 帧数分别 37,604/37,604、20,241/20,247，波形有差异。单次 10 秒检测加转写 834/1,127 ms，60 秒 788/824 ms，性能结论留待 T017。 | 通过 |
| T015 · 原生通道与恢复 | 独立构建 `cargo build --locked --offline --features python-sandbox,tauri/custom-protocol`，根目录执行 `node scripts/check-python-host.cjs`。真实 WebView2 将隔离回复转为 10 秒样本，预览一次累计转写，两次确认仅一次成功。并发聊天、两项评分、分句和后续翻译均成功。换钥撤权、清钥后终止 Python，恢复四条消息，320,044 字节原音与 40,276 字节回复逐字节一致，手动再发才增至六条。关闭退出码 0，无遗留进程。审查后补充重复和越界帧检查，另用内存注入 4 组乱序与 12 组非法帧，复测通过。未使用个人记录、实体麦克风或真实云服务。 | 通过 |
| T016 · 候选入口 | 架构独立评估后沿用宿主、协议、凭据槽和单实例管理。独立运行 `cargo test --locked --offline --features python-candidate --bin speaking-practice` 21/21，源码隔离版 20/20，候选版格式与全目标 Clippy 通过。仍有 MinGW 多清单及 5 个旧依赖未用提示。Python `python -m pytest -q` 279/279，`ruff check .`、`ruff format --check .`、`mypy speaking_practice freeze_backend.py freeze_speech.py frozen.py verify_candidate.py`、`pip check`、`python -m build --no-isolation` 通过。 | 开发机通过 |
| T016 · 路径与数据保护 | 首次隔离握手因 Windows 扩展盘符前缀误判，改为核对同一目录。独立在中文含空格、百分号和井号的临时路径复测。正式存储策略在提交后强制结束进程，原先会因失效回滚日志拒绝重开。修复后独立运行 `pytest -q tests/test_preflight.py tests/test_candidate.py tests/test_storage.py` 48/48。另用冻结程序 `--serve`、临时空库和仅答未配置的模拟凭据管道执行快照、写入、正常退出、重开写入、强制结束、再次重开，三次快照依次 0、1、2 条，日志 0 字节。未知版本配三种日志时数据库、日志与孤立音频不变。超过系统普通路径上限的 283 字符样本停止打开，未改写数据。正式热日志与 WAL 恢复仍待验证。 | 限定范围通过 |
| T016 · 构建与解包 | Windows 11 x64、CPython 3.12.16、sherpa-onnx 1.12.36、PyInstaller 6.22.3，使用本机 Rust 离线缓存。关闭占用构建目录的窗口后执行 `pwsh -NoProfile -File scripts/build-candidate.ps1`。本次 `SpeakingPractice_0.2.0_x64_zh-CN.msi` 为 248,587,682 字节，SHA-256 `993a01c887bb737ecba965386541a88edffbb02465a15b0cd76b89ccf83cd40d`。WiX 解包核对 127 个文件，含冻结清单内 124 个文件、清单、WebView2 加载器和仅修改 MSI 标记的宿主。独立重算全部散列。无旧 Node 运行时或业务脚本。 | 开发机通过 |
| T016 · 安装包内的原生窗口 | 独立在 `backend/` 运行 `python verify_candidate.py --window`。临时中文目录、应用 PATH 仅 System32。第二次启动退出 0，24 kHz 回复、10 秒预览、双确认只成功一次、并发对话与两项评分、翻译、撤权通过。后台进程 28364 被终止后恢复为 4356，320,044 字节原音和 40,286 字节回复一致，仅手动重发后增加消息，关闭退出 0，未发现遗留进程。另用临时副本验证三种错误握手被拒、损坏 VAD 失败隔离。首次超时遗留的 WebView2 测试缓存 `SP-T004-TVpqaD` 清理被自动审批拒绝，后续脚本等待子进程退出后再清理。 | 开发机通过 |
| T016 · 工具与基准 | 两个 CJS 脚本通过 `node --check`、Prettier 与 9 组错误输入检查。按[候选安装包说明](../../backend/README.md#t016-候选安装包)分别用 Node 24.15.0 和冻结 Python 跑 `--smoke`，各完成一轮分句静音播放。仅核对基准工具，未判定性能。 | 开发机通过 |
| T016 · 离线核对脚本 | 独立用 WiX 在临时中文目录重建 MSI 文件树，按[干净机离线走查](../../backend/README.md#干净机离线走查)的命令运行 `verify-candidate-files.ps1`。修复目录末尾有反斜杠时首字符丢失的误报。Windows PowerShell 5.1 复测两种路径均通过，127 个文件共 410,209,670 字节。篡改清单一个字节、额外增加文件均被拒绝。正常检查前后内容与时间戳未变。 | 解包副本通过 |
| T016 · 离线安装和许可 | 未获得无开发环境的干净 Windows 11 x64 测试机，未验证断网安装、升级、修复、重装、中文用户名和无控制台。模型、CPython、NumPy、PyInstaller 许可已随包，eSpeak NG 对应源码义务及 OpenSSL、libffi、Windows 运行库等分发条件待核实。 | 未验证 |
| T017 · 首次预览耗时 | [原候选实测](performance/recognition-t016.json)显示 10 秒样本冷启动中位数为旧版 1,089 ms、候选 1,593 ms，高于 1,197.9 ms 上限。独立评估后移除预览时重复启动的 VAD 进程，直接复用 ASR 里的 Silero 分段，静音跳过 Whisper。旧语音按需检测和转写仍分开。 | 已修复 |
| T017 · 冻结语音进程对照 | 按[识别对照说明](../../backend/README.md#t017-识别对照与-t018-回退演练)运行 `python -u tests/benchmark_recognition.py ../specs/002-python-backend/performance/recognition-t017.json`。每种长度同机交替、每版冷启 3 次再复用 10 次，两端每轮共用同一 WAV，文本和累计进度一致。[本轮原始记录](performance/recognition-t017.json)中 10 秒样本冷启动中位数旧版 936 ms、候选 920 ms，最慢 940、1,087 ms。复用中位数 171.5、150.5 ms。两组中位数分别满足 1,036 和 271.5 ms 上限。60 秒样本冷启动中位数 1,422、1,304 ms，复用 699.5、551 ms。两轮合成波形散列不同，按各轮内对照判断。峰值工作集按单个进程记录。 | 模型层通过 |
| T017 · 代码与窗口 | `python -m pytest -q` 286/286、`ruff check .`、`ruff format --check .`、`mypy speaking_practice tests/benchmark_recognition.py tests/frozen_rollback.py tests/upgrade.py` 通过。`cargo test --locked --offline --features python-candidate --bin speaking-practice` 21/21。重新执行 `pwsh -NoProfile -File scripts/build-candidate.ps1`，本轮 0.2.0 覆盖上次同名本地产物，127 个文件共计 MSI 248,653,218 字节，SHA-256 `65982a0ba16437e91ce421aba4d6d2c026c740a06954e202da1b0fb8fd00298a`。MinGW 多清单警告仍在。 | 开发机通过 |
| T017 · 解包窗口复测 | 首次出现窗口意外关闭，原因未定位。独立执行 `node --check scripts/check-python-host.cjs`、Prettier 和两次 `python verify_candidate.py --window` 通过。单实例、静音和有声预览复用两个工作进程、重复确认只成功一次、并发模拟评分、翻译、撤权、后端重建及手动重发通过。两次原音均为 320,044 字节，回复分别为 40,526 和 40,400 字节，重启前后回读一致。两次退出码 0，未发现残留。 | 复测通过，保留偶发关闭风险 |
| T018 · 冻结后端回退 | 在 `src-tauri/` 执行 `cargo test --locked --offline --features python-candidate --test baseline frozen_rollback -- --ignored --nocapture`，upgrade、clear、incompatible 三阶段通过。旧版 Store 与清单匹配的冻结后端依次打开同一中文临时库。核对新增、单侧删除、原音、部分评分、问候、水平、清空与撤权，清除模拟 SOE 后 DeepSeek 配置仍在。第二写入者被拒，遇到未知表时读取和写入均拒绝，库和音频逐字节不变。 | 数据层通过 |
| T017、T018 · 独立复核 | 两份报告的 52 组对照重算一致。候选 MSI 及 125 个后端文件散列一致。独立执行候选版 `cargo test --locked --offline --features python-candidate --test baseline` 常规基线 11/11，另跑上面的回退测试 1/1，格式与 Clippy 通过。复核单独清除 SOE 后仍保留 DeepSeek，临时目录已回收。 | 通过 |
| AC-001 至 AC-015 · 产品验收 | 干净机安装升级、实体设备、真实服务、整机性能和安装级回退尚未验证。 | 未验证 |

## 接续工作

T002 与 T016 待在无开发环境的 Windows 11 x64 上分别断网复测冻结探针和[候选安装包](../../backend/README.md#干净机离线走查)，核对许可与升级后的文件。切换前单独验证热日志与 WAL 的无副本恢复。T017 继续核对窗口稳定性、应用启动、首字首声、句间停顿、全进程峰值、实体设备与经授权的真实服务。T018 用隔离数据执行安装级回退演练。不要在正式聊天目录试跑候选程序。
