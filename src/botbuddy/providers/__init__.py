"""按已注册 provider 分发模型调用；配置不能指定任意 Python 模块。"""
from importlib import import_module
from botbuddy.config.storage import SetupError

PROVIDERS = {'qianwen': 'botbuddy.providers.qianwen'}


def get_provider(name):
    """仅加载宿主注册过的模型服务实现。"""
    if name not in PROVIDERS:
        raise SetupError('未安装模型 provider：' + name)
    return import_module(PROVIDERS[name])


def synthesize_wav(text, config=None):
    """委托所选合成服务生成 WAV。"""
    from botbuddy.config.models import load_model
    config = load_model('tts') if config is None else config
    return get_provider(config['provider']).synthesize_wav(text, config)


def chat(messages, tools, config=None):
    """向对话模型发送消息及本轮可用的工具。"""
    from botbuddy.config.models import load_model
    config = load_model('llm') if config is None else config
    provider = get_provider(config['provider'])
    if not callable(getattr(provider, 'chat', None)):
        raise SetupError('当前 LLM provider 尚未接入工具调用。')
    return provider.chat(messages, tools, config)
