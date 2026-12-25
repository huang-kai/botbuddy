# 用原厂唤醒和 VAD 接入百炼

用户说完一句话，原厂 VAD 会给出分段音频。BotBuddy 用语音门控把原厂处理停在 VAD，拼好整句 WAV 后直接交给模型。

> **启动前先确认全局门控可以由 BotBuddy 独占。** `SetVoiceCutoff` 每次都会覆盖全局档位和整张规则表。公开 SDK 没有配套的读取接口。BotBuddy 每次写空规则，退出时请求 `MASK_ALL=63` 和空规则，无法找回其他程序原先设置的规则。如果设备有自定义策略，先取得原始配置和恢复方案。

## 默认普通话，按需指定语言或方言

确认机器人已安装本分支，按下面的真机验收步骤检查机载接口。已配置北京地域百炼连接的机器可以直接运行 `botbuddy start --lang yue`。首次配置可在本分支源码目录执行以下命令。请在 T1 或 Q1 的运控板安装、配置和启动。大脑板执行 `start` 会在接管门控前退出。

```bash
source ./scripts/install.sh --no-onboard
botbuddy onboard
botbuddy start               # 使用已保存的语言，未设置时为普通话
# 按 Ctrl+C 退出并确认恢复后，再试粤语
botbuddy start --lang yue
```

首次填写北京地域百炼的 Host 和 Key，在第二步选交互语言和音色，最后按需安装技能。默认普通话。已有凭据时可以跳过模型配置，选“修改交互语言或音色”。`botbuddy onboard --lang yue` 跳过语言菜单，选好音色后保存粤语。也可以手动修改[配置文件](configuration.md)的 `voice.dialect`。`botbuddy start --lang yue` 只覆盖本次会话。设备缺少必要接口时停止启动，不会重启 Agent 或切换语音模式。

以粤语为例，先说原厂唤醒词，等机器人应答完再问“今日星期几呀？”，也可以用普通话追问。两句都按粤语合成。启动时不播报开场白，唤醒词本身由原厂引擎决定。按 `Ctrl+C` 退出后检查恢复结果。

## 为什么启动时只写一次门控

一次普通对话只需切换本机 VAD 订阅。下图用连续两次唤醒说明各个接口的先后关系。前一次还在接话期时再次唤醒，会复用已有订阅。图中第二次唤醒发生在超时之后。

```mermaid
sequenceDiagram
    participant A as 原厂语音服务
    participant H as 运控板 BotBuddy
    participant P as 本机媒体播放器
    H->>A: 建立门控客户端，订阅唤醒和应答
    H->>P: 建立本次会话复用的播放、停止客户端和状态订阅
    Note over H,P: 确认播放和停止服务可用，状态订阅已匹配
    H->>A: 启动检查通过，写入门控 7 和空规则
    Note over A,H: 等待唤醒，保留唤醒词和应答状态订阅
    A-->>H: KwsResult 识别唤醒词
    H->>H: 立即订阅 vad_result
    A-->>H: 同一 event_id 的 TtsResult 应答结束
    A-->>H: VadResult 新首帧、后续帧、尾帧
    H->>H: 合并分段，过短或采样全零则丢弃且不续时
    H->>H: 通过检查后记录 RMS，调用模型或技能，按自然停顿拆分长回复
    loop 逐段播放
        H->>P: PlayMediaFile 提交本机 WAV 路径
        P-->>H: 当前 trace_id 开始播放
        opt 还有下一段
            H->>H: 后台查下一段缓存或请求合成，主线程继续接收唤醒
        end
        P-->>H: 当前 trace_id 自然结束
    end
    H->>H: 恢复接话，重新计时 30 秒
    Note over A,H: 期间没有新的有效整句
    H->>H: 退订 vad_result，门控仍为 7
    Note over H: 保留最近三轮回答，丢弃待确认任务
    A-->>H: 下一次 KwsResult
    H->>H: 再次订阅 vad_result，等本次应答结束
    H->>A: 退出时清空历史，请求门控 63 和空规则
```

独占应用可能自行修改全局门控。应用交还并通过清理检查时，宿主会重新写入 7。完整的[接话状态图](audio-flow.md#从启动到退出)和[模型与技能分工](architecture.md#模型怎样选择技能)分别说明超时和任务处理。

## T1 和 Q1 的接口依据

核对了 [T1 v1.2.2.8](https://github.com/QyroTech/qyro-t1-sdk/tree/6f2e062cb12b73e1db2ce0fad2ec522b1618a001/aimdk_msgs/agent) 与 [Q1 v1.2.2.7](https://github.com/QyroTech/qyro-q1-sdk/tree/566bb40edeae259e48b23316a856911010439051/aimdk_msgs/agent)。下列四个接口的字段和常量在这两个提交中一致。机载固件需要单独核对。

| 接口 | 消息或服务 | 用法 |
| --- | --- | --- |
| `/aima/agent/speech/cutoff` | `SetVoiceCutoff` | 全局设置，写入时同时替换 `mask` 和整张 `rules` 表 |
| `/aima/agent/kws_result` | `KwsResult` | 用 `event_id` 和 `keyword` 识别新唤醒，开启测向后还检查 `doa` 和 `doa_mode` |
| `/aima/agent/tts_result` | `TtsResult` | 通过 `event_id` 和 `state` 判断本次唤醒的应答是否结束 |
| `/aima/agent/vad_result` | `VadResult` | 每个分段按 `BOS → CONTINUE → EOS` 收集 `pcm`，格式为 16 kHz 单声道小端 PCM16 |

以上三个话题的订阅均使用 Best Effort、Volatile、深度 10。服务返回须检查响应码与成功状态。公开 SDK 只提供设置接口，没有读取当前截流点和规则的配套服务。写入前要确认没有其他应用依赖自定义规则。

`MASK_VAD=7` 保留原厂采音、唤醒和语音分段，截断后续语义处理和动作执行。`MASK_ALL=63` 和空规则对应出厂全链路。BotBuddy 的休眠指退订 `vad_result`。原厂仍然检测声音，机器人操作系统和麦克风的电源状态不由这个开关控制。

### 本机媒体接口

| 接口 | 用途 |
| --- | --- |
| `/aimdk_5Fmsgs/srv/PlayMediaFile` | 提交运控板上的 16 kHz 单声道 PCM16 WAV 绝对路径 |
| `/interaction/tts_status` | 按 `trace_id` 核对 BotBuddy 本次播放是否开始、正常结束 |
| `/aimdk_5Fmsgs/srv/StopTtsTraceId` | 唤醒词打断、退出或异常清理时，只停止宿主本段尚未结束的播放 |
| `/botbuddy/PlayTts` | BotBuddy 默认向其他程序提供的文字播报入口，可用 `--sdk-bridge off` 关闭 |

启动时直接在本次会话的播放节点上检查三个原厂媒体接口。就绪后才写入门控 7、开放已启用的 `PlayTts` 入口并记录 `VOICE_WAITING_FOR_NATIVE_LISTENING startup`。收到 `PlayTts` 的受理结果后，还要看实际播放的开始和结束反馈。排查“能听见在呢，却听不见回答”时，分别核对[两种播报结束信号](audio-flow.md#两种播报结束信号)。

播放中再次说唤醒词，主线程会用新会话编号使旧播报失效。如果原厂还没停，宿主等本段停止确认后再交还扬声器。已预合成的余段不会续播，原厂应答结束后就可以问新问题。普通说话不会触发这个流程。详见[播报中怎样打断](audio-flow.md#播报中怎样打断)。

### 一句话的起止和超时

在 T1 上固定门控 7 并持续订阅时，原厂退出对话后仍能收到 VAD。为了避免空闲时接收和丢弃这些音频，BotBuddy 在本地管理订阅。

1. [门控接收器](../src/botbuddy/integrations/primebot/voice_cutoff.py)确认原厂服务和发布端就绪后设置 7，保留唤醒与应答订阅。收到新唤醒时立即订阅 VAD。接话中再次唤醒会复用已有订阅，清掉旧片段和待确认的任务，保留最近三轮回答，并更新[唤醒方向](audio-flow.md#定向收音-beta)。重复投递同一事件不会换方向或延长接话时间。
2. 本地等同一 `event_id` 的原厂应答结束、中断或失败。应答期间开始的分段不要，结束后立即接收新的 BOS，包括原厂首帧的预录音。若完全没有收到应答事件，唤醒 1.5 秒后开放收音，沿用唤醒时的截止时间。若已收到开始但一直等不到结束，从唤醒起满 30 秒退订 VAD，避免长应答误入模型。两种超时都会记录 `VOICE_WAKE_REPLY_TIMEOUT`。
3. 每段按同一 `event_id` 从 BOS 拼到 EOS，保留首尾帧。EOS 之后等 400 毫秒，期间出现新 BOS 就接着收，分段之间允许换编号。最后一段结束后只提交一次，正常单句因此多等约 0.4 秒。两条独立指令若间隔过短，也可能被合并。整句音频须在 0.2 至 15 秒之间，收集时间上限 18 秒。缺少开头、段内编号错配、PCM 字节数为奇数或帧间隔超过 3 秒时丢弃残句。Best Effort 不能保证所有中间帧都到达。
4. [语音会话](../src/botbuddy/voice/session.py)在调用模型、执行普通技能和播放时保持 7，在本地忽略语音分段。原厂应答或宿主最后一段播报结束后，重新给用户 30 秒接话。通过方向筛选的分段先合并，整句不足 200 毫秒或所有采样都为零就丢弃，不上传也不刷新计时。其余整句从最后一个尾帧重新计时。即使本轮模型不播报，也保留这 30 秒。截止前开始的分段可在单句时限内说完。超时后退订 VAD，清除方向和待确认任务，保留最近三轮回答。独占应用另按[交接规则](skill-protocol.md)处理。

2026-12-25 在 T1 大脑板用临时程序验证过订阅切换。门控固定为 7，订阅时累计收到 728 帧，运控板对应的 VAD 数据包计数也是 728。两次主动退订期间均收到 0 帧，恢复订阅后又能收音。另一次观察共 124 秒，原厂产生 43 个完整分段，最长空档约 8.6 秒，因此没有自然超时。退订期间原厂 VAD 线程仍在运行。这些数据不能推算整机节电量，也不代表运控板部署后已经验证了休眠再唤醒。

### 怎样看音量观测值

`VOICE_UTTERANCE` 每句记一行统计。以下是一次离线回放的音量字段。

```text
rms_mode=observe rms=198.0 max_frame_rms=430.1 frames_ge_200=26/70
```

- `rms` 用整句全部 PCM16 采样计算均方根。前面的预录音和中间的停顿都会影响这个值。
- `max_frame_rms` 是音量最高的一帧的 RMS。[音量计算](../src/botbuddy/voice/audio_format.py)每 20 毫秒取 320 个采样点，最后不足一帧按实际长度计算。
- `frames_ge_200=26/70` 表示总计 70 帧，其中 26 帧的 RMS 达到或超过 200。这里只统计帧数，不逐帧输出日志。

**RMS 200 只用于观测。** 上例来自一条降低音量、前面加了 380 毫秒静音的粤语“确认”，整句 RMS 低于 200，仍然原样送入规划。判断全静音会检查每个采样值，即使显示的 RMS 四舍五入为 0.0，也可能有微弱信号。非零背景声仍可能触发请求。待机时没有 VAD 订阅，不计算这组指标。

### 怎么判断一句话停在哪一步

| 日志 | 看什么 |
| --- | --- |
| `VOICE_CUTOFF mask=7` | 启动或独占应用交还时设置门控。休眠和唤醒都保持此档位 |
| `VOICE_VAD subscribed` | 已向本机 ROS 节点注册分段回调，首帧到达还取决于通信匹配 |
| `VOICE_WAKE_REPLY state=2` | 应答结束，开始接收新分段。状态 3 表示中断，4 表示失败。对话内再唤醒不会重复写 7 |
| `VOICE_DIRECTION ready` | 测向进程已收到第一帧。若出现 `unavailable`，检查运控板的阵列源与依赖 |
| `VOICE_DIRECTION wake_deg=235 mode=1 locked=True` | 示例角度为 235°，本次唤醒取得稳定参照。`locked=False` 时本轮按普通方式收音，旧参照已丢弃 |
| `VOICE_DIRECTION ignored similarity=...` | 当前分段与唤醒方向明显不同，已丢弃。数值是时差向量相似度，不是角度 |
| `VOICE_WAKE_REPLY_TIMEOUT` | 状态 0 表示没有匹配的播报事件，1 表示收到了开始但没收到结束 |
| `VOICE_WINDOW_OPEN` | 可以接收新的语音分段，查看剩余的接话时间 |
| `VOICE_VAD_DROP reason=too_short` / `reason=silence` | 合并后不足 200 毫秒或采样全零，保留原接话期限，不发模型 |
| `VOICE_UTTERANCE segments=2 audio_ms=1800` | 两段合为一句，共 1.8 秒。同行的 RMS 字段用于比较轻声、正常说话和环境声 |
| `VOICE_PROCESSING`、`PLAN_READY_SECONDS` | 前者表示开始本轮处理，后者是得到候选计划或回复的时间，不含后续执行和播放 |
| `VOICE_CONFIRMATION_PENDING` | 已播报确认问题，等待新的录音对本批动作授权 |
| `SKILL_FALLBACK` | 模型指定了不可用的技能，本批不执行，转入[无工具回答](architecture.md#没有合适的技能时机器人怎么回答) |
| `TTS_CACHE hit`、`TTS_CACHE miss` | 看回复是否需要合成。若缺少声音，继续核对[原厂播放反馈](audio-flow.md#从回复文字到听见回答) |
| `TTS_PREFETCH part=2/3` | 第一段已收到播放中反馈，后台开始准备第二段。这里只表示开始准备 |
| `TTS_PREFETCH_WAIT part=2/3 wait=0.000s` | 上一段结束后取第二段几乎没有等待。段间实际停顿还包括写缓存和原厂的 `start_wait` |
| `VOICE_PLAYBACK_INTERRUPTED part=1/3 reason=kws` | 新唤醒打断本次回答。后续应看到新一轮原厂应答和接话窗口，旧回答不再续播 |
| `MEDIA_ACCEPTED`、`MEDIA_FINISHED` | 对照同一个 `trace_id`，分别确认原厂受理和正常播完。没有唤醒却提前结束时查看 `MEDIA_PLAYBACK_ERROR` 和 `MEDIA_FAILURE` |
| `TURN_ERROR ValueError` | 后面是抛错函数、行号和经过脱敏、截长的错误原因 |
| `VOICE_VAD unsubscribed` | 已退订语音分段，独占交接和退出也会释放订阅 |
| `VOICE_WAITING_FOR_NATIVE_LISTENING` | 等待下一次唤醒。启动时没有 VAD 订阅，所以无需先退订 |
| `VOICE_CUTOFF mask=63` | 退出时恢复全开的请求成功 |

门控失败时停止收音并报告错误。首次设置被明确拒绝时，原厂保持原状态，BotBuddy 不再写入。已接管或写入结果未知时，清理逻辑尝试恢复 63。强杀、掉电或服务离线会让清理失效。确认没有其他程序在用门控且原先就是默认规则后，可在本机 SDK 目录运行 `python3 examples/python/voice_cutoff.py`，选择 `MASK_ALL`（上述版本为选项 7），核实成功返回并实测原厂唤醒和回答。原有自定义规则应由持有规则的应用恢复。

## 百炼的输入和输出能力

[Qwen-Omni 模型选型与 WAV 输入](https://help.aliyun.com/zh/model-studio/qwen-omni)列出非实时 `qwen3.8-omni-flash` 的 74 种输入语言和 39 种输入方言。粤语、香港粤语、四川话、上海话、闽南语等都在输入范围内。它可以直接理解完整 WAV，也支持[函数调用](https://help.aliyun.com/zh/model-studio/qwen-function-calling)。它输出文字或工具调用。方言发音由后续 TTS 的模型、音色和语种参数共同决定。

[Qwen-Audio-TTS 音色表](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list)给出的 `qwen-audio-3.1-tts-flash` 多语种与方言音色包括 `longanlingxin_v3.1`。合成粤语时应使用粤语口语文案和单一提示 `language_hints: ["zh-yue"]`。可听懂的方言数量不能直接当成可稳定合成的方言数量。

下表列出已接入的 19 个选项。`--lang` 和 `voice.dialect` 共用代码。Omni 优先按指定语言理解录音，允许混说。语言提示写入模型指令，TTS 的 `language_hints` 仅用于合成。普通话和中文方言默认使用 `longanlingxin_v3.1`。可以在向导第二步[按语言更换音色](multilingual-voice.md)，不影响下表的合成提示。

| 代码 | 输出 | 合成提示 |
| --- | --- | --- |
| `zh` | 普通话 | 省略 |
| `yue` | 粤语 | `zh-yue` |
| `sh` | 上海话 | `zh-sh` |
| `ne` | 东北话 | `zh-ne` |
| `cq` | 重庆话 | `zh-cq` |
| `sx` | 陕西话 | `zh-sx` |
| `yn` | 云南话 | `zh-yn` |
| `nb` | 宁波话 | `zh-nb` |
| `gs` | 甘肃话 | `zh-gs` |
| `en` | 英语 | 省略 |
| `ja` | 日语 | `ja` |
| `ko` | 韩语 | `ko` |
| `fr` | 法语 | `fr` |
| `de` | 德语 | `de` |
| `es` | 西班牙语 | `es` |
| `ar` | 阿拉伯语 | `ar` |
| `bg` | 保加利亚语 | `other`，配专用音色 `zora_bg` |
| `ru` | 俄语 | `ru` |
| `th` | 泰语 | `th` |

[百炼请求代码](../src/botbuddy/providers/qianwen/llm.py)通过 [Chat Completions](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions) 提交 `input_audio`，使用 Base64 WAV。音频在内存中组装，不保存用户录音文件。读取技能和回传结果可能产生多次模型调用，同一轮历史中含有用户音频。[跨唤醒的对话记忆](audio-flow.md#跨唤醒的对话记忆)只保留最近三轮的语音占位与文字回复，处理失败或程序退出时清空。提示音缓存保存的是合成结果，按模型、音色和方言区分。

## Skill 兼容范围

[规划器](../src/botbuddy/core/planner.py)继续使用 `read_skill_file`、`get_skill_context` 和 `execute_tasks`。技能目录、注册、安装、配置、启停、参数校验、任务执行和结果回传方式均沿用原实现。无需修改 `SKILL.md`。

普通话下，带有效 `cfg/slots.yaml` 的技能还会开放[意图识别 Beta](mandarin-slots.md)。简单请求可直接用工具名选择意图，以 JSON 提交槽位。宿主在本地核对真实清单、参数和确认要求，单项意图收到执行反馈后结束。其他请求沿用下述流程。

语音请求选中某个技能后，宿主将该技能说明、其中明确链接的 `references/buddy.md` 和已声明的 CLI 只读 `context` 一次返回。每句重新查询，重复读取同一份说明不会重复查询。未声明 CLI 查询的技能仍可通过原工具按需取上下文。模型明确请求刷新时按原流程处理。直连百炼时，同一句的多次规划请求复用 HTTPS 连接，交出计划或异常退出时关闭。详见[流程与三语对照实验](voice-planning.md)。

- 一般会话只接受当前录音首轮的无语音或退出指令。等待确认时，模型只看到这一次录音和 `voice_control`，不会看到上一轮工具、历史或技能目录。有效的明确确认才能放行原计划，普通文字回复不能放行。独立新请求改走一般规划。判断仍可能出错。
- 语音规划只向模型呈现动作名、参数、必填项、描述、资源和交互方式。CLI 命令模板留在宿主，仍由原有校验器检查动作和参数。
- 语音请求中技能收到的 `request_text` 为空，灯控等技能会按自身规则再次确认目标。SDK 桥接提供 `PlayTts`。不需要桥接时可加 `--sdk-bridge off`。
- 固定回复语言覆盖模型回复、宿主提示及在线合成。外语模式下，技能描述、确认问题和结果在播报前交给同一模型翻译，仅发送文本，禁用工具。增加的调用会带来延迟和费用。保留原始执行结果。随包断网音频仍为普通话，自行播音的技能、SDK 外部传入的文本、歌曲及原厂提示不自动翻译。
- 独占应用仍自行管理语音。交还时先确认资源已释放，清除滞留事件，重新写入 `MASK_VAD=7`。现有 `chengyu-chain` 依赖旧的收音话题和启动检查，暂不兼容本分支。技能注册、启停及安装流程不变。

## 离线复核

从 BotBuddy 仓库根目录可运行下列测试。设置了依赖的系统 Python 即可运行，测试替代 ROS 设备和百炼 HTTP 响应，不向真实设备发送指令。

```bash
PYTHONPATH=src:tests python3 -m unittest test_voice_cutoff test_voice_direction test_omni test_tts test_audio_playback test_voice test_cli.CliTests test_t1
bash scripts/test.sh
```

工作区的 `../../sdk/qyro-t1-sdk` 和 `../../sdk/qyro-q1-sdk` 存在时，门控测试直接解析两套 SDK 的消息和服务定义。没有 SDK 的独立检出会使用最小门控模拟类型，桥接定义检查会跳过。完整脚本也会运行相邻 `BotSkills` 仓库中已存在的测试。离线通过只说明本地行为与请求结构符合预期。

### 本分支的验证记录

[当前运控板版本验收记录](release-validation.md)覆盖本机播放、16 kHz 缓存和移除重采样后的离线回归。下列数据分阶段保留，早期板卡上的观测和合成信号实验各有适用范围。

2026-12-23 使用 Python 3.12 运行 `bash scripts/test.sh`。代码提交 `5085af1` 的 BotBuddy 测试共 545 项通过。已移除专测旧模式切换、重启和旧音频话题的用例。本次覆盖两套 SDK 的定义、普通话默认值、粤语请求、静默超时、独占交接、技能调用、待确认任务过期，以及退出与恢复失败。

- 收到取消信号时仍发送一次 `mask=63, rules=[]`。原厂拒绝全开时向调用者报告失败。告别语合成失败不会重新收音。
- 临时构建并解压纯平台 RPK，检查门控代码、文档、启动帮助、全部九种输出选项和 `skill list`。移除的模式切换脚本未进入包内。
- 相邻七套 Skill 测试共运行 967 项，965 项通过。点歌台的两个 SDK 子用例引用了旧目录 `sdk_t1-v1.0.0.0` 和 `primebot-q1-sdk`，按环境跳过。相邻仓库原有测试通过不代表独占游戏已支持门控。

多语言改版后再次运行完整脚本，BotBuddy 552 项通过，相邻 Skill 仍为 965 项通过、2 项跳过。另行检查了纯平台包内的 19 个语言选项，并用合成 WAV 连接北京地域百炼，见[三语实测](voice-eval.md)。没有连接机器人。机载门控与独立媒体播放能否共存、唤醒响应、发音效果和待机功耗均待实测。

2026-12-25 更新门控与定向收音后，BotBuddy 的 591 项离线测试通过。另在 T1 运控板上用内存生成六路模拟麦克风信号，加入两路回采干扰。测试覆盖 12 个唤醒角度和 15、5、0 dB 三档信噪比。相对唤醒方向偏 0°、15° 的 72 段都通过，偏 90°、180° 的 72 段都被过滤。这组试验采用理想阵列和合成信号，没有开启真机麦克风。实际房间反射、麦序、回声、机器人转向和功耗仍需现场验证。

固定门控和本板安装版本通过 582 项 BotBuddy 离线测试。移除了安装转发和双向配对对应的旧测试，新增本地安装、退订后新唤醒、迟到的旧帧、订阅失败和无播报续时等检查。

## 真机验收

分别记录 T1、Q1 的机型、固件、原厂 Agent 进程号和接口检查结果。登录运控板，在没有其他门控应用运行时核对板号、输入和播放接口。以下命令只读，不会录音、切换门控或运行技能。

```bash
cat /robot/data/info/soc_index  # 应为 0
ros2 service type /aima/agent/speech/cutoff
ros2 topic info -v /aima/agent/kws_result
ros2 topic info -v /aima/agent/tts_result
ros2 topic info -v /aima/agent/vad_result
ros2 service type /aimdk_5Fmsgs/srv/PlayMediaFile
ros2 service type /aimdk_5Fmsgs/srv/StopTtsTraceId
ros2 topic info -v /interaction/tts_status
```

确认服务类型为 `aimdk_msgs/srv/SetVoiceCutoff`，核对 `KwsResult`、`TtsResult` 和 `VadResult` 发布端。三种消息定义都需要安装。若只有 `TtsResult` 发布端缺失，唤醒会按上面的超时规则开放收音。还要确认机载标准消息包提供现有播放路径需要的 `PlayMediaFile`、`StopTtsTraceId` 和 `TtsStatus`。启用 SDK 播报入口时还需要 `PlayTts` 和 `CommonState`。公开语音门控定义不能证明这些机载媒体接口都已部署。不要用下载的 SDK 覆盖机载包。

| 场景 | 应观察到的结果 |
| --- | --- |
| 启动后不说唤醒词，直接说普通业务句 | 不提交语音请求，不执行技能 |
| 说原厂唤醒词，等应答结束再问“今日星期几” | 接收完整一段，只有 BotBuddy 给出业务答复，检查首字和尾音 |
| 唤醒后先保持安静 | 原厂应答本身不产生 `VOICE_UTTERANCE` |
| 已确认大脑板处于休眠时，在运控板观察唤醒和问答 | 记录板卡状态、`VOICE_WINDOW_OPEN`、`VOICE_UTTERANCE` 和实际听到的回复。若唤醒时大脑板也醒来，单独记录，不能据此证明其一直休眠 |
| 问句中短暂停顿 | 若原厂送出相隔不足 400 毫秒的多段，日志应有一次 `VOICE_UTTERANCE`，段数与输入相符 |
| 在同一位置分别用正常音量和较轻的声音问同一道题，再留一段只有环境声的时间 | 若有 `VOICE_UTTERANCE`，对照整句 RMS、最大帧 RMS、达到 200 的帧数和实际回答。没有这一行时先查原厂分段和 `VOICE_VAD_DROP` |
| 请机器人用约 150 字介绍西湖，听完最后一句立即追问 | 回复超过 100 字时，对照 `TTS_PREFETCH`、上一段的 `MEDIA_FINISHED` 和下一段的 `TTS_PREFETCH_WAIT`。听段间停顿，检查只在最后一段播完后恢复接话 |
| 再请它讲长故事，在第一段中间喊“元仔元仔”，等“在呢”结束问“八加九等于几” | 旧故事停止，日志有 `VOICE_PLAYBACK_INTERRUPTED`，新问题只回答一次“十七”。旧故事不续播，不出现本轮失败提示 |
| 播报中只说普通话句子，不喊唤醒词 | 原回答继续播完，期间的普通说话不会单独送给模型 |
| 收音中再说唤醒词 | 废弃未提交的声音，只接收新应答之后的问题 |
| 开启定向，看到 `ready` 后甲唤醒，乙从另一侧插话，再由乙在 30 秒内唤醒 | 两次分别检查 `wake_deg` 和 `locked`，方向稳定时先过滤乙的插话，重新唤醒后过滤甲的插话。关闭开关重启后，两侧均可接话 |
| 机器人播完较长的回答，等 25 秒再问 | 仍可直接接话。期间门控保持 7，无须再唤醒 |
| 同一会话分别用普通话和粤语追问 | 保持启动时指定的输出方言，人工核对语义和发音 |
| 播报期间出现回声 | 不把播放内容当下一句 |
| 连续 30 秒没有 VAD，再说业务句 | 出现 `VOICE_VAD unsubscribed`，不处理业务句。再次唤醒出现 `VOICE_VAD subscribed`，全程未切换档位 |
| 问“四乘六”，听到“二十四”后重新唤醒，问“再加五呢” | 分别在 30 秒内和确认已退订 VAD 后各测一次，两次都应回答“二十九” |
| 在模拟设备上请求关灯，等到确认问题，重新唤醒后只说“确认” | 分别在超时前后验证，旧计划都不执行。重新说出完整指令后应重新核对目标并确认 |
| 请求一个只读技能，再模拟需确认的操作并取消 | 技能按原目录发现，取消后无写入。再次唤醒不能确认上一轮的操作 |
| 退出并用原厂唤醒词提问 | 检查门控恢复结果、原厂能否独立回答、进程号是否保持不变 |

对照测试使用相同的音量、网络、麦克风和观察时长。把实际请求数、门控转换和实测功耗分开记录。先征得现场人员同意，避免在日志里保存原始语音、密钥和设备标识。
