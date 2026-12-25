"""封装 VAD 录音并校验提示音，原厂播放器只接收 16 kHz 单声道 PCM16 WAV。"""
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


def validate_wav(data, *, rates=(16000,)):
    """校验文件头、时长和实际帧数，返回秒数。独立导出工具可指定其他采样率。"""
    if not 44 <= len(data) <= MAX_BYTES:
        raise TtsError('TTS 音频大小异常。')
    try:
        with wave.open(io.BytesIO(data), 'rb') as audio:
            rate, count = audio.getframerate(), audio.getnframes()
            if rate not in rates or (audio.getnchannels(), audio.getsampwidth()) != (1, 2):
                accepted = ' 或 '.join(f'{value // 1000} kHz' for value in rates)
                raise TtsError(f'TTS 音频须为 {accepted} 单声道 PCM16 WAV。')
            if not 0 < count <= rate * 60:
                raise TtsError('TTS 提示音时长异常。')
            if len(audio.readframes(count)) != count * 2:
                raise TtsError('TTS 音频不完整。')
            return count / rate
    except (wave.Error, EOFError):
        raise TtsError('TTS 返回的文件不是有效 WAV。') from None
