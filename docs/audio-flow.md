# BotBuddy 怎样收音和交还语音

一句“播放周杰伦的晴天”只应该触发一次点歌。原厂 Agent 和 BotBuddy 同时理解这句话，可能各自答复或执行动作。新版 T1 和 Q1 通过 `SetVoiceCutoff` 控制原厂处理到哪一步。BotBuddy 用它保留原厂唤醒和分句，让百炼直接听录音。原厂进程全程保持运行。

## 从启动到退出

```mermaid
stateDiagram-v2
    [*] --> Waiting: 取得音频锁，设置门控 7
    Waiting --> Waking: 收到唤醒词，立即订阅 VAD
    Waking --> Listening: 本次应答结束，或未收到任何应答事件且已等 1.5 秒
    Waking --> Waiting: 应答开始后一直没有结束，距唤醒已满 30 秒
    Listening --> Waking: 再次唤醒，丢弃旧片段
    Listening --> Waiting: 连续 30 秒无有效分段，退订 VAD
    Listening --> Processing: 收齐一整句且没有紧接的下一段
    Processing --> Listening: 最后一段播完，重新计时 30 秒
    Processing --> Waking: 收到新的唤醒词，旧回调失效
    Processing --> Waiting: 长任务无新播报且已经超时
    Waiting --> Restore: 退出
    Waking --> Restore: 退出
    Listening --> Restore: 退出
    Processing --> Restore: 退出
    Restore --> [*]: 全开请求成功
    state "休眠 · 不订阅 VAD · 7" as Waiting
    state "等原厂应答 · 7" as Waking
    state "收 VAD · 7" as Listening
    state "处理和播放 · 7" as Processing
    state "恢复原厂全开 · 63" as Restore
```

上图的数字是全局 `mask`。每次调用都传 `rules=[]`，会替换设备已有规则。接口没有配套的规则读取服务，退出时恢复原厂全开，不能自动还原自定义规则。第一次设置被明确拒绝时，BotBuddy 不会再发全开请求。

1. **等唤醒。** `botbuddy start` 检查机型、模型连接配置、播放和停止服务、门控服务、话题发布端和资源占用。启动时一次设置门控 7。语音输入只订阅唤醒词和原厂应答事件。休眠时 BotBuddy 没有 VAD 订阅，也不会把环境声发给模型。原厂仍然运行，唤醒词始终有效。
2. **唤醒后立即订阅。** 建立订阅需要时间，订阅前已发布的音频不会重放。趁机器人回答“在呢”时完成订阅，用户就能在应答结束后马上提问。[接收器](../src/botbuddy/integrations/primebot/voice_cutoff.py)用 `event_id` 匹配原厂应答。播报中开始的分段整段丢弃，即使尾帧迟到也不会补收。应答结束后立即允许新的首帧，保留原厂附带的预录音。实机看到过 380 毫秒的首帧，时长会变，程序不截掉固定毫秒数，也不另建音频预录缓冲。
3. **拼好一句再交给模型。** 原厂可能把一句话分成几段。Buddy 等 400 毫秒，看有没有下一段紧跟上来，再把 16 kHz 单声道 PCM16 [封装为 WAV](../src/botbuddy/voice/audio_format.py)。模型可以回答问题，也可以通过[原有工具](../src/botbuddy/core/planner.py)读取技能、查询上下文、提出任务。[普通话槽位](mandarin-slots.md)、技能校验和确认流程保持不变。
4. **播报和接话。** 调用模型、执行普通技能和[播放回复](../src/botbuddy/integrations/primebot/native_media.py)时全程保持 7，宿主丢弃新来的普通分段。多段回复只在最后一段播完时开放接话。新的唤醒事件仍能接管，未提交的语音、旧对话和待确认计划会失效，已经执行的动作不会撤销。[会话主循环](../src/botbuddy/voice/session.py)

### 从回复文字到听见回答

例如用户问“七加八等于几”，Omni 听完用户的 WAV，生成“十五”这句回复。[会话主循环](../src/botbuddy/voice/session.py)把回复交给[语音缓存](../src/botbuddy/voice/speech_cache.py)。同一模型、音色和语言提示下，已有的有效提示音可以直接复用。

```mermaid
flowchart TD
    Text["回复文字"] --> Hit{"本机有有效缓存吗"}
    Hit -->|有| Check["读取 WAV 文件头并校验音频"]
    Hit -->|无| Cloud["百炼按选定音色合成 16 kHz WAV"]
    Cloud --> Save["校验并保存到本机缓存"] --> Check
    Offline["随包断网提示音"] --> Check
    Check -->|16 kHz 单声道 PCM16| Local["原厂播放器直接读取本地 WAV"]
    Check -->|格式或内容异常| Reject["报告错误，不提交播放"]
    Local --> Status["按 trace_id 匹配开始和结束反馈"]
    Status -->|确认最后一段播完| Listen["立即恢复接话，重新计时 30 秒"]
```

已核对的 T1 固件在 `PlayMediaFileRequest.msg` 中约定 16 kHz 单声道，暂不支持用 `sample_rate` 切换播放采样率。因此[百炼合成请求](../src/botbuddy/providers/qianwen/protocols.py)在 `input` 中设置 `"format": "wav"` 和 `"sample_rate": 16000`，详见[百炼 HTTP 接口](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-http-api)。宿主直接提交本机 WAV 文件路径。断网提示音也已按相同格式随包提供。播放时无需重采样或创建临时音频文件。

新版更换了缓存键。升级时不批量合成语音。第一次用到某句提示语时才向百炼请求，随后复用新缓存。旧文件按最近使用时间随容量上限淘汰。若合成服务返回 24 kHz 或损坏的音频，宿主不会将其写入播放缓存。独立合成工具仍可导出其模型支持的原始 WAV。

[宿主播放器](../src/botbuddy/voice/audio.py)只接收本地单声道 PCM16 WAV。音频锁保证前一条播报清理完再播下一条。原厂服务受理请求之后，[媒体客户端](../src/botbuddy/integrations/primebot/native_media.py)还要核对同一个 `trace_id` 的开始、结束和实际播放时长。缺少结束反馈时，不把它当作正常播完。播放期间主会话继续处理唤醒事件，新的唤醒会让旧回复的接话回调失效。

这条路径只处理宿主提示音。点歌等技能仍使用自己的媒体播放能力，向宿主申请扬声器资源的方式不变。

### 30 秒从哪里算

假设第 0 秒唤醒，第 1 秒原厂应答结束，接话期限先设到第 31 秒。第 12 秒收到完整的 VAD 尾帧，期限延到第 42 秒。第 20 秒播完回答，期限再延到第 50 秒。如果一直没有新分段，第 50 秒就退订 VAD，等待下一次唤醒。以上过程不用切换门控。

每个通过校验的分段都会刷新计时。即便模型判断“无有效语音”而没有播报，也从该段结束时算起。原厂持续把环境声识别为分段时，窗口就可能一直保持开启。播放期间丢弃的分段、方向不符的语音和残缺帧不会续时。截止前开始的一句允许在单句时限内说完。

若长任务结束时，距用户说完或最近一次宿主播报已经超过 30 秒，Buddy 安静等唤醒，不再追加提问。超时清除待确认任务和对话记录。下次唤醒后说“确认”不会执行上次的计划。

### 定向收音 Beta

房间里两个人轮流提问，甲唤醒后，乙的普通说话可以被过滤。乙随时可以自己说唤醒词，哪怕距离甲的唤醒只有几秒。原厂唤醒事件始终单独处理，旧方向不会挡住新唤醒。

1. 在[配置文件](configuration.md#门控和交互语言)中把 `voice.directional_listening` 设为 `true`，重新启动生效。默认关闭，不启动额外采集。开启后，休眠时也会测向。为赶上第一次唤醒，[运控板上的测向子进程](../src/botbuddy/integrations/primebot/direction_process.py)每次处理 40 毫秒的内置阵列信号，算出声音先后到达各麦克风的时间差。子进程只向本机主进程传递时间和时差向量。阵列音频不落盘、不上传。持续测向会额外占用 CPU，可能增加待机功耗。
2. 原厂 `KwsResult` 给出唤醒角度，后续 `VadResult` 只有单声道音频。由于没有校准麦克风排列与角度的对应关系，[方向判断](../src/botbuddy/integrations/primebot/voice_direction.py)在全圆角度有效时，取本次唤醒前 0.95 秒内一致的时差做参照。这样无须假定哪个麦克风朝前，也不会用第一句普通说话选人。
3. 每段结束时比较该段和唤醒词的时差分布。两边都稳定且明显不同时才丢弃这一段。其余按正常流程处理，只有通过的原厂语音进入 WAV。新唤醒先清除旧目标，超时清空方向记录，独占应用接管和宿主退出都会停止阵列进程。

运控板需要匹配的 48 kHz 八通道内置源、`pactl`、`parec` 和 NumPy。缺设备、时钟不一致、角度未知、语句太短或反射太强时，可能退回普通收音。它不能辨别同方向的不同人，也不能把混在同一段里的两个人声分离。人或机器人明显转向后请重新唤醒。日志与复测步骤见[真机验收](voice-cutoff.md)。

### 技能交接

普通技能依旧由宿主调度。独占应用运行期间，宿主退订 VAD，保留进程监督和清理检查。应用可能自行修改全局门控，交还时宿主丢弃旧事件并重新写入 7。资源未确认释放时继续暂停。[技能运行协议](skill-protocol.md)保持原有注册和调用方式。现有成语接龙暂未适配。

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
