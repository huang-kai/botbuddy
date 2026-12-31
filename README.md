# BotBuddy

BotBuddy 是运行在启元 T1 / Q1 **运控板（SoC 0）** 上的语音技能平台。原厂 Agent 负责唤醒和分句，百炼 Omni 直接听整句 WAV。BotBuddy 校验并调度技能，使用原厂播放器播报回答。技能负责自己的业务、配置向导和资源清理。

[架构总览](docs/architecture.md#一句话经过哪些模块) · [收音与接话](docs/audio-flow.md#从启动到退出) · [技能如何执行](docs/architecture.md#skill-如何注册执行和交还语音) · [源码与测试入口](docs/project-structure.md)

**没有安装技能也能直接聊天。** 找不到匹配的技能时，模型会回答能回答的部分。需要查询实时数据或控制设备时，它会说明当前的能力限制。详见[缺少技能时的处理流程](docs/architecture.md#没有合适的技能时机器人怎么回答)。

| 技能 | 功能 |
| --- | --- |
| 易来灯控 `yeelight` | 按房间、灯名或全屋开关灯。配套声明齐全时可用普通话意图和槽位 Beta |
| 点歌台 `diangetai` | QQ 音乐登录、搜歌与播放，可配置动作、表情和灯光联动 |
| 成语接龙 `chengyu-chain` | 现有版本依赖原来的收音方式，暂不支持本分支 |

常用技能由独立的 `BotSkills` 仓库维护。向导默认不选技能，有候选项时按空格多选，回车进入各自的向导。**纯框架包首次安装时若没有候选项，第三步会直接跳过。** 随包技能以安装包内 [release.json](release.json) 的 `bundled_skills` 为准，后续也可[单独安装和管理](docs/skill-management.md)。本机版本用 `botbuddy --version` 查看，版本变化见[更新记录](CHANGELOG.md)。

## 安装前准备

**T1 和 Q1 的语音会话只在运控板（SoC 0）运行。** 登录后先执行 `cat /robot/data/info/soc_index`，输出 `0` 再安装。若为 `1`，请切换到运控板。运控板需要系统 Python 3.10+、原厂 ROS 2、设备随附的消息包及访问百炼的网络。收音和播放都在本机完成，无需大脑板转发音频。详见[安装部署](docs/installation.md)。


### 准备阿里云百炼 API Key 和模型权限

本分支仅支持百炼的**华北2（北京）**地域。语音会话固定使用以下两个模型，**同一个 API Key 必须有权调用两者**。

| 在百炼中搜索的模型 ID | BotBuddy 用它做什么 |
| --- | --- |
| `qwen3.8-omni-flash` | [理解整句 WAV](https://help.aliyun.com/zh/model-studio/qwen-omni)，生成回复或调用技能 |
| `qwen-audio-3.1-tts-flash` | [将回复合成为语音](https://help.aliyun.com/zh/model-studio/non-realtime-tts-user-guide)，使用向导中选定的音色，直接请求 16 kHz 单声道 WAV |

1. **开通服务。** 登录[百炼控制台](https://bailian.console.aliyun.com/)，切到华北2（北京），按提示开通模型服务。实际调用可能产生费用，请确认账户状态和可用额度。
2. **检查业务空间。** 在[业务空间管理](https://bailian.console.aliyun.com/cn-beijing/settings/workspace)选定空间。默认空间无需逐个授权。使用子业务空间时，请主账号或超级管理员在该空间的「模型列表」中搜索上面两个 ID，分别打开「模型调用」。无需开通训练或部署权限。详见[业务空间权限说明](https://help.aliyun.com/zh/model-studio/permission-management-overview)。
3. **获取密钥。** 在[北京地域 API Key 页面](https://bailian.console.aliyun.com/cn-beijing/model/settings/api-key)为**同一业务空间**创建或选用 Key。没有创建权限的 RAM 用户可请管理员代建。新建后立即保存完整 Key，勿提交到仓库或贴入日志。
4. **检查 Key 的访问范围。** 若限制了「访问模型范围」，勾选上面两个模型。找不到模型时，先核对 Key 归属的地域和业务空间，再回到第 2 步检查授权。若启用了 IP 白名单，需放行机器人所在网络的公网出口 IP。详见[API Key 权限说明](https://help.aliyun.com/zh/model-studio/get-api-key)。

安装向导第 1 步「模型服务」会询问两项信息。

| 向导字段 | 填写内容 |
| --- | --- |
| 千问北京地域 API Host | 建议复制该业务空间的 [API Host](https://help.aliyun.com/zh/model-studio/regions)，格式为 `<业务空间ID>.cn-beijing.maas.aliyuncs.com`。只填域名，不加 `/compatible-mode/v1`。向导也接受默认域名 `dashscope.aliyuncs.com` |
| 千问 API Key | 填入上一步保存的百炼 API Key。不要填写阿里云 AccessKey 或 Token Plan 专属 Key |

**向导只在本地检查格式并保存配置，不会查询云端模型列表或验证调用权限。** 音色列表随安装包提供。安装后可按[首次对话与排查](#首次对话与排查)验证。

## 在新版 T1 / Q1 上使用语音门控

默认使用普通话。普通对话中门控保持 `7`，BotBuddy 按需订阅原厂的语音分段（VAD）。

1. **唤醒**。启动后只等唤醒和原厂应答通知。听到唤醒词时立即订阅 VAD，等“在呢”说完就可以提问。
2. **对话**。保留原厂预录音，合并间隔不足 400 毫秒的分段。整句不足 200 毫秒或所有采样都为零时直接丢弃，其余录音封装成 WAV 送给模型。长回复[按自然停顿分段](docs/audio-flow.md#从回复文字到听见回答)，播当前段时提前准备下一段，听完即可直接追问。
3. **打断**。BotBuddy 还在说话时，再喊一次“元仔元仔”。等它答完“在呢”，就可以问新问题。旧回答的剩余部分不会续播。普通说话和环境声不会直接打断。技能自己的音乐播放和独占游戏仍由技能控制。
4. **待机**。有效整句结束或回答播完都会重新计时。连续 30 秒没有有效语音就退订 VAD，等下次唤醒。被本地丢弃的录音不延长接话时间。退出程序时请求恢复原厂全开 `63`。

**小声说话也能提问。** [RMS 200](docs/voice-cutoff.md#怎样看音量观测值) 只用于观察音量。听懂轻声提问时正常回答，灯控指令缺少目标时会追问。模型把背景声或听不清的录音判为“无有效语音”时，机器人保持安静，[接话时间不变](docs/audio-flow.md#30-秒从哪里算)。

**重新唤醒后可以接着问。** 比如刚才问“四乘六”，听到“二十四”，一分钟后重新唤醒再问“再加五呢”，机器人还能接着算。BotBuddy 在本次运行中保留[最近三轮回答](docs/audio-flow.md#跨唤醒的对话记忆)，只有处理失败或退出程序才清空。不同人使用同一台机器人时会共享这段记忆。

待确认的操作只在当前收音窗口有效。超时、重新唤醒或改提新请求后，哪怕刚才已经问过“确认关闭客厅灯吗”，也需要重新说出完整指令。

**[普通话意图识别 Beta](docs/mandarin-slots.md)** 随技能的 `cfg/slots.yaml` 默认启用。易来灯控示例需要技能包在 `cfg/pkg.yaml` 的 `botbuddy` 下声明 CLI 适配。简单开关指令可以一轮规划，目标不清先追问。没有声明槽位的技能、其他语言和复杂请求沿用普通 Agent。

**先检查[机载接口和门控规则](docs/voice-cutoff.md)。** 门控设置会覆盖全局规则。退出时请求恢复原厂全开并清空规则。设备上若已有自定义规则，请先保留原始配置。

```bash
botbuddy onboard             # 配置百炼连接、交互语言与音色、技能
botbuddy start               # 使用已保存的语言，未设置时为普通话
botbuddy start --lang yue    # 退出上一场会话后，临时改用粤语
```

`--lang` 提示模型优先按所选语言听录音，允许混说，回复固定使用所选语言。粤语用 `yue`，阿拉伯语用 `ar`，保加利亚语用 `bg`。`start` 只改本次会话。要保存粤语，运行 `botbuddy onboard --lang yue`，已有连接可跳过模型配置。

在向导第二步选好语言后，就能**选择播报音色**。首次按回车使用默认音色。BotBuddy 会按语言分别记住你的选择。只有一种可用音色时，向导会显示名称并自动采用。详见[语言与音色](docs/multilingual-voice.md)。

[定向收音 Beta](docs/audio-flow.md#定向收音-beta) 默认关闭。需要过滤机器人另一侧的说话声时，手动将 `~/.botbuddy/cfg/config.yaml` 中的 `voice.directional_listening` 设为 `true`，重新启动 BotBuddy。开启后待机时也会占用额外的 CPU 资源，可能增加功耗。

BotBuddy 尽量听取唤醒者这一侧的提问，目标范围是从唤醒方向向左、向右各约 90°。测得声音来自另一侧时过滤，测不准时保留语音。实际边界受房间反射和麦克风布局影响。换到另一侧后，重新说一次唤醒词就能更新方向，不用等 30 秒。

设备缺少门控接口时会停止启动。详见[语言选择与技能兼容性](docs/voice-cutoff.md)和[三种语言的实测记录](docs/voice-eval.md)。

## 快速部署

发行提供两种安装包：`botbuddy-<版本>.rpk` 是含随包技能的完整包，`botbuddy-<版本>-core.rpk` 是不附带技能的纯平台包。两者安装步骤相同；将 `<版本>` 替换为所下载包的版本号，详见[打包与产物说明](docs/packaging.md)。

完成[安装前准备](#安装前准备)后，任选一种方式部署。

### 通过 PrimeConsole 部署

在 PrimeConsole 中导入 RPK 并点击「部署到机器人」，等待安装结果显示通过。PrimeConsole将包解压到 `/home/user/lumina/packages/botbuddy`，根目录直接包含 `main.py`、`cfg/pkg.yaml` 和 `scripts/install.sh`。

部署通过后，还需要通过 SSH 执行 Buddy 的安装脚本，准备依赖、注册命令并完成配置：

```bash
ssh run@<运控板IP>
cat /robot/data/info/soc_index  # 应输出 0
cd /home/user/lumina/packages/botbuddy
source ./scripts/install.sh
```

这一步与从源码或解压 RPK 安装相同，只是安装源目录不同。Console 的包目录用于存放部署文件；Buddy 默认实际安装到当前用户的 `~/.botbuddy`，例如 `run` 用户的 `/home/run/.botbuddy`。仅在 Console 部署新包，不会自动更新这份已有安装。

首次安装会自动进入向导，显示本机身份，然后配置模型服务、语言与音色、可选技能。已有安装会保留配置、登录数据及技能启用状态，不自动重跑向导；需要重新配置或补装随包技能时，运行 `botbuddy onboard`。安装和启动都在当前板上完成。

```bash
botbuddy --version       # 确认已切换到新部署包的版本
botbuddy skill list      # 查看技能及配置状态
botbuddy start           # 启动语音会话
```

### 从源码或解压 RPK 安装

将 `feat/voice-cutoff-omni` 分支源码复制到机器人，在包含 `main.py` 的 BotBuddy 根目录执行以下命令。使用 RPK 时请先确认安装包由本分支构建。

```bash
source ./scripts/install.sh
```

源码安装不自动获取随包技能。若使用含技能的 Release 大包，解压后执行相同脚本；将下列文件名换为实际下载的版本：

```bash
unzip "botbuddy-<版本>.rpk" -d ./botbuddy-release
cd botbuddy-release
source ./scripts/install.sh
```

默认安装到当前板的 `~/.botbuddy`。向导依次配置模型服务、交互语言与音色、技能。每块板独立保存自己的配置。若旧版在大脑板运行，请先结束旧会话并确认恢复门控 `63`，再到运控板启动。原地升级会保留本机配置、凭据和已装技能。

## 开始使用

### 首次对话与排查

```bash
botbuddy skill list
botbuddy start
```

BotBuddy 启动后安静等待唤醒。说原厂唤醒词，再问“十七加六等于几？”听听机器人能否用所选音色回答“二十三”。这项测试无需安装技能。若日志出现 `TTS_CACHE hit`，说明本地已有这条音频。想验证云端合成权限，请换一道答案不同的题。若仍然听不到声音，核对[播放反馈](docs/audio-flow.md#从回复文字到听见回答)。按 `Ctrl+C` 退出，确认日志出现 `VOICE_CUTOFF mask=63`。

如果百炼调用失败，可按[官方错误码](https://help.aliyun.com/zh/model-studio/error-code)排查。更换 Host 或 Key 后，运行 `botbuddy onboard`，在第 1 步选择配置模型服务，再重新启动。

| 百炼返回 | 优先检查 |
| --- | --- |
| `401` / `InvalidApiKey` | Key 是否完整有效，是否与北京地域的 Host、业务空间匹配 |
| `403` / `AccessDenied` | 百炼服务是否开通，业务空间和 Key 是否都允许调用失败的那个模型，公网出口 IP 是否被限制 |
| `404` / `ModelNotFound` | 在北京地域按[完整模型 ID](#准备阿里云百炼-api-key-和模型权限)查找，确认 Host 没有带接口路径 |
| `Arrearage` | 账户是否欠费或余额不足 |

### 常用命令

```bash
botbuddy onboard                    # 继续配置或补装随包技能
botbuddy skill configure diangetai  # 重新配置技能
botbuddy skill disable diangetai    # 停用，保留配置与数据
botbuddy update --check             # 只检查更新
botbuddy update                     # 更新平台，保留兼容的技能版本
```

命令找不到时运行 `source ~/.botbuddy/bin/env.sh`。更多参数见[命令参考](docs/commands.md)；故障处理见[升级与恢复](docs/upgrades.md)。

## 文档导航

| 想了解什么 | 阅读文档 |
| --- | --- |
| 运控板、百炼和技能如何分工 | [架构设计](docs/architecture.md) |
| “关客厅灯”怎样识别目标、追问与确认 | [普通话意图和槽位 Beta](docs/mandarin-slots.md#从关客厅灯到听见结果) |
| 语音门控、WAV 直传、交互语言与验收 | [原厂门控与百炼](docs/voice-cutoff.md) |
| 唤醒、30 秒计时、播报和独占技能交接 | [音频流程与设计原因](docs/audio-flow.md) |
| 各模块源码、运行文件和离线验证命令 | [项目结构](docs/project-structure.md) |
| 运控板识别、安装位置、启动和退出 | [安装部署](docs/installation.md) |
| 命令与参数 | [命令参考](docs/commands.md) |
| 模型、环境变量、配置和日志路径 | [配置说明](docs/configuration.md) |
| 单独安装、配置、启停和移除技能 | [技能管理](docs/skill-management.md) |
| 开发技能、运行模式、进程与资源契约 | [技能运行协议](docs/skill-protocol.md) |
| 自定义安装向导、入口、返回值与版本 | [安装向导协议](docs/installation-protocol.md) |
| 平台升级、兼容性、失败恢复及不兼容方案 | [升级与兼容](docs/upgrades.md) |
| 大包、独立包、部署与 Release 产物 | [打包发布](docs/packaging.md) |
| 已记录版本的验证范围与遗留项 | [发布验收记录](docs/release-validation.md) |
| 开发环境、测试与提交规范 | [贡献指南](docs/contributing.md) |

完整阅读路径见 [docs 文档目录](docs/README.md)。

## 参与贡献

欢迎提交问题、修复和新技能。框架改动提交到本仓库，技能改动提交到 `BotSkills`。PR 请说明问题、行为变化和实际验证结果；日志中隐去密钥和账号信息。开发环境及测试命令见[贡献指南](docs/contributing.md)。

## 开源协议

BotBuddy 采用 [MIT 协议](LICENSE)。分发时保留版权及许可声明；独立技能与第三方依赖遵循各自协议。
