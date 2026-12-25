# 安装与使用

### 准备环境

机器人运行环境需要系统 Python 3.10+、ROS 2 和目标设备已安装的原厂消息包。框架读取 `/robot/data/info/series` 识别 T1/Q1；SoC 0 统一称为运控板，SoC 1 称为大脑板。未知型号明确拒绝启动，不覆盖原厂消息包。

**请先在安装终端运行 `cat /robot/data/info/soc_index`。** 输出 `0` 表示已登录运控板。输出 `1` 时请改为登录运控板，在那里安装和配置。安装命令始终写入当前板。大脑板执行 `botbuddy start` 会直接提示切换板卡，不接管门控。开发机仍可打包和运行离线模拟。

### 语音门控和百炼连接

本分支的 T1 和 Q1 都需要 `SetVoiceCutoff`、`KwsResult`、`TtsResult` 和 `VadResult`。请先核对[机载接口、全局规则和恢复方法](voice-cutoff.md)。模型服务只需配置北京地域的百炼 Host 和 Key。Host 支持 `dashscope.aliyuncs.com` 或控制台提供的 `WorkspaceId.cn-beijing.maas.aliyuncs.com`。向导在本地校验参数格式，模型权限和额度需要通过实际请求核实。

### 播报依赖与旧缓存

原厂播放器直接读取 16 kHz 单声道 PCM16 WAV。BotBuddy 的安装、启动和播报均无需 FFmpeg。使用天气屏幕或视频等独立技能时，请另外检查技能说明，保留这些功能需要的媒体组件。

升级后会使用新的[语音缓存](audio-flow.md#从回复文字到听见回答)。已有配置和已安装技能保持原样。首次合成一条提示语可能产生百炼费用，无须先清空运行目录。

### 安装框架

将 `feat/voice-cutoff-omni` 分支源码复制到机器人，在包含 `main.py` 的 BotBuddy 目录执行以下命令。使用 RPK 时，请确认它由本分支构建。

```bash
source ./scripts/install.sh
```

如果已经拿到 RPK，可以用 ZIP 工具解压，再运行同一个安装脚本。将 `<版本>` 替换为所下载包的版本号：

```bash
unzip "botbuddy-<版本>.rpk" -d ./botbuddy-release
cd botbuddy-release

source ./scripts/install.sh
```

运控板运行原厂语音服务和 BotBuddy，收音、可选测向和播放都在本机完成。请确保运控板能访问百炼。语音流程无需大脑板转发音频。大脑板休眠时的实际表现可按[真机验收表](voice-cutoff.md#真机验收)核对。若某个技能单独依赖大脑板的服务，请按该技能文档核对可用性。

程序默认安装到当前用户的 `~/.botbuddy`。安装器准备依赖和命令入口，首次创建日志目录可能需要管理员权限。安装器不会探测另一块板、转发安装包或自动搬迁私人配置。要换板时，请先结束原板会话，确认恢复全开，再在新板安装和配置。两块板不能同时运行语音会话。更新时在实际安装板上执行，见[更新框架与技能](upgrades.md)。

向导显示所在板的运行环境后，依次完成三个步骤。

1. **模型服务**。填写北京地域百炼的 API Host 和 API Key，已有连接可以跳过。
2. **交互语言与音色**。先选首选输入和固定回复语言，再选播报音色。首次直接回车使用普通话和龙安灵心。跳过模型服务时也能单独调整语言或音色。指定 `botbuddy onboard --lang yue` 会跳过语言菜单，直接展示粤语音色。
3. **安装与配置技能**。方向键移动，空格多选，回车确认后依次进入所选技能的向导。选择 `None` 或保持全不选可跳过，已有技能保持原样。`None` 不能与具体技能同时选择。之后可运行 `botbuddy onboard` 补装或继续配置。

向导只读取本机身份，不登录其他板，也不读写用户的 SSH 密钥和连接配置。用电脑登录机器人或通过 Git 安装私有技能仍可使用 SSH。

安装和向导都不写语音门控。向导中断后可在运控板执行 `botbuddy onboard` 继续。执行 `botbuddy start` 时才会检查本机服务并申请接管语音。

**第三步没有弹出技能列表时**，先看 `botbuddy skill list`。向导从随包技能和本机安装记录里列出可选项，排除已隔离的条目。纯框架包首次安装通常没有候选项，向导会直接跳过多选。此时可以先聊天，也可以[单独安装技能](skill-management.md)。安装后用 `botbuddy skill catalog` 核对模型可发现的目录，再启动新会话。

想先安装、稍后配置，可以使用：

```bash
source ./scripts/install.sh --no-onboard
botbuddy onboard
```

### 启动与退出

```bash
botbuddy start
```

命令在当前终端前台运行。看到 `VOICE_WAITING_FOR_NATIVE_LISTENING startup` 后，先说原厂唤醒词，听完应答立即问“七加八等于几”。这一步不需要安装技能。请同时核对是否听到“十五”和是否可以接着追问。按 **Ctrl+C** 退出。

启动时先检查技能兼容性，以及遗留的进程、播放和资源记录。单个技能的元数据、协议、入口或私有配置异常时，只隔离该技能，日志和 `skill list` 显示原因；安装向导仍可配置其他健康技能。遗留资源未确认释放时，相应语音能力继续隔离，不能用忽略坏包来绕过资源核验。

首次配置默认普通话，之后按保存的语言和音色回答。`botbuddy start --lang yue` 临时指定粤语。[定向收音](audio-flow.md#定向收音-beta)默认关闭，仅通过[配置文件](configuration.md#门控和交互语言)设置。运行期间门控保持 7。唤醒后开始订阅 VAD，每个有效整句和每次播报结束后[重新计时 30 秒](audio-flow.md#30-秒从哪里算)，超时即退订。执行普通技能和播报期间在本地丢弃新分段。长任务结束后若已经超时，需要重新唤醒。点歌台的动作联动由技能配置控制，开启后可能产生身体运动，使用前请阅读 `BotSkills` 仓库中的 `diangetai/README.md`。

退出时 BotBuddy 请求原厂全开和空规则。查看日志 `VOICE_CUTOFF mask=63`，再用原厂唤醒词确认能正常对话。未确认恢复时，按[门控恢复步骤](voice-cutoff.md)排查。若有早期版本留下的 Agent 恢复记录，先用原版本恢复，再启动本分支。

对话模型、TTS 或点歌取流发生明确的连接失败、DNS 故障或超时时，播放原厂 `check_internet` 网络提示音。音频随包提供，不依赖云端合成、已有缓存或原厂资源的安装路径；持续故障时 60 秒内最多播报一次，并停止本轮后续云端调用。密钥、权限、配额和歌曲资源拒绝仍按各自错误处理。无法确认扬声器已释放时不抢占播放；唤醒职责保持由原厂 Agent 管理。资源来源及格式见 [提示音说明](../resource/voice/README.md)。

T1 和 Q1 统一使用当前固件的 `/robot/software/interface/aimdk_msgs`，同时选择它的 Python 消息包、C 类型支持库和 ament 路径；不以 housekeeper 私有旧消息包覆盖它。标准接口包缺失或不完整时启动失败，不回退到 housekeeper/app_proxy 副本。独立 Python 入口和已安装命令都加载 ROS 基础环境及标准包自身环境钩子；更改动态库路径后重新启动 Python，避免只修改 sys.path。

新开终端后，如果找不到命令，可加载：

```bash
source ~/.botbuddy/bin/env.sh
```

安装后的 `botbuddy` 入口会按 T1/Q1 自动加载对应的原厂 ROS 环境，新终端无需再次手动加载。请在运控板（SoC 0）运行 `botbuddy start`。

[返回文档导航](README.md) · [返回项目首页](../README.md)
