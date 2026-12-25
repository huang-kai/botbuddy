# 项目结构

从一条日志定位代码时，先区分三处目录。**框架源码**在 `src/botbuddy/`，**独立技能源码**通常在相邻的 BotSkills 仓库，**运行时配置和数据**在运控板的安装目录。单独修改开发机上的技能源码，不会更新机器人已安装的副本。

## 从入口跟进一次语音请求

启动顺序是 [main.py](../main.py) → [命令分发](../src/botbuddy/cli/commands.py) → [语音主循环](../src/botbuddy/voice/session.py)。`botbuddy start` 构建本机技能目录，读取本次语言和测向开关，再进入 `serve`。`install` 和 `onboard` 有各自的入口，均不接管门控。

| 想看的行为 | 从哪个文件读起 | 重点看什么 |
| --- | --- | --- |
| 本机运行条件 | [device.py](../src/botbuddy/integrations/primebot/device.py)、[native_sdk.py](../src/botbuddy/integrations/primebot/native_sdk.py)、[robot_audio.py](../src/botbuddy/integrations/primebot/robot_audio.py) | 机型与板号、机载消息包来源、音频锁、播放和停止服务 |
| 唤醒与接话 | [voice_cutoff.py](../src/botbuddy/integrations/primebot/voice_cutoff.py) | `CutoffVoiceInput` 管门控、VAD 订阅、分段、接话期限和旧事件失效 |
| 定向收音 | [direction_process.py](../src/botbuddy/integrations/primebot/direction_process.py)、[voice_direction.py](../src/botbuddy/integrations/primebot/voice_direction.py) | 前者在本机计算通道时差，后者按最新唤醒筛选分段，默认关闭 |
| 录音交给模型 | [audio_format.py](../src/botbuddy/voice/audio_format.py)、[llm.py](../src/botbuddy/providers/qianwen/llm.py)、[planner.py](../src/botbuddy/core/planner.py) | `pcm_levels` 计算整句和分帧 RMS，`wav_16k` 给 PCM 加文件头，`audio_message` 组装请求，`plan_audio` 处理控制、问答与任务 |
| 校验和执行 | [slots.py](../src/botbuddy/skills/slots.py)、[grounding.py](../src/botbuddy/core/grounding.py)、[engine.py](../src/botbuddy/core/engine.py) | 约束只作用于已声明的动作。确认、预检和执行由宿主统一处理 |
| 生成回复语音 | [phrasing.py](../src/botbuddy/voice/phrasing.py)、[protocols.py](../src/botbuddy/providers/qianwen/protocols.py)、[tts.py](../src/botbuddy/providers/qianwen/tts.py)、[speech_cache.py](../src/botbuddy/voice/speech_cache.py) | 按自然停顿切分，逐段查缓存或合成 16 kHz 音频，校验返回音频，另可读取随包提示音 |
| 调度长回复 | [playback.py](../src/botbuddy/voice/playback.py) | `SpeechPlayback` 检查会话编号，本段开播后预合成下一段，打断后丢弃剩余音频 |
| 在本机播报 | [audio.py](../src/botbuddy/voice/audio.py)、[native_media.py](../src/botbuddy/integrations/primebot/native_media.py) | `AudioOutput` 串行播放并复用节点，`NativeMedia` 核对本段开播、结束和停止反馈，只停止自己的 `trace_id` |
| 其他程序请求播报 | [sdk_bridge.py](../src/botbuddy/integrations/primebot/sdk_bridge.py) | `PlayTts` 接收文字，服务回调先答复是否受理，主循环再走同一条合成和播放路径 |

## 技能是怎样接进来的

| 环节 | 框架入口 | 技能作者维护的内容 |
| --- | --- | --- |
| 发现、安装和配置 | [manager.py](../src/botbuddy/skills/manager.py)、[metadata.py](../src/botbuddy/skills/metadata.py)、[registry.py](../src/botbuddy/skills/registry.py) | `SKILL.md`、`cfg/pkg.yaml` 和技能自己的配置向导 |
| 将动作映射到命令 | [adapters.py](../src/botbuddy/skills/adapters.py) | `botbuddy.cli` 中的参数、命令、资源和按需声明的预检、状态与恢复入口 |
| 普通话单项操作 | [slots.py](../src/botbuddy/skills/slots.py) | 技能包内可选的 `cfg/slots.yaml`，详见[普通话意图和槽位](mandarin-slots.md) |
| 运行与收尾 | [runtime.py](../src/botbuddy/skills/runtime.py)、[processes.py](../src/botbuddy/skills/processes.py) | 实际业务程序、结果、子进程与设备资源的释放，详见[运行协议](skill-protocol.md) |

## 源码、安装包与本机文件

- [安装脚本](../scripts/install.sh)和[安装器](../src/botbuddy/tools/install.py)在当前板准备程序和依赖。[向导](../src/botbuddy/cli/onboarding.py)依次处理模型连接、语言与音色、可选技能。[打包工具](../src/botbuddy/tools/build_release.py)按选择组合框架与技能。[更新器](../src/botbuddy/tools/update.py)负责已安装版本的升级与恢复。
- 仓库 `cfg/` 提供[公开模板](../cfg/config.example.yaml)，`resource/voice/` 提供[音色清单](../resource/voice/qwen-audio-3.1-tts-flash.yaml)和[断网提示音](../resource/voice/README.md)。框架包也包含 `docs/`。发布清单见 [release.json](../release.json)。
- 安装后默认在 `~/.botbuddy/` 下管理 `skills/<name>/`、`cfg/skills/<name>/`、`data/<name>/` 和 `runtime/tts-cache/`。分别存放技能代码、私有配置、业务数据和宿主语音缓存。路径和覆盖方法见[配置说明](configuration.md)。

## 在开发机复核

在框架源码根目录安装项目依赖后运行以下命令。测试使用模拟设备与模型响应，无需启动机器人或填写百炼 Key。

```bash
# 唤醒和超时、测向、音频校验、缓存与本机播放
PYTHONPATH=src:tests python3 -m unittest test_voice_cutoff test_voice_direction test_tts test_audio_playback

# 语音规划、意图与槽位、对话和任务交接
PYTHONPATH=src:tests python3 -m unittest test_voice_planning test_voice_slots test_voice

# 查看本次安装能否发现技能
python3 main.py skill list
python3 main.py skill catalog
```

完整回归入口为 [scripts/test.sh](../scripts/test.sh)。测试目录只在源码中使用。真机验证请按[验收表](voice-cutoff.md#真机验收)另外检查唤醒、扬声器和控制板休眠时的表现。

[返回文档导航](README.md) · [返回项目首页](../README.md)
