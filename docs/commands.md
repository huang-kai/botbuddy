# 命令参考

语音会话只在 T1 或 Q1 的运控板上启动。请在安装 Buddy 的同一块板上管理技能和配置。`botbuddy --help` 和各子命令 `--help` 可查看当前版本参数。

| 命令 | 参数 | 用途 |
| --- | --- | --- |
| `botbuddy --version` | 无 | 显示平台版本 |
| `botbuddy onboard` | 可选 `--lang yue` | 依次配置模型服务、交互语言与音色、技能。指定语言会跳过语言菜单，直接显示对应音色 |
| `botbuddy start` | 可选 `--lang yue` | 默认使用语音门控，`--lang` 临时指定首选输入语言和固定回复语言。省略时读取 `voice.dialect`，缺省为普通话 |
| `botbuddy start` | `--sdk-bridge botbuddy\|native\|off` | 默认提供 `/botbuddy/PlayTts`。`native` 使用原厂服务名，冲突时停止启动。`off` 关闭桥接 |
| `botbuddy update` | `--check` | 只检查版本与兼容性，不安装 |
| `botbuddy update` | `--version 版本号` | 指定正式目标版本，不执行降级 |
| `botbuddy update` | `--recover` | 本地恢复未完成升级，不联网；与 --check 互斥 |
| `botbuddy skill list` | 无 | 已发现技能的版本、状态与目录 |
| `botbuddy skill catalog` | 无 | 可提供给模型的能力目录 JSON |
| `botbuddy skill install 来源` | `--ref Git引用`、`--no-configure`、`--replace` | 安装或替换技能；来源可为本地目录、RPK/ZIP、HTTPS 包或 Git 地址 |
| `botbuddy skill configure 名称` | 无 | 调用技能自己的向导 |
| `botbuddy skill enable 名称` | 无 | 检查兼容与就绪状态后启用 |
| `botbuddy skill disable 名称` | 无 | 停用并保留文件和数据 |
| `botbuddy simulate` | `--skills-dir 目录`，`--plan 文件` 或 `--text 文本` | 开发模拟；plan/text 互斥，文本可能调用云模型，不执行真实机器人动作 |
| `botbuddy tts warmup` | `--text 文本`，可重复 | 预生成提示音缓存，单条 1～100 字；可能调用云端，不播放或接管机器人 |

`--lang` 的全部取值与全局门控风险见[门控说明](voice-cutoff.md)。门控下的 SDK 桥接仅提供 `PlayTts`。`tts warmup` 使用已保存的语言和对应音色。

技能安装、替换与配置的完整例子见[技能管理](skill-management.md)。删除技能及数据保留策略也在那里说明；打包脚本不是上述运行时 CLI，见[打包发布](packaging.md)。

安装脚本支持 `source ./scripts/install.sh --no-onboard`，先完成安装，稍后用 `botbuddy onboard` 配置。启动后按 Ctrl+C 退出并检查 `VOICE_CUTOFF mask=63`。

[返回文档导航](README.md) · [返回项目首页](../README.md)
