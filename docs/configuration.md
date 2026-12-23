# 配置与文件位置

从 PrimeBuddy 升级请先阅读[更名迁移说明](name-migration.md)，继续沿用原安装目录和配置。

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
├── src/botbuddy/           框架代码
├── cfg/
│   ├── config.yaml          模型选择、运行目录和日志设置
│   ├── providers.yaml       模型服务的 Host、Key 和云端目录快照
│   ├── skills.yaml          技能安装和启停记录
│   ├── *.example.yaml       公开配置模板
│   └── skills/<name>/       每个技能的业务配置
├── skills/<name>/           每个技能的代码、资源和依赖
├── data/<name>/             每个技能的私有数据，例如 QQ 登录态
├── runtime/                 会话锁、恢复记录和语音缓存
├── resource/                静态资源及可选的随包技能
├── _deps/                   框架需要额外安装的 Python 依赖
└── scripts/                 安装和开发脚本
```

日志默认保存在 `/var/log/botbuddy/botbuddy.log`。需要自定义安装位置时，使用 `source ./scripts/install.sh --home /你的安装目录`，下文的默认路径也应相应替换。

日常配置主要修改这三个位置：

| 想修改什么 | 文件 |
| --- | --- |
| 当前使用的模型、TTS 音色、日志设置 | `~/.botbuddy/cfg/config.yaml` |
| 模型服务的 API Host、API Key、云端目录快照 | `~/.botbuddy/cfg/providers.yaml` |
| 某个技能的业务设置 | `~/.botbuddy/cfg/skills/<name>/config.yaml`，也可运行 `skill configure` |

## 门控和方言

使用本分支的 `botbuddy onboard --lang yue` 并完成模型服务配置，或在已有 `cfg/config.yaml` 的 `voice` 节增加一行。保留同级其他字段，避免重复写两个 `voice`。

```yaml
voice:
  dialect: yue
```

`botbuddy start --lang zh` 只覆盖本次输出，输入可使用多种方言。可选值见[门控说明](voice-cutoff.md)。门控会话固定使用 `qwen3.8-omni-flash` 和 `qwen-audio-3.1-tts-flash`，只读 `providers.yaml` 中 `qianwen` 的 `api_host` 与 `api_key`。不要求填写 ASR，也不使用旧模型目录快照。向导保存前校验连接参数格式，不调用云端。`botbuddy simulate --text` 仍使用原来的文本模型。

删除 `dialect` 键并省略 `--lang` 才会回到旧入口。不要用空值代替删除，错误的方言值会阻止启动。

## 旧入口和文本模型

原有的三个模型使用 `provider:model` 表示，例如：

```yaml
# cfg/config.yaml 中的模型部分
asr:
  model: "qianwen:qwen3-asr-flash"
llm:
  model: "qianwen:qwen-plus"
tts:
  model: "qianwen:qwen-audio-3.0-tts-plus"
  tts_voice: longanlingxin
```

对应的服务连接信息放在 `providers.yaml`：

```yaml
qianwen:
  api_host: dashscope.aliyuncs.com
  api_key: "填写自己的 API Key"
  models:
    asr: [qwen3-asr-flash]
    llm: [qwen-plus]
    tts: [qwen-audio-3.0-tts-plus]
```

`models` 是上次配置成功时查询到的云端目录快照（上例仅演示结构），用于运行时校验所选模型所属能力。安装向导不使用这份快照生成菜单：每次先选择 provider、填写 Host/Key，再查询最新目录生成 ASR、LLM、TTS 选项；没有固定候选或本地回退。公开 provider 模板只包含连接字段。增加新的 provider 还需要在 `providers/` 中实现目录查询和调用适配；云端出现新模型不代表当前调用协议已经适配。

向导根据所选 TTS 的官方音色清单列出系统音色，保留带空格的完整 ID。系统音色来自阿里云公开文档。Qwen-Audio 和 CosyVoice 的“查看我的复刻 / 设计音色”使用当前业务空间的 Key，列出与该模型匹配且已就绪的账号音色。只有同模型的旧音色会预选。更换模型后重新选择，或手动填写已有音色 ID，再验证并保存。

手工修改后，重新启动语音会话生效。`*.example.yaml` 是公开模板，日常使用修改实际配置文件即可。真实 API Key 和登录数据不要提交到代码仓库或放进发布包。

[返回文档导航](README.md) · [返回项目首页](../README.md)
