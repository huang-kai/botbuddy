# 文档目录

- [BotBuddy / BotSkills 更名迁移](name-migration.md)：旧命令、数据目录、配置和安装兼容。

新用户从[项目首页](../README.md)完成快速部署，再按需要阅读：

| 分类 | 文档 | 内容 |
| --- | --- | --- |
| 设计 | [架构设计](architecture.md) | 从唤醒到执行的流程图、平台和技能分工、代码排查入口 |
| 语音 | [原厂门控与 WAV 直传](voice-cutoff.md) | T1 / Q1 接口、百炼方言能力和真机验收 |
| 语音 | [普通话意图和槽位 Beta](mandarin-slots.md) | 从关客厅灯到执行的时序图、接入步骤、追问和实测 |
| 设计 | [音频流程](audio-flow.md) | 唤醒词、VAD、30 秒计时、独占技能交还和异常恢复 |
| 代码 | [项目结构](project-structure.md) | 代码模块与仓库目录职责 |
| 使用 | [安装部署](installation.md) | 环境、单板与双板、SSH、向导、启动退出 |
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

建议阅读顺序：使用者阅读首页 → 安装部署 → 命令与配置；技能作者阅读架构 → 安装向导协议 → 技能运行协议 → 打包发布。音频接管和机器人问题先阅读音频流程。

文档描述当前源码；标为“后续方案”的内容尚未实现。发行版本和验收范围见 [CHANGELOG](../CHANGELOG.md)。
