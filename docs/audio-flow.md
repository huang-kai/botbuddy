# BotBuddy 怎样收音和交还语音

一句“播放周杰伦的晴天”只应该触发一次点歌。原厂 Agent 和 BotBuddy 同时理解这句话，可能各自答复或执行动作。新版 T1 和 Q1 通过 `SetVoiceCutoff` 控制原厂处理到哪一步。BotBuddy 用它保留原厂唤醒和分句，让百炼直接听录音。原厂进程全程保持运行。

## 从启动到退出

```mermaid
stateDiagram-v2
    [*] --> Waiting: 接口和音频锁就绪
    Waiting --> Waking: 新的原厂唤醒词
    Waking --> Listening: 本次应答结束或等待超时
    Listening --> Waking: 再次唤醒，丢弃旧片段
    Listening --> Waiting: 30 秒无有效语音
    Listening --> Processing: 收齐一整句且没有紧接的下一段
    Processing --> Listening: 播放结束且仍有时间
    Processing --> Waiting: 处理期间已超时
    Waiting --> Restore: 退出
    Waking --> Restore: 退出
    Listening --> Restore: 退出
    Processing --> Restore: 退出
    Restore --> [*]: 全开请求成功
    state "等唤醒 · 3" as Waiting
    state "等原厂应答 · 3" as Waking
    state "收 VAD · 7" as Listening
    state "处理和播放 · 3" as Processing
    state "恢复原厂全开 · 63" as Restore
```

上图的数字是全局 `mask`。每次调用都传 `rules=[]`，会替换设备已有规则。接口没有配套的规则读取服务，退出时恢复原厂全开，不能自动还原自定义规则。第一次设置被明确拒绝时，BotBuddy 不会再发全开请求。

1. **等唤醒。** `botbuddy start` 检查机型、模型连接配置、播放和停止服务、门控服务、话题发布端和资源占用。进入档位 3 后，BotBuddy 不播报开场白。原厂保留采音和唤醒词检测，普通说话不会生成发给模型的请求。
2. **等应答，收完整的一句。** 刚唤醒就收音，机器人自己说的“在呢”也可能送进模型。Buddy 用 `event_id` 找到对应的原厂应答，等它结束再开启档位 7。用户说话稍有停顿，原厂可能把一句话分成好几段。Buddy 在每段末尾等 400 毫秒，期间下一段开始就把声音接起来，合成一条请求。这会给普通单句增加约 0.4 秒等待。再次唤醒会丢弃未提交的声音、清空对话和待确认任务。[门控接收代码](../src/botbuddy/integrations/primebot/voice_cutoff.py)
3. **交给模型。** 暂停 VAD，把 16 kHz 单声道 PCM16 在内存中[封装为 WAV](../src/botbuddy/voice/audio_format.py)。模型直接听录音，可以回答问题，也可以通过[原有工具](../src/botbuddy/core/planner.py)读取技能、查询上下文、提出任务。带有[槽位声明](mandarin-slots.md)的普通话简单指令还可以在首轮提交候选。框架校验任务和资源，按需请求确认，再调用技能并处理执行结果。
4. **播报和接话。** 回复经 TTS 合成 24 kHz 单声道音频，沿用[原厂媒体播放](../src/botbuddy/integrations/primebot/native_media.py)。播报结束才按剩余时间重新收音。任务或播报期间暂停收音，避免把回声当成下一轮指令。[会话主循环](../src/botbuddy/voice/session.py)

### 30 秒从哪里算

假设 0 秒唤醒，第 12 秒说完第一句，第 20 秒播完回复。下一次收音截止在第 42 秒，用户还有 22 秒。模型判定为噪声的片段不会刷新时间。截止前已开始的有效语句允许在单句时限内说完。

如果点歌播放了一分钟，结束时已超过这 30 秒，Buddy 就安静等唤醒。超时清除待确认的任务和对话记录。下次唤醒后说“确认”，不会执行上次的计划。

### 技能交接

普通技能依旧由宿主调度。独占应用运行期间，宿主暂停语音处理，保留进程监督和清理检查。交还时丢弃旧事件，重新写入唤醒档位，避免依赖交接前缓存的状态。资源未确认释放时继续暂停。[技能运行协议](skill-protocol.md)保持原有注册和调用方式。现有成语接龙暂未适配。

## SDK 客户端如何接入

语音会话只提供 `PlayTts` 服务，使用当前语言对应的播报音色。

| 启动选项 | `aimdk_msgs/srv/PlayTts` 服务 |
| --- | --- |
| 省略或 `--sdk-bridge botbuddy` | `/botbuddy/PlayTts` |
| `--sdk-bridge native` | `/aimdk_5Fmsgs/srv/PlayTts`，同名服务冲突会报错 |
| `--sdk-bridge off` | 不提供 |

桥接只在宿主空闲时接单，服务响应表示请求已接受。播放期间暂停收音。原先在等唤醒的设备播完仍等唤醒。详见[桥接实现](../src/botbuddy/integrations/primebot/sdk_bridge.py)。

## 检查恢复

按 `Ctrl+C` 或说“退出语音助手”结束会话。应在日志看到 `VOICE_CUTOFF mask=63`，再用原厂唤醒词核实日常对话。收到退出信号后，清理阶段仍会等待全开请求的结果。服务拒绝、掉电或强制结束进程时不能保证恢复，按[门控恢复和真机验收说明](voice-cutoff.md)处理。

[返回文档导航](README.md) · [返回项目首页](../README.md)
