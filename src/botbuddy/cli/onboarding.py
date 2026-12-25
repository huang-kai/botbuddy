"""框架主持向导；随包技能也走普通 RPK / ZIP 安装路径。"""
import re
import subprocess
import zipfile

from botbuddy.config.models import configure_voice_models
from botbuddy.config.storage import SetupError, application_directory, config_path, parse_config, read_config, write_config
from botbuddy.skills.metadata import parse_skill_document
from botbuddy.skills.manager import install, configure, load_skill_records, discover_skill_records


def bundled_skills():
    # RPK 内容为 ZIP；保留旧 ZIP 包兼容，源码中不保留第二份业务实现。
    """只读检查随包 RPK 的技能身份和版本，拒绝重名或无效包。"""
    bundles = {}
    for archive in sorted((application_directory() / 'resource/bundled').glob('*')):
        if archive.suffix.lower() not in ('.rpk', '.zip'):
            continue
        try:
            with zipfile.ZipFile(archive) as package:
                with package.open('SKILL.md') as source:
                    raw = source.read(65537).decode('utf-8')
                metadata, _ = parse_skill_document(raw, archive)
                if 'cfg/pkg.yaml' in package.namelist():
                    with package.open('cfg/pkg.yaml') as source:
                        raw = source.read(16385)
                    if len(raw) > 16384:
                        raise ValueError('清单过大')
                    data = parse_config(raw, archive)
                else:
                    data = {}
            name = metadata['name']
            version = data.get('version', metadata.get('metadata', {}).get('version', '0.0.0'))
            if data.get('package_name', name) != name or not isinstance(version, str) or not re.fullmatch(r'\d+\.\d+\.\d+', version):
                raise ValueError('版本格式无效')
        except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile):
            raise SetupError('随包技能清单无效：' + archive.name) from None
        if name in bundles:
            raise SetupError('随包技能名称重复：' + name)
        bundles[name] = {'path': archive.resolve(), 'version': version}
    return bundles


def configure_robot(ui):
    """识别所在板并准备必要的跨板音频连接，安装阶段不写语音门控。"""
    from botbuddy.integrations.primebot.ssh_setup import local_identity, setup_voice_ssh
    try:
        identity = local_identity()
        if identity is None:
            return
        from botbuddy.integrations.primebot.device import audio_host
        ui.header('机器人连接', '自动连接原厂语音服务')
        host = audio_host()
        if host == 'local':
            ui.info('使用本板原厂语音服务，无需配置跨板 SSH。')
        else:
            setup_voice_ssh(host, identity, ui.info)
        ui.info('启动时检查原厂语音门控服务与唤醒、VAD 话题。')
    except subprocess.SubprocessError:
        raise SetupError('机器人连接超时或验证失败；已保留安装文件，运行 botbuddy onboard 可重试。') from None
    except (RuntimeError, OSError, ValueError) as error:
        raise SetupError('机器人连接尚未完成：' + str(error)
                         + '。已保留安装文件，运行 botbuddy onboard 可继续配置。') from None


def onboard(ui, *, dialect='zh', choose_language=True):
    """引导用户配置连接、语言、音色和定向收音，再运行所选技能的配置向导。"""
    from botbuddy import __version__
    ui.header('BotBuddy ' + __version__, '平台配置 · 机器人连接 → 模型服务 → 交互语言与音色、定向收音 → 技能配置')
    ui.info('方向键移动，空格多选，回车确认；Ctrl+C 可取消并保留已完成步骤。')
    configure_robot(ui)
    ui.header('1 / 3 · 模型服务')
    connection = ui.confirm('配置模型服务？', default=True)
    if connection:
        configure_voice_models(ui, dialect)
    ui.header('2 / 3 · 交互语言、音色和收音')
    if not choose_language or connection or ui.confirm('修改交互语言或音色？', default=False):
        from botbuddy.config.models import configure_language
        configure_language(ui, dialect, choose_language)
    path = config_path('config.yaml')
    app = read_config(path)
    voice = app.setdefault('voice', {})
    current = voice.get('directional_listening', False)
    enabled = ui.confirm('开启定向收音 Beta，跟随最近一次唤醒方向？待机时也在机内测向，不保存或上传阵列音频。',
                         default=current is True)
    if enabled is not current:
        voice['directional_listening'] = enabled
        write_config(path, app)
    ui.header('3 / 3 · 安装与配置技能', '技能自行提供配置步骤，使用相同的交互界面')
    index = load_skill_records()
    actual = discover_skill_records()
    blocked = {name for name, record in actual.items() if record.get('error')}
    for name in sorted(blocked):
        ui.info('技能 ' + name + ' 已隔离：' + actual[name]['error']
                + '。保留原配置；修复后可再次运行向导，其他技能可继续配置。')
    index = {name: record for name, record in index.items() if name not in blocked}
    for name, record in index.items():
        if name in actual:
            record['version'] = actual[name]['version']
    bundles = {name: record for name, record in bundled_skills().items() if name not in blocked}
    updates = {name for name in bundles if name in index
               and tuple(map(int, bundles[name]['version'].split('.')))
               > tuple(map(int, index[name]['version'].split('.')))}
    names = list(dict.fromkeys([*bundles, *index]))
    labels = []
    for name in names:
        if name in updates:
            suffix = ' · 更新至 ' + bundles[name]['version']
        elif name in index:
            suffix = ' · 重新配置' if index[name].get('ready', False) else ' · 继续配置'
        else:
            suffix = ' · 官方随包'
        labels.append(name + suffix)
    ui.info('技能均为可选，可多选；回车确认后，按列表顺序逐个进入所选技能的向导。选择“None”或全不选可跳过，已有技能保持原样。')
    chosen = []
    if names:
        skip = len(names)
        choices = [*labels, 'None']
        while True:
            chosen = ui.multiselect('选择本次要安装或配置的技能（可多选）', choices, default=[])
            if skip not in chosen:
                break
            if len(chosen) == 1:
                chosen = []
                break
            ui.info('“None”不能与具体技能同时选择，请重新选择。')
    if not chosen:
        ui.info('本次跳过技能安装和配置，已有技能保持原样；以后运行 botbuddy onboard 可继续。')
    for position in chosen:
        name = names[position]
        ui.header(name + ' · 配置引导')
        try:
            if name in index and name not in updates:
                ready = configure(name, ui)
            else:
                ready = install(str(bundles[name]['path']), ui, replace=name in index)['ready']
            ui.info('技能已就绪。' if ready else '文件已安装，配置待完成。')
        except SetupError as error:
            ui.info(str(error))
    ui.info('向导结束。使用 botbuddy skill list 查看状态，botbuddy start 启动平台；botbuddy onboard 可再次配置。')
