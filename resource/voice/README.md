# 网络故障提示音

`network-error.wav` 使用 Q1 原厂 `check_internet.wav`，来源为本次连接设备的 `/robot/software/aimrt_agent/bin/cfg/q1/audio/check_internet.wav`。原文件为 16 kHz 单声道 PCM16 WAV，时长约 3.275 秒，SHA-256：

```text
de163ff8a047a2350aa1a01b840ad310cd9f8f2ead9a95e4d8ac58979293d377
```

随包文件由仓库原有的 24 kHz 提示音一次性转换为 16 kHz 单声道 PCM16 WAV，含 52,396 帧。T1 和 Q1 都从本地直接播放随包文件。运行时无需访问上述原厂路径、安装 FFmpeg 或转换音频。

当前随包文件的 SHA-256 为 `4fcd73b09cf9e57ac0f863f9a040d3a95b7410b75ed22adc576a04f52cc4e810`。

代码中的 `NETWORK_ERROR_PROMPT` 用于选择该资源，不代表原厂录音的逐字文案。故障时无需云端 TTS 或重新下载音频。
