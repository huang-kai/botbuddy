# BotBuddy 多语言支持

展厅里有人用普通话问“今天星期几”，下一位用粤语问“听日呢”。希望两次都用粤语回答时，启动时选择 `--lang yue`。模型优先按粤语听录音，允许普通话和外语专名混说，回复固定用粤语。原厂唤醒词保持不变。

## 怎样选择

`botbuddy onboard` 的“交互语言”步骤会显示语言名称和代码。首次默认普通话。已有百炼连接时可以跳过模型配置，单独修改语言，无需重填密钥。向导保存到 `~/.botbuddy/cfg/config.yaml` 的 `voice.dialect`，旧配置继续可用。选择范围见[语言和方言表](voice-cutoff.md)。

| 目标 | 命令 |
| --- | --- |
| 保存粤语，以后直接启动 | `botbuddy onboard --lang yue` |
| 使用已保存的语言，未设置时为普通话 | `botbuddy start` |
| 仅本次用普通话 | `botbuddy start --lang zh` |
| 仅本次用阿拉伯语 | `botbuddy start --lang ar` |
| 仅本次用保加利亚语 | `botbuddy start --lang bg` |

在实际安装 BotBuddy 的板上运行。启动前核对[全局门控条件](voice-cutoff.md)。每次只开一个会话，先说原厂唤醒词。连续 30 秒没有有效语音后，下一句要先唤醒。按 `Ctrl+C` 退出，确认日志出现 `VOICE_CUTOFF mask=63` 并核对恢复结果。

## 一句录音怎样变成回答

普通话可以使用[语音意图和槽位 Beta](mandarin-slots.md)，其他语言沿用普通 Agent。两种方式都直接接收录音。

```mermaid
flowchart LR
    V[原厂 VAD] --> W[16 kHz WAV]
    W --> M[Omni 按首选语言理解]
    M -->|回复| T[指定语言的 TTS]
    M -->|动作| S[技能参数校验与执行]
    S -->|普通 Agent 需要继续规划| M
    S -->|普通话单项结果| T
    S -->|外语模式下的提示或确认| L[纯文本翻译]
    L --> T
    T --> P[原厂媒体播放]
```

**听录音。** [Qwen-Omni 文档](https://help.aliyun.com/zh/model-studio/qwen-omni)列出了 `qwen3.8-omni-flash` 的输入范围。BotBuddy 以 `input_audio` 直接提交一整句 WAV。语言提示写进系统指令，不会先生成转写稿，也不按语言代码过滤录音。

**选技能。** [规划器](../src/botbuddy/core/planner.py)先读取技能说明，再按动作定义填写参数。设备名称应来自技能上下文。模型只能向宿主提交计划，参数校验、确认和执行仍由原框架负责。语音中没有可交给技能的逐字原话，要求核对原话的技能可能会多问一次。

**确认与取消。** 有待确认任务时，只用本次新录音判断会话控制。明确确认才能继续，否定和取消会放弃计划。确认工具只接受固定的内部值，各种语言的说法由模型映射。举例来说，保加利亚语可以说“Потвърждавам”或“Отказ”。说了新请求时，按普通语音重新规划，不继承确认权。

**播报。** 模型直接用选定语言回答。[合成配置](../src/botbuddy/providers/qianwen/__init__.py)使用 `qwen-audio-3.1-tts-flash`。普通话省略语言提示，粤语用 `zh-yue`。阿拉伯语和保加利亚语分别使用 Naseem、Zora 专用音色。选项取决于[音色表](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list)。

外语模式的常用提示使用[预置文案](../src/botbuddy/voice/prompts.py)。技能动态产生的描述、确认问题和执行结果在播报前交给 Omni 翻译。这个请求仅包含文字，不携带录音或工具，会增加延迟和费用。原始参数及执行结果保持不变。独立技能自己播放的内容、SDK 客户端传入的文本、歌曲、原厂声音和随包普通话断网音频不自动翻译。

## 怎样核对

- [三语实测](voice-eval.md)分开统计意图、动作、参数、否定和会话控制。媒体名、设备名和否定词要逐条检查。
- `PYTHONPATH=src:tests python3 -m unittest test_cli test_omni test_tts test_voice_cutoff` 使用模拟响应检查向导、语音请求和缓存隔离，不调用百炼。
- 真机上核对 `VOICE_OMNI` 日志、唤醒、30 秒静默、实际目标和发音。合成录音的结果无法覆盖距离、噪声、原厂 VAD 截断或地区口音。
- 增加语言时先核对 Omni 输入范围和 TTS 音色，再更新 `LANGUAGES`、必要的专用音色、会话控制说法、提示文案与请求测试。

[音频流程](audio-flow.md) · [返回文档导航](README.md) · [返回项目首页](../README.md)
