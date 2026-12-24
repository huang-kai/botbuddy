"""组装百炼语音和文本模型配置，并将各类请求分派到对应协议实现。"""
import re
from functools import lru_cache
from .protocols import MULTIMODAL, SYNTHESIZER, speech_protocol
from botbuddy.config.storage import SetupError

# 对应 3.1 Flash 的音色表。普通话和英语省略提示，保加利亚语使用专用音色。
LANGUAGES = {
    'zh': ('普通话', None), 'yue': ('粤语', 'zh-yue'), 'sh': ('上海话', 'zh-sh'),
    'ne': ('东北话', 'zh-ne'), 'cq': ('重庆话', 'zh-cq'), 'sx': ('陕西话', 'zh-sx'),
    'yn': ('云南话', 'zh-yn'), 'nb': ('宁波话', 'zh-nb'), 'gs': ('甘肃话', 'zh-gs'),
    'en': ('英语', None), 'ja': ('日语', 'ja'), 'ko': ('韩语', 'ko'),
    'fr': ('法语', 'fr'), 'de': ('德语', 'de'), 'es': ('西班牙语', 'es'),
    'ar': ('阿拉伯语', 'ar'), 'bg': ('保加利亚语', 'other'),
    'ru': ('俄语', 'ru'), 'th': ('泰语', 'th'),
}
VOICES = {
    'en': 'David_v3.1', 'ar': 'qwen-audio-3.1-tts-flash-naseem_ar',
    'bg': 'qwen-audio-3.1-tts-flash-zora_bg', 'es': 'qwen-audio-3.1-tts-flash-albor_es',
    'ru': 'qwen-audio-3.1-tts-flash-veter_ru', 'th': 'qwen-audio-3.1-tts-flash-sailom_th',
}


def voice_models(settings, dialect):
    """语音直传只使用支持 WAV 和工具调用的模型，合成使用同一业务空间。"""
    from .llm import OMNI_MODEL
    if not isinstance(settings, dict):
        raise SetupError('千问配置须为键值对象。')
    if not isinstance(dialect, str) or dialect not in LANGUAGES:
        raise SetupError('不支持的语言或方言，可选 ' + '、'.join(LANGUAGES))
    name, hint = LANGUAGES[dialect]
    llm = build_config('llm', OMNI_MODEL, settings)
    tts = build_config('tts', 'qwen-audio-3.1-tts-flash', settings,
                       {'tts_voice': VOICES.get(dialect, 'longanlingxin_v3.1')})
    return dict(llm, dialect=name, language=dialect), dict(tts, language_hint=hint)


@lru_cache(maxsize=1)
def _legacy_voice():
    """为旧配置读取随包模板中的默认音色。"""
    from botbuddy.config.storage import application_directory, read_config
    return read_config(application_directory() / 'cfg/config.example.yaml', private=False)['tts']['tts_voice']


def build_config(role, model, settings, options=None):
    """核对北京地域域名、凭据和模型协议，生成单个角色的请求配置。"""
    host = settings.get('api_host', '')
    key = settings.get('api_key', '')
    if not isinstance(host, str):
        raise SetupError('API Host 必须是域名文本。')
    host = host.strip().lower().removeprefix('https://').rstrip('/')
    if host != 'dashscope.aliyuncs.com' and not re.fullmatch(r'[a-zA-Z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com', host):
        raise SetupError('千问支持北京地域：dashscope.aliyuncs.com 或业务空间域名；只填域名。')
    if not isinstance(key, str) or not key or any(c.isspace() for c in key):
        raise SetupError('千问 API Key 不能为空或包含空白，请配置 providers.yaml。')
    endpoint = '/compatible-mode/v1/chat/completions'
    result = {'provider': 'qianwen', 'role': role, 'api_host': host, 'api_key': key, 'model': model}
    if role == 'tts':
        endpoint = MULTIMODAL if speech_protocol(role, model) == 'multimodal' else SYNTHESIZER
        voice = (options or {}).get('tts_voice')
        # 旧版无目录配置沿用随安装保存的默认值；新向导始终保存用户选择的完整 ID。
        if 'models' not in settings:
            if voice is None:
                voice = _legacy_voice()
            if model in ('qwen-audio-3.0-tts-plus', 'qwen-audio-3.1-tts-plus'):
                original = _legacy_voice()
                if voice in (original, original + '_v3.1'):
                    voice = original + '_v3.1' if '-3.1-' in model else original
        if not isinstance(voice, str) or not voice.strip():
            raise SetupError('千问 TTS 音色不能为空。')
        result['voice'] = voice
    result['endpoint'] = 'https://' + host + endpoint
    return result


def configure(ui, previous):
    """在向导中收集百炼地址和密钥，允许复用已有连接。"""
    old_host = previous.get('api_host', 'dashscope.aliyuncs.com')
    host = ui.ask('千问北京地域 API Host', old_host).strip().lower().removeprefix('https://').rstrip('/')
    same_host = isinstance(old_host, str) and host == old_host.strip().lower().removeprefix('https://').rstrip('/')
    key = ui.ask('千问 API Key', previous.get('api_key', '') if same_host else '', secret=True)
    return {'api_host': host, 'api_key': key}


def recognize(*args, **kwargs):
    """将独立语音识别请求交给兼容的 ASR 实现。"""
    from .asr import recognize as call
    return call(*args, **kwargs)


def transcribe_wav(*args, **kwargs):
    """供独立转写工具处理 WAV，门控会话不经过此入口。"""
    from .asr import transcribe_wav as call
    return call(*args, **kwargs)


def synthesize_wav(*args, **kwargs):
    """将提示语交给合成模块，返回已校验的 WAV。"""
    from .tts import synthesize_wav as call
    return call(*args, **kwargs)


def complete(*args, **kwargs):
    """按 JSON 输出约定请求模型，供需要结构化结果的调用方使用。"""
    from .llm import complete as call
    return call(*args, **kwargs)


def chat(*args, **kwargs):
    """传递消息和本轮可用工具，返回模型答复或工具调用。"""
    from .llm import chat as call
    return call(*args, **kwargs)


def check_connection(role, config):
    """按指定角色发起一次真实请求，检查模型能否完成对应任务。"""
    if role == 'asr':
        from pathlib import Path
        sample = Path(__file__).resolve().parents[4] / 'resource/voice/connection-check.wav'
        if not transcribe_wav(sample.read_bytes(), config):
            from botbuddy.providers.errors import AsrError
            raise AsrError('ASR 未返回示例语音的识别文字。')
    elif role == 'llm':
        tool = {'type': 'function', 'function': {'name': 'connection_check', 'description': '验证连接',
                'parameters': {'type': 'object', 'properties': {}}}}
        reply = chat([{'role': 'user', 'content': '请调用 connection_check 工具验证连接。'}], [tool], config)
        if not any(call.get('function', {}).get('name') == 'connection_check' for call in reply.get('tool_calls', [])):
            raise SetupError('LLM 没有返回工具调用，请选择支持工具调用的模型。')
    else:
        synthesize_wav('连接成功。', config)


def list_models(settings):
    """读取当前业务空间可供选择的模型目录。"""
    from .catalog import list_models as call
    return call(settings)


def configure_voice(ui, model, current='', settings=None):
    """为独立模型配置向导提供音色选择。"""
    from .voices import configure_voice as call
    return call(ui, model, current, settings)
