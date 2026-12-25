"""管理百炼连接、交互语言和播报音色，以及独立文本与合成工具的模型配置。"""
import http.client
import re
import urllib.error

from botbuddy.config.storage import (SetupError, application_directory, config_path, load_app_config,
                                    read_config, write_app_config, write_config)
from botbuddy.providers import PROVIDERS, get_provider
from botbuddy.providers.qianwen.protocols import MODEL_ID
from botbuddy.providers.errors import TtsError

ROLES = ('llm', 'tts')


class ReselectTts(SetupError):
    """音色选择无法继续时，请旧配置向导返回模型选择步骤。"""
    pass


def provider_models(name, settings=None):
    """读取上次查询的目录快照，仅用于运行时校验，不作为向导候选。"""
    get_provider(name)
    if settings is None:
        settings = read_config(config_path('providers.yaml')).get(name, {})
    if not isinstance(settings, dict):
        raise SetupError('provider 配置须为键值对象：' + name)
    models = settings.get('models', {})
    if not isinstance(models, dict):
        raise SetupError('provider models 须按 llm、tts 分组：' + name)
    # 已保存的目录可能还有其他能力，只校验本版本要使用的分组。
    supported = {role: models[role] for role in ROLES if role in models}
    if models and not supported:
        raise SetupError('模型目录不含对话或合成模型。')
    for choices in supported.values():
        if not isinstance(choices, list) or not choices or any(
                not isinstance(model, str) or not model or model.strip() != model
                or ':' in model or any(c.isspace() for c in model) for model in choices):
            raise SetupError('provider 模型列表须为非空的模型名称列表：' + name)
        if len(choices) != len(set(choices)):
            raise SetupError('provider 模型列表不能重复：' + name)
    return supported


def parse_model_reference(role, reference, providers=None):
    """拆分服务商和模型名，并在已有目录中核对角色与模型。"""
    if not isinstance(reference, str) or reference.count(':') != 1:
        raise SetupError(role.upper() + ' 模型须使用 provider:model 格式。')
    provider, model = reference.split(':')
    get_provider(provider)
    if not re.fullmatch(MODEL_ID, model):
        raise SetupError(role.upper() + ' 模型名称格式无效。')
    settings = (read_config(config_path('providers.yaml')).get(provider, {})
                if providers is None else providers.get(provider, {}))
    # 兼容旧安装未保存目录的配置；新配置按上次查询到的能力目录校验。
    if not isinstance(settings, dict):
        raise SetupError('provider 配置须为键值对象：' + provider)
    if 'models' in settings and model not in provider_models(provider, settings).get(role, ()):
        raise SetupError(role.upper() + ' 模型不在已保存的云端目录中，请检查模型配置和目录。')
    return provider, model


def migrate_model_config():
    """检查旧版平铺配置，验证通过后将服务商凭据迁到独立文件。"""
    previous = config_path('model.yaml')
    config_file, providers_file = config_path('config.yaml'), config_path('providers.yaml')
    if not previous.exists() or (config_file.exists() and providers_file.exists()):
        return
    old = read_config(previous)
    provider = old.get('provider', 'qianwen')
    config = load_app_config()
    for role, field in (('llm', 'llm_model'), ('tts', 'tts_model')):
        if not config_file.exists() and field in old:
            config[role]['model'] = provider + ':' + old[field]
        parse_model_reference(role, model_options(role, config).get('model'))
    if not config_file.exists() and 'tts_voice' in old:
        config['tts']['tts_voice'] = old['tts_voice']
    settings = {key: old[key] for key in ('api_host', 'api_key') if key in old}
    adapter = get_provider(provider)
    # 校验旧 provider 的凭据，不覆盖已经存在的新模型选择。
    adapter.build_config('llm', model_options('llm', config)['model'].split(':', 1)[1], settings)
    if not config_file.exists():
        resolve_model('tts', config, {provider: settings})
    if not providers_file.exists():
        write_config(providers_file, {provider: settings})
    if not config_file.exists():
        write_app_config(config_file, config)
    previous.unlink()


def model_options(role, config):
    """取得指定角色的模型设置并检查配置结构。"""
    options = config.get(role)
    if isinstance(options, str):
        return {'model': options}
    if not isinstance(options, dict):
        raise SetupError(role.upper() + ' 配置须包含 model 字段。')
    return options


def resolve_model(role, config, providers, reference=None):
    """把选中的模型、连接凭据和角色参数交给对应服务商组装。"""
    options = model_options(role, config)
    provider, model = parse_model_reference(role, options.get('model') if reference is None else reference, providers)
    settings = providers.get(provider)
    if not isinstance(settings, dict):
        raise SetupError('provider 尚未配置：' + provider + '，请运行 botbuddy onboard。')
    return get_provider(provider).build_config(role, model, settings, {key: value for key, value in options.items() if key != 'model'})


def _voice_overrides(voice):
    """取得按语言保存的自选音色，读写时使用相同的格式检查。"""
    if not isinstance(voice, dict):
        raise SetupError('voice 须为键值对象。')
    overrides = voice.get('tts_voices', {})
    if not isinstance(overrides, dict):
        raise SetupError('voice.tts_voices 须按语言代码填写音色。')
    return overrides


def load_voice_models(dialect):
    """从百炼连接和交互语言得到 WAV 理解与语音合成配置。"""
    from botbuddy.providers.qianwen import voice_models
    settings = read_config(config_path('providers.yaml')).get('qianwen', {})
    if not settings:
        raise SetupError(f'未配置百炼连接，请运行 botbuddy onboard --lang {dialect}。')
    overrides = _voice_overrides(load_app_config()['voice'])
    return voice_models(settings, dialect, voice=overrides.get(dialect))


def load_model(role, override=None):
    """为文本、独立合成和诊断命令解析已保存或临时指定的模型。"""
    if role not in ROLES:
        raise SetupError('只支持对话和合成模型。')
    migrate_model_config()
    config = load_app_config()
    providers = read_config(config_path('providers.yaml'))
    if override and ':' not in override:
        provider, _ = parse_model_reference(role, model_options(role, config).get('model'), providers)
        override = provider + ':' + override
    return resolve_model(role, config, providers, override)


def check_model(config, providers):
    """分别检查对话和语音合成，不播放或连接机器人。"""
    result = {}
    for role in ROLES:
        try:
            model = resolve_model(role, config, providers)
            get_provider(model['provider']).check_connection(role, model)
            result[role.upper()] = 'ok'
        except urllib.error.HTTPError as error:
            result[role.upper()] = f'HTTP {error.code}，请检查地域、权限或配额'
        except (TtsError, SetupError) as error:
            # provider 已将云端正文转换成不含凭据的本地错误，保留具体失败原因。
            result[role.upper()] = str(error)
        except Exception as error:
            result[role.upper()] = type(error).__name__ + '，请检查配置、网络、模型权限与配额'
    return result


def discover_models(ui, provider, settings):
    """查询服务商的可用模型，向配置向导报告连接或权限错误。"""
    ui.info('正在查询当前可用的模型…')
    try:
        return get_provider(provider).list_models(settings)
    except SetupError:
        raise
    except urllib.error.HTTPError as error:
        raise SetupError(f'云端目录查询失败（HTTP {error.code}），请核对 Host、Key、业务空间与权限后重试。') from None
    except (OSError, ValueError, http.client.HTTPException):
        raise SetupError('云端目录查询失败，请核对网络和 Host 后重试；可使用控制台的北京业务空间域名。') from None


def configure_voice_models(ui, dialect):
    """保存门控语音所需的百炼连接，保留其他服务商和既有模型设置。"""
    from botbuddy.providers.qianwen import configure, voice_models
    providers = config_path('providers.yaml')
    services = read_config(providers)
    settings = services.setdefault('qianwen', {})
    if not isinstance(settings, dict):
        raise SetupError('千问配置须为键值对象。')
    settings.update(configure(ui, settings))
    llm, tts = voice_models(settings, dialect)
    write_config(providers, services)
    ui.info(f"已保存 {llm['model']} 和 {tts['model']} 的连接配置。未调用云端验证。")


def configure_language(ui, dialect, choose_language):
    """先选语言再选匹配的音色，两项确认后一起写入，取消时保留原配置。"""
    from botbuddy.providers.qianwen import LANGUAGES, voice_choices
    if choose_language:
        codes = list(LANGUAGES)
        labels = [f'{LANGUAGES[code][0]} ({code})' for code in codes]
        dialect = codes[ui.choose('首选输入语言和固定回复语言', labels, default=codes.index(dialect))]
    config = config_path('config.yaml')
    app = read_config(config)
    voice = app.setdefault('voice', {})
    voices = _voice_overrides(voice)
    language = LANGUAGES[dialect][0]
    choices = voice_choices(dialect)
    ids = list(choices)
    current = voices.get(dialect)
    selected = 0
    if len(ids) > 1:
        labels = [f'{choices[key]}（{key}）' for key in ids]
        labels[0] = '默认 · ' + labels[0]
        selected = ui.choose(f'{language} · TTS 音色', labels,
                             default=ids.index(current) if current in ids else 0)
    if selected:
        voices[dialect] = ids[selected]
    else:
        voices.pop(dialect, None)
    if voices:
        voice['tts_voices'] = voices
    else:
        voice.pop('tts_voices', None)
    voice['dialect'] = dialect
    voice.setdefault('directional_listening', False)
    write_app_config(config, app)
    ui.info(f'已选择{language}，音色为{choices[ids[selected]]}。允许混合语言输入，回复固定使用所选语言。')
    if dialect == 'zh':
        ui.info('普通话意图识别 Beta 随技能的 cfg/slots.yaml 自动启用。没有槽位配置的技能继续使用普通 Agent。')


def configure_model(ui):
    """供独立诊断工具使用，按角色选择模型和合成音色。"""
    migrate_model_config()
    config = load_app_config()
    providers = read_config(config_path('providers.yaml'))
    defaults = read_config(application_directory() / 'cfg/providers.example.yaml', private=False)
    names = list(PROVIDERS)
    while True:
        current_provider = model_options('llm', config).get('model', '').split(':', 1)[0]
        selected = ui.choose('模型 provider', names, default=names.index(current_provider) if current_provider in names else 0)
        provider = names[selected]
        previous = {**defaults.get(provider, {}), **providers.get(provider, {})}
        providers[provider] = {**previous, **get_provider(provider).configure(ui, previous)}
        try:
            # 云端查询前校验 Host/Key；失败或任一能力为空均不进入模型菜单。
            get_provider(provider).build_config('llm', '', providers[provider])
            cloud = discover_models(ui, provider, providers[provider])
            missing = [role.upper() for role in ROLES if not cloud.get(role)]
            if missing:
                raise SetupError('云端未返回 ' + '、'.join(missing) + ' 模型，请检查 Host、Key 和地域后重试。')
            providers[provider]['models'] = cloud
            provider_models(provider, providers[provider])
            for role in ROLES:
                models = cloud[role]
                current = model_options(role, config).get('model', '')
                references = [provider + ':' + model for model in models]
                while True:
                    selected = ui.choose(role.upper() + ' 模型', models,
                                         default=references.index(current) if current in references else 0)
                    if role == 'tts':
                        previous_voice = config[role].get('tts_voice', '') if current == references[selected] else ''
                        try:
                            voice = get_provider(provider).configure_voice(ui, models[selected], previous_voice,
                                                                          providers[provider])
                        except ReselectTts:
                            continue
                        config[role]['tts_voice'] = voice
                    config[role]['model'] = references[selected]
                    break
            for role in ROLES:
                resolved = resolve_model(role, config, providers)
                if role == 'tts' and 'voice' in resolved:
                    config[role]['tts_voice'] = resolved['voice']
                    ui.info('TTS 音色：' + resolved['voice'])
        except SetupError as error:
            ui.info(str(error))
            continue
        checks = {}
        if ui.confirm('现在分别验证 LLM 和 TTS？会产生少量 API 调用', default=True):
            checks = check_model(config, providers)
            for role, status in checks.items():
                ui.info(role + '：' + ('通过。' if status == 'ok' else status))
            if any(status != 'ok' for status in checks.values()):
                if ui.choose('部分能力未通过', ['修改并重试', '保存，稍后检查']) == 0:
                    continue
        write_config(config_path('providers.yaml'), providers)
        write_app_config(config_path('config.yaml'), config)
        ui.info('模型选择和 provider 配置已保存。' + ('两项检查通过。' if len(checks) == len(ROLES) and all(v == 'ok' for v in checks.values()) else '仍有能力待验证。'))
        return
