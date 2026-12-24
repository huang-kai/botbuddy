"""根据模型系列选择百炼语音协议，组装适用于提示音合成的请求。"""
import re

MODEL_ID = r'(?=.{1,200}\Z)[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?'
VOICE_ID = r'(?=.{1,200}\Z)[A-Za-z0-9][A-Za-z0-9._-]*(?: [A-Za-z0-9][A-Za-z0-9._-]*)*'
MULTIMODAL = '/api/v1/services/aigc/multimodal-generation/generation'
SYNTHESIZER = '/api/v1/services/audio/tts/SpeechSynthesizer'


def speech_protocol(role, model):
    """按 API 系列与输入类型分派，稳定版、日期快照使用相同协议。"""
    tokens = model.lower().split('-')
    if set(tokens) & {'file', 'filetrans', 'batch', '8k', 'translate', 'translation', 'timestamp'}:
        return None
    qwen = re.fullmatch(r'qwen[\d.]*', tokens[0]) is not None
    audio = tokens[:2] == ['qwen', 'audio']
    if role == 'asr':
        if qwen and 'asr' in tokens:
            if audio and ('message' in tokens or 'streaming' in tokens):
                return 'inference-ws'
            if 'realtime' in tokens and not audio:
                return 'qwen-ws'
            if 'realtime' not in tokens:
                return 'multimodal' if audio else 'chat'
        if 'realtime' in tokens and (tokens[:2] == ['fun', 'asr'] or tokens[0] == 'paraformer'):
            return 'inference-ws'
    elif role == 'tts':
        if tokens[0] == 'cosyvoice' or (audio and 'tts' in tokens):
            return 'synthesizer'
        if qwen and 'tts' in tokens:
            return 'qwen-ws' if 'realtime' in tokens else 'multimodal'
    return None


def accepts_speech(role, model, capabilities):
    """核对模型支持的语音能力是否匹配本地已实现的协议。"""
    protocol = speech_protocol(role, model)
    if not protocol:
        return False
    if role == 'asr':
        expected = 'Realtime-ASR' if protocol.endswith('-ws') else 'ASR'
    else:
        if protocol == 'synthesizer':
            # 两类模型同时提供同步 HTTP 与流式合成。
            return bool({'TTS', 'Realtime-Text-to-Speech'}.intersection(capabilities))
        expected = 'Realtime-Text-to-Speech' if protocol.endswith('-ws') else 'TTS'
    return expected in capabilities


def tts_request(model, voice, text, language_hint='zh'):
    """根据合成协议生成请求体，仅在指定时添加语言提示。"""
    if speech_protocol('tts', model) == 'multimodal':
        return MULTIMODAL, {'model': model, 'input': {'text': text, 'voice': voice,
                                                     'language_type': 'Chinese'}}
    options = {'text': text, 'voice': voice, 'format': 'wav', 'sample_rate': 24000}
    if language_hint:
        options['language_hints'] = [language_hint]
    return SYNTHESIZER, {'model': model, 'input': options}
