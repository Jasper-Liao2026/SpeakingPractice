# SpeakingPractice · 口语练习

面向 Windows 11 x64 的英语练习桌面应用。与 Mia 在同一聊天框交替使用中英文文字和英语录音，回听回复、查看翻译和逐条口语反馈。当前为本地测试版，真实云端联调进度见[开发任务与验收记录](specs/001-voice-chat/tasks.md)。[需求规格](specs/001-voice-chat/spec.md) · [技术方案](specs/001-voice-chat/plan.md)

[001 · 语音练习更新进度](specs/001-voice-chat/update-voice-preview.md) · [002 · Python 后端迁移（隔离验证中）](specs/002-python-backend/tasks.md) · [Python 开发与自检](backend/README.md)

## 安装与练习

运行构建得到的 `SpeakingPractice_0.1.0_x64_zh-CN.msi`。安装包内含语音模型和运行库，系统需有 WebView2。首次进入「练习设置」选择水平并验证个人 DeepSeek API Key。对话、语言评分和按需翻译会将必要文字发给 DeepSeek，可能分别计费。

点击麦克风开始录音，再次点击停止。也可在聊天区长按空格，松开后预览。录满 60 秒会自动停止。原输入框会随本机识别进度显示只读英文，可试听、重录或丢弃。静音时请重录，识别失败可用原音重试。确认前草稿只存在本机内存，退出会清除。点一次「确认发送」后，自己的语音气泡直接显示播放按钮和英文全文，输入框恢复先前的文字草稿。Mia 的英文默认隐藏。打开「始终显示 Mia 的英文原文」后，新回复首字符到达就显示，之后约每 50 毫秒显示一个字符，逗号和句末稍作停顿，暂停或慢放语音时文字继续。点「查看全文」可以立即读到这条回复已收到的内容，后文会自动补上。

Mia 回复时会逐句播放，听第一句时就可以开始准备后文。完整回复保存在同一个气泡，可回听或慢放。开始录音会打断当前回复。若回复中断，可在原消息上重试对话，可能再次计费。若只有合成失败，可直接用已有英文重试本地合成。

腾讯云 SOE 默认关闭，单独开启后才上传后续发出的有效录音，费用由个人云账号承担。右键可删除单条消息，在设置中可以清空本机记录和分别清除服务凭据。

## 从源码运行

开发机需安装 Node.js 24、Windows x64 Rust 工具链及匹配的 C++ 编译环境、WebView2 和 PowerShell 7。在仓库根目录依次执行以下命令。首次准备模型需要网络，脚本按 SHA-256 校验并放入 `src-tauri/speech/`，第三方许可与来源位于其中的 `licenses/`。

```powershell
npm ci
pwsh -File scripts/prepare-speech.ps1
npm run tauri -- dev
```

运行 `npm run tauri -- build --bundles msi` 生成安装包，输出目录为 `src-tauri/target/release/bundle/msi/`。本机聊天数据库和音频位于 `%LOCALAPPDATA%\com.jasperliao.speakingpractice`，密钥由 Windows 凭据管理器保存。

## 参与需求讨论

了解后续产品方向，可以先看[未来路线图 · 从口语陪练到个性化教学 Agent](ROADMAP.md)。

先聊一次具体的练习经历。谁在什么场景下想练习？哪里最容易卡住？练完后，怎样判断这次练习有帮助？

确定要推进的目标后，在 `specs/` 下新建 `NNN-<功能短名>/`，按需复制下列模板，替换尖括号中的提示并删除无关段落。编号从下一个可用序号开始。

| 文件 | 何时使用 | 主要内容 |
| --- | --- | --- |
| [spec.md](specs/_templates/spec.md) | 开始整理功能需求时 | 场景、范围、可观察的行为和验收标准 |
| [plan.md](specs/_templates/plan.md) | 有技术取舍或多个模块协作时 | 方案、影响范围和验证方法 |
| [tasks.md](specs/_templates/tasks.md) | 需要分步开发或跨会话接续时 | 任务依赖、完成情况和验收证据 |

小功能可以只用一份规格。完整协作流程见 [AGENTS.md](AGENTS.md)。
