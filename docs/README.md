# 文档目录

第一次安装请先看[百炼权限与运控板准备](../README.md#安装前准备)，再看[安装向导](installation.md)。开发者可以从以下三个问题开始。

- **程序跑在哪里？** [架构总览](architecture.md#一句话经过哪些模块)区分运控板、百炼和技能子进程。[项目结构](project-structure.md)把每段流程对应到实现和测试。
- **为什么唤醒后有时接不上话？** 先看[订阅时序](voice-cutoff.md#为什么启动时只写一次门控)，再看[两种播报结束信号](audio-flow.md#两种播报结束信号)和[30 秒计时示例](audio-flow.md#30-秒从哪里算)。
- **普通话动作能否少问一次模型？** 看[规划路径](architecture.md#模型怎样选择技能)和[关客厅灯的时序](mandarin-slots.md#从关客厅灯到听见结果)。添加槽位后，技能注册、确认和执行仍沿用原协议。

| 分类 | 文档 | 内容 |
| --- | --- | --- |
| 设计 | [架构设计](architecture.md) | 运控板和云端分工、规划路径、执行与故障定位 |
| 语音 | [原厂门控与 WAV 直传](voice-cutoff.md) | T1 / Q1 接口、百炼方言能力和真机验收 |
| 语音 | [普通话意图和槽位 Beta](mandarin-slots.md) | 从关客厅灯到执行的时序图、接入步骤、追问和实测 |
| 设计 | [音频流程](audio-flow.md) | 唤醒词、VAD、30 秒计时、16 kHz 直放、独占交还与恢复 |
| 代码 | [项目结构](project-structure.md) | 源码入口、安装文件与开发机验证命令 |
| 使用 | [安装部署](installation.md) | 运控板检查、安装、向导、启动退出 |
| 使用 | [命令参考](commands.md) | 子命令与参数 |
| 使用 | [配置说明](configuration.md) | 模型、环境变量、配置与日志路径 |
| 使用 | [技能管理](skill-management.md) | 安装、替换、配置、启用、禁用、删除 |
| 开发 | [技能运行协议](skill-protocol.md) | SKILL.md、CLI、task/exclusive、进程生命周期和资源 |
| 开发 | [BotBuddy 多语言支持](multilingual-voice.md) | 粤语、外语、混合输入与固定输出 |
| 验证 | [三种语言的语音实测](voice-eval.md) | 合成语音直传百炼，分别检查意图、Skill、参数和控制短句 |
| 验证 | [语音规划优化对照](voice-planning.md) | 同批 39 条 WAV 的规划耗时、连接次数、参数和误触发检查 |
| 开发 | [安装向导协议](installation-protocol.md) | botbuddy.version、configure、路径和退出码 |
| 维护 | [升级与兼容](upgrades.md) | 独立升级、失败恢复、坏包与不兼容技能隔离 |
| 维护 | [打包发布](packaging.md) | 组合包、独立包、随包清单、正式发行要求 |
| 维护 | [发布验收记录](release-validation.md) | 按记录中的版本和日期查看自动化、安装验证及实机验收范围 |
| 贡献 | [贡献指南](contributing.md) | 开发环境、测试、PR、日志与许可 |

开发新技能时，从[安装向导协议](installation-protocol.md)和[技能运行协议](skill-protocol.md)开始，最后按[打包说明](packaging.md)验证交付物。实测文章和验收记录保留当时版本、样本与测试条件。当前行为以本分支的架构、命令和配置说明为准。
