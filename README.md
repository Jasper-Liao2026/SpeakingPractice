# SpeakingPractice · 口语练习

面向 Windows 11 x64 的英语练习桌面应用。与 Mia 在同一聊天框交替使用中英文文字和英语录音，回听回复、查看翻译和逐条口语反馈。当前为本地测试版，真实云端联调进度见[开发任务与验收记录](specs/001-voice-chat/tasks.md)。[需求规格](specs/001-voice-chat/spec.md) · [技术方案](specs/001-voice-chat/plan.md)

## 安装与练习

运行构建得到的 `SpeakingPractice_0.1.0_x64_zh-CN.msi`。安装包内含语音模型和运行库，系统需有 WebView2。首次进入「练习设置」选择水平并验证个人 DeepSeek API Key。对话、语言评分和按需翻译会将必要文字发给 DeepSeek，可能分别计费。

点击麦克风开始录音，再次点击停止后可试听、发送或丢弃。在聊天区长按空格并松开发送，满 60 秒转入试听。腾讯云 SOE 默认关闭，单独开启后才上传后续发出的有效录音，费用由个人云账号承担。右键可删除单条消息，在设置中可以清空本机记录和分别清除服务凭据。

## 从源码运行

开发机需安装 Node.js 24、Windows x64 Rust 工具链及匹配的 C++ 编译环境、WebView2 和 PowerShell 7。在仓库根目录依次执行以下命令。首次准备模型需要网络，脚本按 SHA-256 校验并放入 `src-tauri/speech/`，第三方许可与来源位于其中的 `licenses/`。

```powershell
npm ci
pwsh -File scripts/prepare-speech.ps1
npm run tauri -- dev
```

运行 `npm run tauri -- build --bundles msi` 生成安装包，输出目录为 `src-tauri/target/release/bundle/msi/`。本机聊天数据库和音频位于 `%LOCALAPPDATA%\com.jasperliao.speakingpractice`，密钥由 Windows 凭据管理器保存。

## 参与需求讨论

先聊一次具体的练习经历。谁在什么场景下想练习？哪里最容易卡住？练完后，怎样判断这次练习有帮助？

确定要推进的目标后，在 `specs/` 下新建 `NNN-<功能短名>/`，按需复制下列模板，替换尖括号中的提示并删除无关段落。编号从下一个可用序号开始。

| 文件 | 何时使用 | 主要内容 |
| --- | --- | --- |
| [spec.md](specs/_templates/spec.md) | 开始整理功能需求时 | 场景、范围、可观察的行为和验收标准 |
| [plan.md](specs/_templates/plan.md) | 有技术取舍或多个模块协作时 | 方案、影响范围和验证方法 |
| [tasks.md](specs/_templates/tasks.md) | 需要分步开发或跨会话接续时 | 任务依赖、完成情况和验收证据 |

小功能可以只用一份规格。完整协作流程见 [AGENTS.md](AGENTS.md)。
