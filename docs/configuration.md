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
| 交互语言、语音缓存、文本模型、日志设置 | `~/.botbuddy/cfg/config.yaml` |
| 模型服务的 API Host、API Key、云端目录快照 | `~/.botbuddy/cfg/providers.yaml` |
| 某个技能的业务设置 | `~/.botbuddy/cfg/skills/<name>/config.yaml`，也可运行 `skill configure` |

## 门控和交互语言

语音门控默认开启，默认使用普通话。要固定粤语，运行 `botbuddy onboard --lang yue`（已有凭据可跳过模型配置），或在已有 `cfg/config.yaml` 的 `voice` 节增加一行。保留同级其他字段，避免重复写两个 `voice`。

```yaml
voice:
  dialect: yue
```

`botbuddy start --lang zh` 临时改用普通话。输入仍允许混说，模型优先按普通话理解，回复固定用普通话。可选值见[门控说明](voice-cutoff.md)。门控会话固定使用 `qwen3.8-omni-flash` 和 `qwen-audio-3.1-tts-flash`，只读 `providers.yaml` 中 `qianwen` 的 `api_host` 与 `api_key`。不要求填写 ASR，也不使用旧模型目录快照。向导保存前校验连接参数格式，不调用云端。`botbuddy simulate --text` 仍使用原来的文本模型。

`--lang` 优先级高于 `voice.dialect`。配置中不写 `dialect` 时使用 `zh`。空值或不支持的语言值会阻止启动。

## 百炼连接示例

```yaml
# cfg/providers.yaml
qianwen:
  api_host: dashscope.aliyuncs.com
  api_key: "填写自己的 API Key"
```

已有配置中的 `asr`、`llm`、`tts` 字段及服务目录快照可保留。语音启动不依赖这些字段。`botbuddy simulate --text` 读取 `llm.model`，模板使用 `qianwen:qwen-plus`。如果保留了 `providers.yaml` 的 `models.llm` 目录，文本模型还需列在该目录里。

手工修改后，重新启动语音会话生效。`*.example.yaml` 是公开模板，日常使用修改实际配置文件即可。真实 API Key 和登录数据不要提交到代码仓库或放进发布包。

[返回文档导航](README.md) · [返回项目首页](../README.md)
