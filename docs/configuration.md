# 配置与文件位置

默认安装目录如下。技能、配置和登录数据会在安装或配置后生成。

```text
~/.botbuddy/
├── main.py                  程序入口
├── README.md                使用说明
├── docs/                    分类使用说明与协议文档
├── CHANGELOG.md             版本更新记录
├── release.json             当前框架版本及配套技能兼容清单
├── LICENSE                  MIT 开源协议
├── requirements.txt         框架 Python 依赖
├── bin/                     botbuddy 命令和终端环境脚本
├── src/botbuddy/            框架代码
├── cfg/
│   ├── config.yaml          语言、播报音色、模型、运行目录和日志设置
│   ├── providers.yaml       模型服务的 Host、Key 和云端目录快照
│   ├── skills.yaml          技能安装和启停记录
│   ├── *.example.yaml       公开配置模板
│   └── skills/<name>/       每个技能的业务配置
├── skills/<name>/           每个技能的代码、资源和依赖
├── data/<name>/             每个技能的私有数据，例如 QQ 登录态
├── runtime/                 会话锁与恢复记录
│   └── tts-cache/           仅缓存合成的播报 WAV
├── resource/                静态资源及可选的随包技能
├── _deps/                   框架需要额外安装的 Python 依赖
└── scripts/                 安装和开发脚本
```

日志默认保存在 `/var/log/botbuddy/botbuddy.log`。需要自定义安装位置时，使用 `source ./scripts/install.sh --home /你的安装目录`，下文的默认路径也应相应替换。

日常配置主要修改这三个位置：

| 想修改什么 | 文件 |
| --- | --- |
| 交互语言、分语言音色、定向收音、语音缓存、文本模型、日志设置 | `~/.botbuddy/cfg/config.yaml` |
| 模型服务的 API Host、API Key、云端目录快照 | `~/.botbuddy/cfg/providers.yaml` |
| 某个技能的业务设置 | `~/.botbuddy/cfg/skills/<name>/config.yaml`，也可运行 `botbuddy skill configure <name>` |

## 门控和交互语言

`botbuddy start` 在运控板上读取本机的 `voice` 和百炼连接配置。语音会话使用 `qwen3.8-omni-flash` 理解录音，使用 `qwen-audio-3.1-tts-flash` 合成 16 kHz WAV。顶层的 `tts.model` 用于独立合成等入口，修改它不会切换对话音色。语音缓存只接受 16 kHz 单声道 PCM16 WAV。旧缓存按需重建，详见[回复和播放流程](audio-flow.md#从回复文字到听见回答)。

`botbuddy start` 在启动检查通过后接管语音门控。第一次运行 `botbuddy onboard` 时，第二步默认选中普通话和龙安灵心。以后可以跳过模型服务配置，选择“修改交互语言或音色”，无需重填密钥。

例如，使用 `botbuddy onboard --lang yue` 选许南川播报粤语，配置文件里会有下面的设置。手工编辑时把字段合并到现有的 `voice` 下。

```yaml
voice:
  dialect: yue
  directional_listening: false
  tts_voices:
    yue: xunanchuan_v3.1
```

- `voice.dialect` 决定首选输入语言和固定回复语言。未设置时使用普通话（`zh`），支持混说。
- `voice.directional_listening` 仅在配置文件中设置。缺省或 `false` 时关闭[定向收音 Beta](audio-flow.md#定向收音-beta)。设为 `true` 时，机器人根据声音到达各麦克风的时间差，尽量保留最近一次唤醒者这一侧的提问，过滤测得来自另一侧的语音。待机时门控保持 7，BotBuddy 退订 VAD。开启定向后，独立的阵列测向仍会占用 CPU，可能增加功耗。填布尔值，不加引号，重新启动生效。向导修改语言或音色时会保留手动设置。
- `voice.tts_voices` 只保存手动更改的音色，键为[语言代码](voice-cutoff.md)，值为对应的[系统音色 ID](../resource/voice/qwen-audio-3.1-tts-flash.yaml)。在菜单选回“默认”就会清除该语言的覆盖值。填写了不兼容的 ID 时，启动会提示重新选择。
- `botbuddy start --lang zh` 仅本次切换到普通话，使用普通话自己的音色。下一次直接启动仍用粤语和许南川。`botbuddy tts warmup` 也使用已保存的语言和对应音色。

向导只在本地校验百炼地址、密钥格式与音色，不请求云端试听。

## 播报缓存与运行目录

- `voice.speech_cache_entries` 默认是 `128`，单位为条。写入新文件后按最近使用时间淘汰旧文件。缓存键包含提供方、模型、接口、音色、合成语言提示、格式版本及文案。换音色或升级格式后，第一次用到同一句话可能再次产生合成费用。
- 默认目录是 `~/.botbuddy/runtime/tts-cache/`。手动运行 `botbuddy tts warmup` 可以用已保存的语言和音色预生成常用提示语，不接管门控或播放音频。[随包断网提示音](../resource/voice/README.md)独立存放，无须预热。
- `BOTBUDDY_HOME` 指定安装数据目录。`BOTBUDDY_RUNTIME` 可覆盖 `runtime.directory`，相对路径以数据目录为基准。`BOTBUDDY_LOG_DIR` 可覆盖 `logging.directory`。切换目录前先退出会话，避免运行记录分散到不同路径。

## 百炼连接示例

```yaml
# cfg/providers.yaml
qianwen:
  api_host: dashscope.aliyuncs.com
  api_key: "填写自己的 API Key"
```

顶层 `tts` 配置供独立合成工具使用。门控会话使用上面的 `voice` 设置。`botbuddy simulate --text` 读取 `llm.model`，模板使用 `qianwen:qwen-plus`。如果保留了 `providers.yaml` 的 `models.llm` 目录，文本模型还需列在该目录里。

手工修改后，重新启动语音会话生效。`*.example.yaml` 是公开模板，日常使用修改实际配置文件即可。真实 API Key 和登录数据不要提交到代码仓库或放进发布包。

[返回文档导航](README.md) · [返回项目首页](../README.md)
