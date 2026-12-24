"""原厂 VAD 输入 16 kHz，提示音输出 24 kHz，均为单声道 PCM16。"""
import io
import wave
from botbuddy.providers.errors import TtsError

MAX_BYTES = 8 * 1024 * 1024


def vad_wav(pcm):
    """给完整的 16 kHz 单声道 PCM16 加上 WAV 文件头，不重采样或落盘。"""
    if not pcm or len(pcm) % 2:
        raise ValueError('VAD 音频须为非空 PCM16。')
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        audio.writeframes(pcm)
    return output.getvalue()


def validate_wav(data):
    """核对提示音的大小、格式、帧数和实际数据长度，返回可播放秒数。"""
    if not 44 <= len(data) <= MAX_BYTES:
        raise TtsError('TTS 音频大小异常。')
    try:
        with wave.open(io.BytesIO(data), 'rb') as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 24000):
                raise TtsError('TTS 音频不是 24kHz 单声道 PCM16 WAV。')
            if not 0 < audio.getnframes() <= 24000 * 60:
                raise TtsError('TTS 提示音时长异常。')
            if len(audio.readframes(audio.getnframes())) != audio.getnframes() * 2:
                raise TtsError('TTS 音频不完整。')
            return audio.getnframes() / 24000
    except (wave.Error, EOFError):
        raise TtsError('TTS 返回的文件不是有效 WAV。') from None
