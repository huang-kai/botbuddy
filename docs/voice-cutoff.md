# 用原厂唤醒和 VAD 接入百炼

用户说完一句话，原厂已经给出了分段音频。旧版 BotBuddy 还要切换 Agent 模式、重启进程、把音频送给 ASR，再把文字交给模型。新 SDK 允许把原厂处理停在 VAD，让能理解声音的模型直接处理这一句。

```mermaid
flowchart TD
    K[等待原厂唤醒词] -->|KwsResult| V[接收原厂 VAD 分段]
    V -->|静默 30 秒| K
    V -->|完整语句| W[内存封装 WAV]
    W --> Q[百炼 Qwen-Omni]
    Q -->|需要技能| P[读取 SKILL.md 和校验参数]
    P -->|通过原有确认流程| S[执行技能]
    S -->|真实结果| Q
    Q -->|对话回复| T[指定方言合成和播放]
    T -->|播报结束| V
```

## T1 和 Q1 的接口依据

核对了 [T1 v1.2.2.8](https://github.com/QyroTech/qyro-t1-sdk/tree/6f2e062cb12b73e1db2ce0fad2ec522b1618a001/aimdk_msgs/agent) 与 [Q1 v1.2.2.7](https://github.com/QyroTech/qyro-q1-sdk/tree/566bb40edeae259e48b23316a856911010439051/aimdk_msgs/agent)。下列三个接口的定义在这两个提交中一致。机载固件需要单独核对。

| 接口 | 消息或服务 | 用法 |
| --- | --- | --- |
| `/aima/agent/speech/cutoff` | `SetVoiceCutoff` | 全局设置，写入时同时替换 `mask` 和整张 `rules` 表 |
| `/aima/agent/kws_result` | `KwsResult` | 原厂检测到唤醒词后产生的事件，包含 `event_id` 和 `keyword` |
| `/aima/agent/vad_result` | `VadResult` | 同一语句按 `BOS → CONTINUE → EOS` 收集 `pcm`，格式为 16 kHz 单声道小端 PCM16 |

两个话题均使用 Best Effort、Volatile、深度 10。服务返回须检查响应码与成功状态。公开 SDK 只提供设置接口，没有读取当前截流点和规则的配套服务。写入前要确认没有其他应用依赖自定义规则。

`MASK_KWS=3` 保留采音和唤醒词检测，关闭 VAD 及后续处理。`MASK_VAD=7` 增加语音分段，原厂 ASR、NLU 和动作执行仍被截断。`MASK_ALL=63` 和空规则对应出厂全链路。待机仍要检测唤醒词，不能等同于麦克风断电。节电幅度需要同机测量。

## 百炼的输入和输出能力

[Qwen-Omni 模型选型与 WAV 输入](https://help.aliyun.com/zh/model-studio/qwen-omni)列出非实时 `qwen3.8-omni-flash` 的 74 种输入语言和 39 种输入方言。粤语、香港粤语、四川话、上海话、闽南语等都在输入范围内。它可以直接理解完整 WAV，也支持[函数调用](https://help.aliyun.com/zh/model-studio/qwen-function-calling)。它输出文字或工具调用。方言发音由后续 TTS 的模型、音色和语种参数共同决定。

[Qwen-Audio-TTS 音色表](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list)给出的 `qwen-audio-3.1-tts-flash` 多语种与方言音色包括 `longanlingxin_v3.1`。合成粤语时应使用粤语口语文案和单一提示 `language_hints: ["zh-yue"]`。可听懂的方言数量不能直接当成可稳定合成的方言数量。

## 真机验收

分别记录 T1、Q1 的机型、固件、原厂 Agent 进程号和接口检查结果。先在没有其他门控应用的设备上核对下面三项。命令只检查接口，不会录音、切换门控或运行技能。

```bash
ros2 service type /aima/agent/speech/cutoff
ros2 topic info -v /aima/agent/kws_result
ros2 topic info -v /aima/agent/vad_result
```

确认服务类型为 `aimdk_msgs/srv/SetVoiceCutoff`，两个话题分别有 `KwsResult` 和 `VadResult` 发布端。还要确认机载标准消息包提供现有播放路径需要的 `PlayMediaFile`、`StopTtsTraceId`、`TtsStatus` 与 `PlayStateChange`。公开语音门控定义不能证明这些机载媒体接口都已部署。不要用下载的 SDK 覆盖机载包。

| 场景 | 应观察到的结果 |
| --- | --- |
| 启动后不说唤醒词，直接说普通业务句 | 不提交语音请求，不执行技能 |
| 说原厂唤醒词，接着问“今日星期几” | 接收完整一段，只有 BotBuddy 给出业务答复，检查首字和尾音 |
| 同一会话分别用普通话和粤语追问 | 保持启动时指定的输出方言，人工核对语义和发音 |
| 播报期间出现回声 | 不把播放内容当下一句 |
| 安静超过 30 秒，再说业务句 | 回到等待唤醒，不发送音频。再次说唤醒词后恢复 |
| 请求一个只读技能，再模拟需确认的操作并取消 | 技能按原目录发现，取消后无写入。再次唤醒不能确认上一轮的操作 |
| 退出并用原厂唤醒词提问 | 检查门控恢复结果、原厂能否独立回答、进程号是否保持不变 |

对照测试使用相同的音量、网络、麦克风和观察时长。把实际请求数、门控转换和实测功耗分开记录。先征得现场人员同意，避免在日志里保存原始语音、密钥和设备标识。
