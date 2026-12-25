"""缓存已校验的提示语 WAV；命中时无需云端合成或下载。"""
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile

from botbuddy.voice.audio_format import MAX_BYTES, validate_wav
from botbuddy.voice.prompts import PROMPTS
from botbuddy.providers import synthesize_wav
from botbuddy.core.timing import measure
from botbuddy.config.storage import application_directory, load_app_config

logger = logging.getLogger(__name__)

# 保持已有缓存键稳定，采样率始终以文件头为准，升级无需再次付费合成。
CACHE_TAG = 'pcm16-24k-v1'
IDENTITY = 'custom-synthesizer-' + CACHE_TAG
DEFAULTS = load_app_config()['voice']
COMMON_PROMPTS = {
    'exit': '语音助手已退出。',
    'cancel': '已取消，请重新告诉我你的要求。',
    'next': '接下来，你还想让我帮你做些什么呢？',
    'ask': '请告诉我你想做什么。',
    'error': '本轮未能完整完成，执行结果请以实际状态为准。请重新告诉我你的要求。',
}
CANTONESE_PROMPTS = {
    'exit': '语音助手退出咗喇。',
    'cancel': '取消咗喇，你想我做啲咩？',
    'next': '仲想我帮你做啲咩？',
    'ask': '你想我做啲咩？',
    'error': '今次未完成，请核对实际情况，再讲一次你嘅要求。',
}
NETWORK_ERROR_PROMPT = '网络连接出现了问题，请重新连接网络。'


def prompts_for(dialect):
    """按语言代码选择常用会话短句，未单列的中文方言共用中文文案。"""
    return CANTONESE_PROMPTS if dialect == 'yue' else PROMPTS.get(dialect, COMMON_PROMPTS)


class SpeechCache:
    """按合成配置和文案区分本地提示音，避免语言或音色切换后串用缓存。"""
    def __init__(self, directory, synthesize=None, identity=None, limit=DEFAULTS['speech_cache_entries'], *, config=None):
        """建立缓存目录，用模型、音色、语言提示和输出格式确定缓存身份。"""
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        if synthesize is None:
            from botbuddy.config.models import load_model
            if config is None:
                config = load_model('tts')
            synthesize = lambda text: synthesize_wav(text, config)
            fields = [config['provider'], config['model'], config['endpoint'], config.get('voice'), CACHE_TAG]
            if config.get('language_hint'):
                fields.append(config['language_hint'])
            identity = json.dumps(fields)
        self.synthesize, self.identity, self.limit = synthesize, identity or IDENTITY, limit

    def prepare(self, text):
        """优先返回离线提示或已校验的缓存，缺失时合成并原子写入，淘汰最久未用的音频。"""
        if not isinstance(text, str) or not text.strip() or len(text) > 100:
            raise ValueError('提示语须为 1 至 100 字')
        if text == NETWORK_ERROR_PROMPT:
            # 随安装包提供，不受缓存淘汰或云端合成是否可用的影响。
            path = application_directory() / 'resource/voice/network-error.wav'
            validate_wav(path.read_bytes())
            logger.info('TTS_CACHE bundled_network_prompt')
            return path
        key = hashlib.sha256((self.identity + '\0' + text).encode()).hexdigest()
        path = self.directory / (key + '.wav')
        with measure('TTS缓存准备'):
            if path.is_file():
                try:
                    if path.stat().st_size > MAX_BYTES:
                        raise ValueError('缓存文件过大')
                    validate_wav(path.read_bytes())
                except Exception:
                    # 无效音频只影响这一条缓存，不能播放损坏文件。
                    path.unlink(missing_ok=True)
                else:
                    path.touch()
                    logger.info('TTS_CACHE hit')
                    return path
            logger.info('TTS_CACHE miss')
            data = self.synthesize(text)
            validate_wav(data)
            fd, name = tempfile.mkstemp(dir=self.directory, suffix='.tmp')
            try:
                with os.fdopen(fd, 'wb') as output:
                    output.write(data)
                os.replace(name, path)
            finally:
                Path(name).unlink(missing_ok=True)
            entries = sorted(self.directory.glob('*.wav'), key=lambda p: p.stat().st_mtime)
            for old in entries[:max(0, len(entries) - self.limit)]:
                if old != path:
                    old.unlink(missing_ok=True)
            return path
