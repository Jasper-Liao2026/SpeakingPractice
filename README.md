# SpeakingPractice · 口语练习

首版面向 Windows 11。只需配置 DeepSeek 即可在同一聊天框收发文字和英语语音，AI 自动播放英语回复并逐条分析用户语音。腾讯云 SOE 可选。当前已整理[需求规格](specs/001-voice-chat/spec.md)和[开发任务与验收记录](specs/001-voice-chat/tasks.md)，功能待实现。

## 如何开始

先聊一次具体的练习经历。谁在什么场景下想练习？哪里最容易卡住？练完后，怎样判断这次练习有帮助？

确定要推进的目标后，在 `specs/` 下新建 `NNN-<功能短名>/`，按需复制下列模板，替换尖括号中的提示并删除无关段落。编号从下一个可用序号开始。

| 文件 | 何时使用 | 主要内容 |
| --- | --- | --- |
| [spec.md](specs/_templates/spec.md) | 开始整理功能需求时 | 场景、范围、可观察的行为和验收标准 |
| [plan.md](specs/_templates/plan.md) | 有技术取舍或多个模块协作时 | 方案、影响范围和验证方法 |
| [tasks.md](specs/_templates/tasks.md) | 需要分步开发或跨会话接续时 | 任务依赖、完成情况和验收证据 |

小功能可以只用一份规格。完整协作流程见 [AGENTS.md](AGENTS.md)。
