"""原厂语音使用 16 kHz 单声道 PCM16，同时校验已有的 24 kHz 提示音。"""
import io
import wave
from botbuddy.providers.errors import TtsError

MAX_BYTES = 8 * 1024 * 1024


def wav_16k(pcm):
    """给完整的 16 kHz 单声道 PCM16 加上 WAV 文件头，不重采样或落盘。"""
    if not pcm or len(pcm) % 2:
        raise ValueError('16 kHz 音频须为非空 PCM16。')
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        audio.writeframes(pcm)
    return output.getvalue()


def prompt_pcm(data):
    """限制提示音大小和时长，返回文件头声明的采样率和完整 PCM16 帧。"""
    if not 44 <= len(data) <= MAX_BYTES:
        raise TtsError('TTS 音频大小异常。')
    try:
        with wave.open(io.BytesIO(data), 'rb') as audio:
            rate, count = audio.getframerate(), audio.getnframes()
            if rate not in (16000, 24000) or (audio.getnchannels(), audio.getsampwidth()) != (1, 2):
                raise TtsError('TTS 音频须为 16 或 24 kHz 单声道 PCM16 WAV。')
            if not 0 < count <= rate * 60:
                raise TtsError('TTS 提示音时长异常。')
            pcm = audio.readframes(count)
            if len(pcm) != count * 2:
                raise TtsError('TTS 音频不完整。')
            return rate, pcm
    except (wave.Error, EOFError):
        raise TtsError('TTS 返回的文件不是有效 WAV。') from None


def validate_wav(data):
    """按实际采样率计算已校验提示音的秒数。"""
    rate, pcm = prompt_pcm(data)
    return len(pcm) / (rate * 2)
