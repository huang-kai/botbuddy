"""平台命令入口；启动、技能管理和开发模拟各自独立。"""
import argparse
from contextlib import ExitStack
import json
import logging
from pathlib import Path
import sys

from botbuddy import __version__
from botbuddy.core.engine import Context, execute
from botbuddy.skills.registry import Registry
from botbuddy.config.storage import SetupError, load_app_config, skill_config
from botbuddy.providers.qianwen import LANGUAGES

logger = logging.getLogger(__name__)


def dispatch_command(argv=None):
    """解析命令行和本次语言覆盖，分派到向导、技能管理、模拟或语音会话。"""
    parser = argparse.ArgumentParser(prog='botbuddy', description='BotBuddy：通过独立技能扩展能力的机器人平台',
        epilog='日常使用：botbuddy start；首次配置：botbuddy onboard；查看子命令参数：<命令> --help')
    parser.add_argument('--version', action='version', version='BotBuddy ' + __version__)
    commands = parser.add_subparsers(dest='command', metavar='命令')
    setup = commands.add_parser('onboard', help='配置机器人连接、模型服务、交互语言与音色、定向收音、随包技能')
    setup.add_argument('--lang', choices=LANGUAGES, help='指定输入和回复语言后选择播报音色，默认普通话')
    update = commands.add_parser('update', help='检查并升级官方框架及已安装技能，保留配置和登录数据')
    update_mode = update.add_mutually_exclusive_group()
    update_mode.add_argument('--check', action='store_true', help='只检查版本和兼容性，不更改安装')
    update_mode.add_argument('--recover', action='store_true', help='恢复未完成升级，不联网')
    update.add_argument('--version', help='目标正式版本，例如 1.1.0；默认官方最新正式 Release')
    start = commands.add_parser('start', help='启动平台，自动识别 T1/Q1 语音入口',
        description='T1/Q1 默认使用原厂语音门控，WAV 直传百炼，默认普通话。覆盖全局规则，退出时请求全开和空规则。')
    start.add_argument('--lang', choices=LANGUAGES, help='指定本次输入语言提示和固定回复语言，允许混说。' +
                       '、'.join(code + ' ' + name for code, (name, _) in LANGUAGES.items()))
    start.add_argument('--sdk-bridge', choices=('botbuddy', 'native', 'off'), default='botbuddy',
        help='提供 TTS 服务。默认使用 /botbuddy/PlayTts，'
             'native 使用原厂名称，冲突则退出。off 关闭桥接')
    simulate = commands.add_parser('simulate', help='开发模拟：校验计划或 Agent 工具循环',
        description='--plan 不调用 LLM；--text 使用云端 Agent。模拟不执行固定脚本或设备控制。')
    simulate.add_argument('--skills-dir', type=Path, help='开发技能集合目录；不指定时使用已安装、已就绪且已启用的技能')
    source = simulate.add_mutually_exclusive_group(required=True)
    source.add_argument('--plan', type=Path, help='读取本地 JSON 计划')
    source.add_argument('--text', help='将文字交给 LLM 生成计划，再模拟执行')
    group = commands.add_parser('skill', help='安装、配置和查看技能')
    actions = group.add_subparsers(dest='action', required=True)
    actions.add_parser('list', help='查看技能名称、版本、状态和安装目录')
    actions.add_parser('catalog', help='查看提供给 LLM 的就绪能力目录（JSON）')
    install = actions.add_parser('install', help='从目录、RPK、ZIP 或 Git 仓库安装')
    install.add_argument('source', help='本地技能目录、本地/HTTPS RPK 或 ZIP，或 HTTPS/SSH Git 地址')
    install.add_argument('--ref', help='Git 标签、分支或提交')
    install.add_argument('--no-configure', action='store_true', help='仅安装文件和依赖，标记为待配置')
    install.add_argument('--replace', action='store_true', help='配置成功后替换已有版本')
    for name, help_text in (('configure', '重新进入技能自己的配置向导'),
                            ('enable', '启用已经完成配置的技能'), ('disable', '停用技能，保留代码与配置')):
        action = actions.add_parser(name, help=help_text)
        action.add_argument('name', help='技能 ID，例如 diangetai')
    tts = commands.add_parser('tts', help='语音合成维护工具')
    warmup = tts.add_subparsers(dest='action', required=True).add_parser('warmup',
        help='预生成常用提示音缓存，不播放或接管机器人；可能产生云端调用',
        description='生成常用提示音及额外文本的缓存；缓存未命中时调用云端 TTS，不播放或接管机器人。')
    warmup.add_argument('--text', action='append', default=[], help='额外缓存的提示语（1～100字），可重复指定')
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return
    if args.command == 'update':
        if args.recover and args.version:
            parser.error('--recover 不能与 --version 同用')
        from botbuddy.tools.update import run_update
        run_update(check=args.check, version=args.version, recover=args.recover)
        return
    from botbuddy.tools.update import require_no_update
    require_no_update()
    if args.command in ('start', 'onboard', 'tts'):
        voice = load_app_config()['voice']
        if not isinstance(voice, dict):
            raise SetupError('voice 须为键值对象。')
        if args.command == 'start' and not isinstance(voice.get('directional_listening', False), bool):
            raise SetupError('voice.directional_listening 须为 true 或 false。')
        dialect = getattr(args, 'lang', None) or voice.get('dialect', 'zh')
        if not isinstance(dialect, str) or dialect not in LANGUAGES:
            raise SetupError('不支持的 voice.dialect，可选 ' + '、'.join(LANGUAGES))
    if args.command == 'onboard':
        from botbuddy.cli.onboarding import onboard
        from botbuddy.cli.wizard import Wizard
        onboard(Wizard(), dialect=dialect, choose_language=args.lang is None)
        return
    if args.command == 'skill':
        manage_skill(args)
        return
    if args.command == 'tts':
        from botbuddy.voice.speech_cache import SpeechCache, prompts_for
        from botbuddy.config.runtime import private_runtime
        from botbuddy.config.models import load_voice_models
        config = load_voice_models(dialect)[1]
        speech = SpeechCache(private_runtime() / 'tts-cache', config=config)
        for text in dict.fromkeys([*prompts_for(dialect).values(), *args.text]):
            speech.prepare(text)
        print('TTS_WARMUP_READY')
        return

    # start 也发现用户复制到技能目录的 SKILL.md；显式目录用于开发模拟。
    skills_dir = args.skills_dir if args.command == 'simulate' else None
    registry = Registry(skills_dir)
    configs = {} if skills_dir else {name: skill_config(name) for name in registry.skills}
    context = Context(skill_configs=configs, simulate=args.command == 'simulate')
    if args.command == 'start':
        from botbuddy.voice.session import serve
        logger.info('T1/Q1 门控，WAV 直传，首选输入及固定回复语言为%s。将覆盖全局规则，退出时请求全链路和空规则。', LANGUAGES[dialect][0])
        try:
            serve(registry, context, sdk_bridge=args.sdk_bridge, dialect=dialect,
                  directional=voice.get('directional_listening', False))
        finally:
            registry.close()
        return
    if args.text is not None:
        from botbuddy.core.planner import plan
        proposal = plan(args.text, registry, context=context)
    else:
        try:
            proposal = json.loads(args.plan.read_text())
        except (OSError, ValueError):
            raise SetupError('无法读取 JSON 计划，请检查 --plan 的文件路径和内容。') from None
    from botbuddy.core.planner import continue_plan
    while True:
        print('PLAN', json.dumps(proposal, ensure_ascii=False))
        result = execute(proposal, registry, context,
                         emit=lambda event: print('EVENT', json.dumps(event, ensure_ascii=False)))
        print('RESULT', json.dumps(result, ensure_ascii=False))
        if not args.text or not proposal['tasks']:
            break
        proposal = continue_plan(proposal, result, registry)


def manage_skill(args):
    """沿用技能管理器列出、安装、配置和切换技能状态。"""
    from botbuddy.skills import manager as skills
    from botbuddy.cli.wizard import Wizard
    if args.action == 'list':
        index = skills.discover_skill_records()
        if not index:
            print('尚未安装技能。使用 botbuddy skill install <RPK、ZIP 或 Git 地址>。')
        for name, record in sorted(index.items()):
            state = '待配置' if not record['ready'] else ('已启用' if record['enabled'] else '已停用')
            try:
                if record.get('error'):
                    raise SetupError(record['error'])
                from botbuddy.skills.adapters import adapt_metadata
                metadata = adapt_metadata(skills.load_skill_metadata(record['root']), record['root'])
                skills.skill_config(name)
                missing = Registry.missing_requirements(metadata)
                if missing:
                    state += ' · 缺少前置要求：' + '、'.join(missing)
            except (SetupError, OSError) as error:
                state = '已隔离 · ' + str(error)
            print(f"{name}  {record['version']}  {state}\n  目录：{record.get('root', '安装记录路径无效')}")
    elif args.action == 'catalog':
        print(json.dumps(Registry().catalog(), ensure_ascii=False, indent=2))
    elif args.action == 'install':
        result = skills.install(args.source, None if args.no_configure else Wizard, args.ref, args.replace)
        print('技能安装完成，已启用。' if result['ready'] else '文件已安装，尚未启用；请运行 botbuddy skill configure <技能名>。')
    elif args.action == 'configure':
        ready = skills.configure(args.name, Wizard)
        print('配置完成，已启用。' if ready else '配置未完成，可稍后继续。')
    else:
        skills.set_enabled(args.name, args.action == 'enable')
        print('已启用。' if args.action == 'enable' else '已停用。')


def main():
    """建立运行日志，把中断和配置失败转换为命令行退出码。"""
    running = sys.argv[1:2] == ['start']
    with ExitStack() as stack:
        try:
            if running:
                from botbuddy.config.logging_setup import runtime_log
                stack.enter_context(runtime_log())
            dispatch_command()
            return 0
        except (KeyboardInterrupt, EOFError):
            if running:
                logger.info('操作已取消。')
            else:
                print('操作已取消。', file=sys.stderr)
            return 130
        except SetupError as error:
            if running and logger.hasHandlers():
                logger.error('%s', error)
            else:
                print(str(error), file=sys.stderr)
            return 1
        except Exception as error:
            message = '操作未完成：' + type(error).__name__ + '。请检查输入、配置和运行环境。'
            if running and logger.hasHandlers():
                logger.error('%s', message)
            else:
                print(message, file=sys.stderr)
            return 1

if __name__ == '__main__':
    raise SystemExit(main())
