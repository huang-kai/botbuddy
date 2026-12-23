# botboddy 多语言支持

> 下文演示旧入口的分步转写和合成。新版 T1 / Q1 可用 `botbuddy start --lang yue` 直接把 WAV 交给模型，并固定用粤语回答。详见[门控配置与方言范围](voice-cutoff.md)。

用户对 T1 说“元仔元仔”，听到“我在”，接着说“唔該，幫我熄咗客廳啲燈”。这里有两次语音交互。第一次是机器人认出有人叫它，第二次才需要听懂粤语、找到客厅的灯，并用粤语告诉用户结果。做二次开发，可以先沿用机器上已经好用的唤醒词，把第二次交互做通。

## 从唤醒词到扬声器

![原厂 normal 与 BotBuddy only_voice 从唤醒到扬声器的两条语音链路](assets/multilingual-voice-flow.png)

<details>
<summary>复制架构图的 Mermaid 源码</summary>

```text
flowchart TB
    wake["麦克风 → 原厂 Agent 检测唤醒词"]
    listen["原厂应答、开放监听<br/>VAD 标出用户这句话的起止"]
    wake --> listen
    listen -->|normal| nativeAsr["原厂 ASR 转写"]
    listen -->|only_voice| buddyAsr["BotBuddy 拼句 → 百炼 ASR 转写"]
    nativeAsr --> nativeTask["原厂对话或任务"]
    buddyAsr --> buddyTask["BotBuddy 调用 LLM<br/>直接回答，或调用技能取得结果"]
    nativeTask --> nativeTts["原厂 TTS 合成"]
    buddyTask --> buddyTts["百炼 TTS 合成 WAV"]
    buddyTts --> media["原厂 PlayMediaFile 播放"]
    nativeTts --> nativePlay["原厂播报"]
    nativePlay --> speaker["机器人扬声器"]
    media --> speaker
    classDef factory fill:#edf3fa,stroke:#526c88,color:#152d45
    classDef buddy fill:#e8f5ee,stroke:#337553,color:#143b27
    class wake,listen,nativeAsr,nativeTask,nativeTts,nativePlay,media,speaker factory
    class buddyAsr,buddyTask,buddyTts buddy
```

</details>

唤醒词检测只判断有没有人叫机器人。原厂应答后，语音活动检测（VAD）给接下来的音频标出开始、持续和结束。语音识别（ASR）才把这段声音写成文字。对话模型（LLM）据此回答问题，或调用技能办事。到了输出端，语音合成（TTS）负责把回复文字读成音频，播放器再把声音送到扬声器。

## `only_voice` 从哪里接手

做点歌台时，我们试过直接订阅原厂识别结果。点歌台拿到了歌名，原厂 Agent 也同时回答，有时还先唱了起来。在当时测试的设备上，切成 `only_asr` 仍然会碰到抢答。BotBuddy 因此把接入点前移了一步，直接拿原厂分好段的音频。[当时的测试与模式切换过程](audio-flow.md)

- **收音。** BotBuddy 从 `/aima/agent/interaction_state` 看原厂是否开放监听，从 `/agent/process_audio_output` 取 `stream_id=0` 的音频。它按 `BEGIN / PROCESSING / END` 拼出一句 16 kHz、单声道、16 位的 WAV。原厂正在说“我在”时清掉半句，缺少起始帧也会丢弃。播放结束后同样可能出现 `LISTENING`，所以这个状态只能说明可以听用户说话。[收音实现](../src/botbuddy/integrations/primebot/native_voice.py)
- **理解和办事。** 完整的 WAV 交给 BotBuddy 配置的 ASR。闲聊时，LLM 直接给回复文字。用户要关灯时，BotBuddy 让模型读取技能说明、提出调用，由框架校验参数并执行，再按技能的实际结果组织播报。默认桥接还会在规划前将最终转写发布到 `/primebuddy/asr_result`，现场可以在这里核对机器人听到了什么。[会话主循环](../src/botbuddy/voice/session.py)
- **出声。** BotBuddy 用自己选的 TTS 模型和音色合成 24 kHz WAV，播放时转换为 16 kHz，交给原厂 `PlayMediaFile`。框架在 `/interaction/tts_status` 上按这次的 `trace_id` 跟踪播放。需要用户接话时，提示音播完才重新收音。[媒体播放实现](../src/botbuddy/integrations/primebot/native_media.py)

`botbuddy start` 会记录原模式，设置 `only_voice`，重启原厂 Agent 并读回确认。会话期间 Agent 一直负责唤醒和音频前端，正常退出时 BotBuddy 会恢复进入前的模式。因而换了阿拉伯语 ASR 以后，用户仍要用原厂支持的方式唤醒，“我在”也仍是原厂应答。如果交付要求连第一声都用当地语言，需要另外核对目标固件能否配置唤醒词和应答音。若要自行做唤醒词检测，得先拿到待机时可持续读取的音频，并能在命中后打开会话。[模式管理实现](../src/botbuddy/integrations/primebot/native_agent.py)

## 阿里云百炼支持哪些语种

截至 2026 年 12 月 2 日，百炼的短音频识别模型 `qwen-audio-3.1-asr-flash` 和合成模型 `qwen-audio-3.1-tts-flash` 均列出了这三种语言。BotBuddy 已经在本地收齐一句再送识别，开发时可以先用这两个同步 HTTP 接口。下面的参数只对应这两个具体模型。[ASR 语种清单](https://help.aliyun.com/zh/model-studio/asr-model) · [ASR HTTP 参数](https://help.aliyun.com/zh/model-studio/qwen-audio-asr-http-api) · [TTS HTTP 参数](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-http-api) · [系统音色与试听](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list)

| 用户说的语言 | 识别时填 `parameters.language_hints` | 合成时填 `input.language_hints` | 合成时填 `input.voice` |
| --- | --- | --- | --- |
| 粤语 | `["zh"]`，另设 `parameters.keep_dialect=true` 保留粤语原话 | `["zh-yue"]` | `longanlingxin_v3.1`（龙安灵心） |
| 阿拉伯语 | `["ar"]` | `["ar"]` | `qwen-audio-3.1-tts-flash-naseem_ar`（Naseem） |
| 保加利亚语 | `["bg"]` | `["other"]` | `qwen-audio-3.1-tts-flash-zora_bg`（Zora） |

粤语有个容易漏掉的细节。这个 ASR 默认会把方言整理成普通话书面语。要在转写里看到“熄燈”“唔該”这类原话，可以开 `keep_dialect`，机器人回复时也要生成粤语口语文字。保加利亚语则要留意音色，官方给它列了专用的 Zora。`other` 是这款 TTS 的语言提示，随意搭一个中文音色没有同样的保证。[方言转写参数](https://help.aliyun.com/zh/model-studio/qwen-audio-asr-http-api) · [模型与音色的对应关系](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list)

仓库配置示例里的 `qwen3-asr-flash` 是另一个模型。它的官方清单包含粤语、阿拉伯语，未列保加利亚语。当前 BotBuddy 的千问适配器使用北京地域。运行 `botbuddy onboard` 时，用对应业务空间的 Host 和 Key 选择账号可用的模型。表中给的是官方支持范围，向导的连接检查用的是固定样句。三种语言在目标机器人上的整轮对话仍待实测。[模型语种对照](https://help.aliyun.com/zh/model-studio/asr-model) · [BotBuddy 模型配置](configuration.md)

<details>
<summary>在开发机上试一次识别和合成（无需机器人）</summary>

请人录一句“Изгаси лампите в хола.”（关掉客厅的灯），存成 16 kHz 单声道 PCM16 短录音 `bg.wav`。把北京业务空间 ID 放进环境变量 `DASHSCOPE_WORKSPACE_ID`，对应的 API Key 放进 `DASHSCOPE_API_KEY`，在录音所在目录运行下面的示例。它会产生一次 ASR 和一次 TTS 调用，屏幕上打印识别原文，生成的 WAV 会把这句话读回来。

```bash
python3 - bg bg.wav <<'PY'
import base64
import json
import os
from pathlib import Path
import sys
from urllib.request import Request, urlopen

profiles = {
    "yue": ({"language_hints": ["zh"], "keep_dialect": True}, "zh-yue", "longanlingxin_v3.1"),
    "ar": ({"language_hints": ["ar"]}, "ar", "qwen-audio-3.1-tts-flash-naseem_ar"),
    "bg": ({"language_hints": ["bg"]}, "other", "qwen-audio-3.1-tts-flash-zora_bg"),
}
lang, recording = sys.argv[1:]
asr_options, tts_hint, voice = profiles[lang]
host = os.environ["DASHSCOPE_WORKSPACE_ID"] + ".cn-beijing.maas.aliyuncs.com"

def post(path, body):
    headers = {"Authorization": "Bearer " + os.environ["DASHSCOPE_API_KEY"],
               "Content-Type": "application/json"}
    req = Request("https://" + host + path, data=json.dumps(body).encode(), headers=headers)
    with urlopen(req, timeout=30) as response:
        return json.load(response)["output"]

uri = "data:audio/wav;base64," + base64.b64encode(Path(recording).read_bytes()).decode("ascii")
audio = {"type": "input_audio", "input_audio": {"data": uri}}
asr = post("/api/v1/services/aigc/multimodal-generation/generation", {
    "model": "qwen-audio-3.1-asr-flash",
    "input": {"messages": [{"role": "user", "content": [audio]}]},
    "parameters": {"format": "wav", "sample_rate": "16000", **asr_options},
})
text = asr["text"].strip()
if not text:
    raise SystemExit("没有识别到文字，请检查录音。")
print("识别原文", text)
tts = post("/api/v1/services/audio/tts/SpeechSynthesizer", {
    "model": "qwen-audio-3.1-tts-flash",
    "input": {"text": text, "voice": voice, "language_hints": [tts_hint],
              "format": "wav", "sample_rate": 24000},
})
if tts.get("finish_reason") != "stop":
    raise SystemExit("合成尚未完成。")
out = Path(recording).with_suffix(".echo.wav")
with urlopen(tts["audio"]["url"], timeout=30) as response:
    out.write_bytes(response.read())
print("试听文件", out)
PY
```

试听 `bg.echo.wav`。测粤语或阿拉伯语时，把第一行的两个参数换成 `yue yue.wav` 或 `ar ar.wav`。

</details>

## 在 BotBuddy 里怎么改

### 先让一台机器人稳定说一种语言

下面的代码路径以 BotBuddy 1.3.1 为准。这个版本可以选模型和音色，建议二开时再给会话加一个 `voice.locale`，例如 `yue`、`ar` 或 `bg`。旧安装缺少这个字段时按原来的中文配置处理。一次会话选定语言后，识别、模型回复、确认词和合成都从同一处取值。[配置解析](../src/botbuddy/config/models.py) · [千问配置构造](../src/botbuddy/providers/qianwen/__init__.py)

展厅若要接待多种语言的访客，最省事的是让用户在界面上选。需要自动判断时，可以先省略这款 ASR 的 `language_hints` 做自动识别。当前适配器只返回转写文字，还需要用第一句完整原话判断回复语言，拿不准就请用户选。像“OK”、数字、人名这样的短回答沿用本轮语言。

### 把语言传到实际请求

在 `asr.request_payload()` 里，Qwen-Audio 的 `parameters.language_hints` 固定为 `["zh"]`，Qwen3 的 `asr_options.language` 也固定为 `zh`。带热词时，Qwen-Audio 请求还会拼入一段中文业务说明。合成侧的 `tts_request()` 按协议写入 `["zh"]` 或 `Chinese`。先按上表改通 Qwen-Audio 的 HTTP 分支，让 `synthesize_wav()` 把本轮音色和语言一并传进去。若产品也开放实时模型，再处理 WebSocket 分支的会话参数。最直接的回归测试是检查最后发出的请求，尤其是保加利亚语输入的 `bg` 和输出的 `other`。[ASR 请求](../src/botbuddy/providers/qianwen/asr.py) · [合成入口](../src/botbuddy/providers/qianwen/tts.py)

解开 BotBuddy 1.3.1 的 RPK，在 `src/botbuddy/providers/qianwen/` 目录下可以找到组装 TTS 请求的 `protocols.py` 和处理实时会话的 `realtime.py`。

以后再加一种语言，先分别查识别模型和具体音色，拿一段录音做复读。如果现有 ASR 听得准，却没有合适的声音，可以单独接另一个 TTS 提供方。BotBuddy 运行时按角色分发请求，当前向导只注册了 `qianwen`，一次为三个角色选同一提供方。二开时要让向导能单独配置 TTS 的连接、模型和音色。新适配器的 `synthesize_wav()` 返回 24 kHz 单声道 PCM16 WAV 后，就可以复用现有播放器。[提供方入口](../src/botbuddy/providers/__init__.py) · [模型向导](../src/botbuddy/config/models.py) · [WAV 格式校验](../src/botbuddy/voice/audio_format.py)

### 让三种说法调用同一个技能

| 语言 | 用户原话 | 灯已确认关闭后，可以这样回答 |
| --- | --- | --- |
| 粤语 | 幫我熄咗客廳啲燈。 | 客廳啲燈熄咗喇。 |
| 阿拉伯语 | أطفئ أضواء غرفة المعيشة. | أضواء غرفة المعيشة مطفأة الآن. |
| 保加利亚语 | Изгаси лампите в хола. | Лампите в хола са изгасени. |

把转写原文和本轮回复语言交给规划器，让 LLM 用目标语言追问或回答。假设技能查到的真实房间名是“客厅”，三个请求都应得到下面这项任务。房间名按设备清单填，`skill`、`action` 和参数名按现有协议填。给这个房间配置当地叫法，候选不唯一时用用户的语言问清楚。[规划器与工具协议](../src/botbuddy/core/planner.py) · [易来灯控参数](../cfg/skill-adapters.example.yaml)

```json
{
  "id": "lights", "skill": "yeelight", "action": "set_power", "after": [],
  "args": {"power": false, "scope": "room", "room": "客厅", "device": ""}
}
```

灯控会拿用户原话复核目标，这一步也要能认出当地叫法。需要追问时，框架用 `confirmation_answer()` 判断用户是否同意。目前确认、取消和退出助手都有中文词表。给每种语言补上肯定、否定和退出的常用说法，例如等待确认时收到“唔好”“لا”“не”就取消。听不清时再问一次。规划器里检查“已经打开”等动作承诺的规则也按中文编写，要覆盖新增语言，确保只有设备状态核实后才播报上表的答复。[确认处理](../src/botbuddy/core/grounding.py) · [会话分支](../src/botbuddy/voice/session.py) · [规划器](../src/botbuddy/core/planner.py)

### 把框架和技能自己说的话也换掉

开场、追问、取消和错误提示由框架直接播。执行灯控时，执行器还会先说“好的”再读动作描述，结束后直接读技能返回的 `message`。只改 LLM 的提示词，这几句仍会冒出中文。可以给固定话术加上消息编号，按会话语言取文案。给断网提示随包放一份当地语言的 WAV，现场断网时也说得出来。成语接龙这类独占技能会自己收音、识别和播报，需要单独接收会话语言并声明自己支持哪些语言。[执行器](../src/botbuddy/core/engine.py) · [会话话术](../src/botbuddy/voice/session.py) · [独占技能协议](skill-protocol.md)

同一串“120”用三种语言读出来并不一样。提示音缓存已经区分提供方、模型、地址、音色、音频格式和文本，二开时再把实际使用的语言提示放进缓存键。长回复目前每 90 个字符切一段，容易切在阿拉伯语或保加利亚语单词中间。可以先按句末标点和词间空格切分，再检查每次合成不超过 100 个字符。[提示音缓存](../src/botbuddy/voice/speech_cache.py) · [分段播放](../src/botbuddy/voice/session.py)

## 怎么验收

1. **先听录音。** 每种语言找母语使用者录一句关灯、一句取消、一句带地名或数字的话。用上面的开发机示例逐句检查转写，试听合成。粤语看口语词有没有被改写，阿拉伯语用部署地区的口音录，保加利亚语让当地人听重音和数词。
2. **再看技能参数。** 配好支持工具调用的 LLM 和易来灯控测试清单后，执行 `botbuddy simulate --text 'Изгаси лампите в хола.'`，在 `PLAN` 中检查房间、开关值和操作范围。模拟会调用 LLM。另用会话测试覆盖“目标有两个 → 追问 → 用户说不”的分支，断言技能执行次数为零。[模拟命令](commands.md)
3. **最后上机器人。** 在已部署二开版本的测试机运行 `botbuddy start`，另开一个已加载 ROS 环境的终端执行 `ros2 topic echo /primebuddy/asr_result --once`。用原厂词唤醒，等应答结束，再说目标语言。依次核对最终转写、技能真实结果、同一 `trace_id` 的播放反馈，并由现场人员确认实际听到的语言。再接着说一句，确认播完之后能继续听。按 `Ctrl+C` 退出后，检查原厂模式恢复。[现场操作与日志位置](audio-flow.md)
