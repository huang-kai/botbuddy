"""根据模型系列选择百炼语音协议，组装适用于提示音合成的请求。"""
import re

MODEL_ID = r'(?=.{1,200}\Z)[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?'
VOICE_ID = r'(?=.{1,200}\Z)[A-Za-z0-9][A-Za-z0-9._-]*(?: [A-Za-z0-9][A-Za-z0-9._-]*)*'
MULTIMODAL = '/api/v1/services/aigc/multimodal-generation/generation'
SYNTHESIZER = '/api/v1/services/audio/tts/SpeechSynthesizer'


def tts_protocol(model):
    """按模型名称选择合成协议，日期快照沿用同一协议。"""
    tokens = model.lower().split('-')
    if set(tokens) & {'file', 'batch', 'translate', 'translation', 'timestamp'}:
        return None
    if tokens[0] == 'cosyvoice' or (tokens[:2] == ['qwen', 'audio'] and 'tts' in tokens):
        return 'synthesizer'
    if re.fullmatch(r'qwen[\d.]*', tokens[0]) and 'tts' in tokens:
        return 'qwen-ws' if 'realtime' in tokens else 'multimodal'
    return None


def accepts_tts(model, capabilities):
    """检查模型声明的能力是否与本地合成协议匹配。"""
    protocol = tts_protocol(model)
    if not protocol:
        return False
    if protocol == 'synthesizer':
        return bool({'TTS', 'Realtime-Text-to-Speech'}.intersection(capabilities))
    expected = 'Realtime-Text-to-Speech' if protocol.endswith('-ws') else 'TTS'
    return expected in capabilities


def tts_request(model, voice, text, language_hint='zh'):
    """根据合成协议生成请求体，仅在指定时添加语言提示。"""
    if tts_protocol(model) == 'multimodal':
        return MULTIMODAL, {'model': model, 'input': {'text': text, 'voice': voice,
                                                     'language_type': 'Chinese'}}
    options = {'text': text, 'voice': voice, 'format': 'wav', 'sample_rate': 16000}
    if language_hint:
        options['language_hints'] = [language_hint]
    return SYNTHESIZER, {'model': model, 'input': options}
