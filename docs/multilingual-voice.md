# botboddy 多语言支持

展厅里有人用普通话问“今天星期几”，下一位用粤语问“听日呢”。如果机器人需要全程说粤语，启动时指定一次 `--lang yue` 即可。输入交给模型自行理解，回复按同一方言生成和合成。原厂唤醒词不随这个选项变化。

## 试一次粤语

已配置北京地域百炼连接的机器人，在实际安装 BotBuddy 的板上执行以下命令。请先确认[全局门控条件](voice-cutoff.md)。

```bash
botbuddy start --lang yue
```

先说原厂唤醒词，再用普通话提问。听完回复后，用粤语追问。连续 30 秒没有有效语音，必须再说唤醒词。按 `Ctrl+C` 退出，确认日志出现 `VOICE_CUTOFF mask=63`。

默认普通话。要让下次启动仍使用粤语，运行 `botbuddy onboard --lang yue` 并完成模型服务配置，或在 [cfg/config.yaml 的 voice 节](configuration.md)写入 `dialect: yue`。单次需要普通话时执行 `botbuddy start --lang zh`。

## 一句录音怎样变成粤语回答

```mermaid
flowchart LR
    V[原厂 VAD] --> W[16 kHz WAV]
    W --> M[Omni 听取整句]
    M -->|需要工具| S[技能调用和校验]
    S -->|真实结果| M
    M --> Y[粤语口语回复]
    Y --> T[TTS · zh-yue]
    T --> P[原厂媒体播放]
```

- **输入。** [Qwen-Omni 文档](https://help.aliyun.com/zh/model-studio/qwen-omni)列出 `qwen3.8-omni-flash` 的 39 种输入方言，包括粤语。BotBuddy 将整句以 `input_audio` 发给模型，无需额外 ASR，也不把 `--lang` 传成输入语种限制。
- **回复。** [规划器](../src/botbuddy/core/planner.py)在系统提示中指定口语方言，保留技能标识、参数、设备名和歌曲名。模型仍需读取技能说明，调用原有工具。听不清时应澄清。语音确认需要明确说“确认”或“取消”。
- **发音。** [合成配置](../src/botbuddy/providers/qianwen/__init__.py)选用 `qwen-audio-3.1-tts-flash` 和 `longanlingxin_v3.1`。粤语合成传 `language_hints: ["zh-yue"]`，普通话省略方言提示。实际可用范围取决于[对应型号的音色表](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list)。[可选方言列表](voice-cutoff.md)只列当前已接入的输出项。

固定方言适用于宿主的在线播报。技能返回的原文和专名保留，方言口语的自然度需要试听。独立技能自己播放的录音、歌曲、原厂声音和随包普通话断网提示不会自动转换。

## 二开时怎样核对

1. 用 `PYTHONPATH=src:tests python3 -m unittest test_omni test_tts test_voice_cutoff` 检查 WAV 封装、工具调用、语种提示和缓存隔离。测试使用模拟响应，不会调用百炼。
2. 真机上先比较普通话和粤语两次启动的 `VOICE_OMNI` 日志，再用同一段问题验证回复语言。检查 `VOICE_PROCESSING`、`TTS` 和技能真实反馈。模型对口音的理解、设备名准确度和实际发音要分别验收。
3. 增加方言时，先核对输入模型与目标音色各自支持的范围，再更新 `DIALECTS`、提示文案和请求测试。能理解某种方言，仍需核实该音色能否按指定方言合成。

[音频流程](audio-flow.md) · [返回文档导航](README.md) · [返回项目首页](../README.md)
