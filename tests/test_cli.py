"""主入口、配置终端交互与模拟执行。"""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from botbuddy.cli.commands import dispatch_command as run
import os
import pty
import select
import signal
import subprocess
import sys
import termios
import time


class CliTests(unittest.TestCase):
    def test_update_is_dispatched_without_loading_skills_or_voice(self):
        for arguments, expected in ((['update'], dict(check=False, version=None, recover=False)),
                (['update', '--check', '--version', '1.1.0'], dict(check=True, version='1.1.0', recover=False)),
                (['update', '--recover'], dict(check=False, version=None, recover=True))):
            with self.subTest(arguments=arguments), patch('botbuddy.tools.update.run_update') as update, \
                    patch('botbuddy.cli.commands.Registry') as registry, patch('botbuddy.voice.session.serve') as serve:
                run(arguments)
            update.assert_called_once_with(**expected)
            registry.assert_not_called()
            serve.assert_not_called()

    def test_empty_command_explains_entrypoints_without_loading_skills(self):
        output = io.StringIO()
        with patch('botbuddy.cli.commands.Registry') as registry, contextlib.redirect_stdout(output):
            run([])
        registry.assert_not_called()
        for command in ('start', 'simulate', 'onboard', 'skill'):
            self.assertIn(command, output.getvalue())
        self.assertNotIn('--allow-only-voice', output.getvalue())
        self.assertNotIn('定向收音', output.getvalue())

    def test_start_runs_platform_without_requiring_a_business_skill(self):
        registry = Mock(skills={})
        output = io.StringIO()
        with patch('botbuddy.cli.commands.Registry', return_value=registry),\
                patch('botbuddy.voice.session.serve') as serve, self.assertLogs('botbuddy', level='INFO') as output:
            run(['start'])
        args = serve.call_args.args
        self.assertIs(args[0], registry)
        self.assertFalse(args[1].simulate)
        self.assertEqual(serve.call_args.kwargs['sdk_bridge'], 'botbuddy')
        self.assertEqual(serve.call_args.kwargs['dialect'], 'zh')
        self.assertIn('普通话', '\n'.join(output.output))
        self.assertIn('退出', '\n'.join(output.output))

    def test_start_passes_only_documented_advanced_options(self):
        with patch('botbuddy.cli.commands.Registry', return_value=Mock(skills={})),\
                patch('botbuddy.voice.session.serve') as serve, contextlib.redirect_stdout(io.StringIO()):
            run(['start', '--sdk-bridge', 'off'])
        self.assertEqual(serve.call_args.kwargs, {'sdk_bridge': 'off', 'dialect': 'zh', 'directional': False})

    def test_directional_listening_is_file_only_and_survives_voice_changes(self):
        """语言和音色向导不显示测向开关，保存时保留手动设置及使用说明。"""
        from botbuddy.config.storage import SetupError, config_path, read_config, write_config
        ui = Mock()
        ui.confirm.return_value = False
        ui.choose.return_value = 0
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, BOTBUDDY_HOME=root), \
                patch('botbuddy.cli.wizard.Wizard', return_value=ui), \
                patch('botbuddy.cli.onboarding.bundled_skills', return_value={}), \
                patch('botbuddy.cli.commands.Registry', return_value=Mock(skills={})), \
                patch('botbuddy.voice.session.serve') as serve:
            path = config_path('config.yaml')
            for enabled in (True, False):
                write_config(path, {'voice': {'dialect': 'zh', 'directional_listening': enabled}})
                before = path.read_bytes()
                run(['onboard'])
                self.assertEqual(path.read_bytes(), before)
                run(['onboard', '--lang', 'yue'])
                self.assertNotIn('定向', str(ui.method_calls))
                self.assertNotIn('directional_listening', str(ui.method_calls))
                self.assertEqual(read_config(path)['voice'], {'dialect': 'yue', 'directional_listening': enabled})
                self.assertEqual(path.read_text().count('定向收音'), 1)
                run(['start'])
                self.assertIs(serve.call_args.kwargs['directional'], enabled)
            write_config(path, {'voice': {'directional_listening': 'false'}})
            with self.assertRaisesRegex(SetupError, 'directional_listening'):
                run(['start'])

    def test_onboard_without_language_configures_mandarin_gate(self):
        from botbuddy.config.storage import config_path, read_config
        ui = Mock()
        ui.confirm.return_value = True
        ui.choose.side_effect = lambda label, choices, default: default
        ui.ask.side_effect = ['dashscope.aliyuncs.com', 'test-only']
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, BOTBUDDY_HOME=root), \
                patch('botbuddy.cli.wizard.Wizard', return_value=ui), \
                patch('botbuddy.cli.onboarding.bundled_skills', return_value={}), \
                patch('urllib.request.build_opener') as cloud:
            run(['onboard'])
            path = config_path('config.yaml')
            self.assertEqual(read_config(path)['voice'], {'dialect': 'zh', 'directional_listening': False})
            self.assertNotIn('定向', str(ui.method_calls))
            for word in ('定向收音', '时间差', '唤醒', '待机', 'CPU', '功耗', '不上传'):
                self.assertIn(word, path.read_text())
            self.assertIn('普通话', ui.choose.call_args_list[0].args[1][0])
            self.assertIn('龙安灵心', ui.choose.call_args.args[1][0])
            self.assertIn('cfg/slots.yaml', str(ui.info.call_args_list))
            cloud.assert_not_called()

    def test_onboard_select_language_without_reentering_key_then_override_once(self):
        from botbuddy.config.storage import config_path, read_config, write_config
        ui = Mock()
        ui.confirm.side_effect = [False, True]
        def select(label, choices, default):
            self.assertIn('粤语', choices[default])
            return next(i for i, choice in enumerate(choices) if '保加利亚语' in choice)
        ui.choose.side_effect = select
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, BOTBUDDY_HOME=root), \
                patch('botbuddy.cli.wizard.Wizard', return_value=ui), \
                patch('botbuddy.cli.onboarding.bundled_skills', return_value={}), \
                patch('botbuddy.cli.commands.Registry', return_value=Mock(skills={})), \
                patch('botbuddy.voice.session.serve') as serve, patch('urllib.request.build_opener') as cloud:
            config, providers = config_path('config.yaml'), config_path('providers.yaml')
            write_config(config, {'voice': {'dialect': 'yue', 'speech_cache_entries': 12}})
            write_config(providers, {'qianwen': {'api_key': 'fixture', 'api_host': 'dashscope.aliyuncs.com'}})
            before = providers.read_bytes()
            run(['onboard'])
            run(['start'])
            self.assertEqual(serve.call_args.kwargs['dialect'], 'bg')
            run(['start', '--lang', 'ar'])
            self.assertEqual(serve.call_args.kwargs['dialect'], 'ar')
            self.assertEqual(read_config(config)['voice'], {'dialect': 'bg', 'speech_cache_entries': 12,
                                                          'directional_listening': False})
            self.assertEqual(providers.read_bytes(), before)
            ui.ask.assert_not_called()
            cloud.assert_not_called()

    def test_start_uses_configured_dialect_and_one_time_override(self):
        from botbuddy.config.storage import config_path, write_config
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, BOTBUDDY_HOME=root), \
                patch('botbuddy.cli.commands.Registry', return_value=Mock(skills={})), \
                patch('botbuddy.voice.session.serve') as serve:
            path = config_path('config.yaml')
            write_config(path, {'voice': {'dialect': 'yue'}})
            before = path.read_bytes()
            run(['start'])
            self.assertEqual(serve.call_args.kwargs['dialect'], 'yue')
            run(['start', '--lang', 'zh'])
            self.assertEqual(serve.call_args.kwargs['dialect'], 'zh')
            self.assertEqual(path.read_bytes(), before)

    def test_onboard_dialect_reuses_credentials_and_keeps_legacy_settings(self):
        from botbuddy.config.storage import config_path, read_config, write_config
        ui = Mock()
        ui.confirm.side_effect = [True]
        ui.ask.side_effect = lambda label, default, **options: default
        ui.choose.return_value = 1
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, BOTBUDDY_HOME=root), \
                patch('botbuddy.cli.wizard.Wizard', return_value=ui), \
                patch('botbuddy.cli.onboarding.bundled_skills', return_value={}), \
                patch('botbuddy.config.models.configure_model') as legacy, \
                patch('urllib.request.build_opener') as cloud:
            config, providers = config_path('config.yaml'), config_path('providers.yaml')
            settings = {'api_host': 'dashscope.aliyuncs.com', 'api_key': 'fixture', 'models': {'llm': ['qwen-plus']}}
            write_config(providers, {'qianwen': settings})
            write_config(config, {'llm': 'qianwen:qwen-plus', 'voice': {'speech_cache_entries': 9}})
            run(['onboard', '--lang', 'yue'])
            self.assertEqual(read_config(config), {'llm': 'qianwen:qwen-plus',
                                                   'voice': {'dialect': 'yue', 'speech_cache_entries': 9,
                                                             'directional_listening': False,
                                                             'tts_voices': {'yue': 'longanhuan_v3.1'}}})
            self.assertEqual(read_config(providers), {'qianwen': settings})
            self.assertEqual(providers.stat().st_mode & 0o777, 0o600)
            legacy.assert_not_called()
            cloud.assert_not_called()
            with patch('botbuddy.config.runtime.private_runtime', return_value=Path(root)), \
                    patch('botbuddy.voice.speech_cache.SpeechCache') as cache, contextlib.redirect_stdout(io.StringIO()):
                run(['tts', 'warmup'])
                self.assertEqual(cache.call_args.kwargs['config']['language_hint'], 'zh-yue')
                self.assertEqual(cache.call_args.kwargs['config']['voice'], 'longanhuan_v3.1')
                self.assertIn('语音助手退出咗喇。', [c.args[0] for c in cache.return_value.prepare.call_args_list])

    def test_old_flags_and_unsafe_option_combinations_are_rejected_before_start(self):
        for args in (['--voice', '--live', '--allow-only-voice'],
                     ['start', '--live'], ['start', '--skills-dir', '/tmp/skills'],
                     ['simulate', '--text', '你好', '--live'], ['simulate']):
            with self.subTest(args=args), patch('botbuddy.voice.session.serve') as serve,\
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                run(args)
            self.assertEqual(error.exception.code, 2)
            serve.assert_not_called()

    def test_simulate_executes_json_with_simulation_context(self):
        proposal = {'reply': '测试', 'tasks': []}
        with tempfile.TemporaryDirectory() as temp:
            plan = Path(temp) / 'plan.json'
            plan.write_text(json.dumps(proposal))
            with patch('botbuddy.cli.commands.Registry', return_value=Mock(skills={})) as registry,\
                    patch('botbuddy.cli.commands.execute', return_value={}) as execute,\
                    patch('botbuddy.voice.session.serve') as serve, contextlib.redirect_stdout(io.StringIO()):
                run(['simulate', '--skills-dir', temp, '--plan', str(plan)])
        self.assertEqual(registry.call_args.args, (Path(temp),))
        self.assertEqual(execute.call_args.args[0], proposal)
        self.assertTrue(execute.call_args.args[2].simulate)
        serve.assert_not_called()

    def test_text_simulation_calls_planner_but_not_voice_session(self):
        proposal = {'reply': '测试', 'tasks': []}
        with patch('botbuddy.cli.commands.Registry', return_value=Mock(skills={})),\
                patch('botbuddy.core.planner.plan', return_value=proposal) as planner,\
                patch('botbuddy.cli.commands.execute', return_value={}) as execute,\
                patch('botbuddy.voice.session.serve') as serve, contextlib.redirect_stdout(io.StringIO()):
            run(['simulate', '--text', '测试'])
        self.assertEqual(planner.call_args.args[0], '测试')
        self.assertTrue(execute.call_args.args[2].simulate)
        serve.assert_not_called()

    def test_tts_warmup_is_separate_from_start_and_deduplicates_text(self):
        from botbuddy.voice.speech_cache import COMMON_PROMPTS
        cache = Mock()
        with patch('botbuddy.config.models.load_voice_models', return_value=({}, {})), \
                patch('botbuddy.voice.speech_cache.SpeechCache', return_value=cache),\
                patch('botbuddy.config.runtime.private_runtime', return_value=Path('/tmp/test-only')),\
                patch('botbuddy.cli.commands.Registry') as registry,\
                patch('botbuddy.voice.session.serve') as serve, contextlib.redirect_stdout(io.StringIO()):
            run(['tts', 'warmup', '--text', '测试', '--text', '测试'])
        self.assertEqual([call.args[0] for call in cache.prepare.call_args_list], [*COMMON_PROMPTS.values(), '测试'])
        registry.assert_not_called()
        serve.assert_not_called()


ROOT = Path(__file__).resolve().parents[1]


class TerminalTests(unittest.TestCase):
    def start(self, expression, term='xterm-256color', size=(100, 30)):
        self.master, self.slave = pty.openpty()
        self.before = termios.tcgetattr(self.slave)
        env = dict(os.environ, PYTHONPATH=str(ROOT / 'src'), TERM=term, COLUMNS=str(size[0]), LINES=str(size[1]))
        code = 'import json\nfrom botbuddy.cli.wizard import Wizard\nui = Wizard()\n'
        code += 'try:\n    result = ' + expression + '\n    print("RESULT", json.dumps(result))\n'
        code += 'except (KeyboardInterrupt, EOFError):\n    print("CANCELLED")\n'
        self.process = subprocess.Popen([sys.executable, '-c', code], stdin=self.slave,
                                        stdout=self.slave, stderr=self.slave, env=env)
        self.output = b''
        self.addCleanup(self.close)

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=3)
        os.close(self.master)
        os.close(self.slave)

    def until(self, token):
        deadline = time.monotonic() + 4
        while token not in self.output:
            if time.monotonic() > deadline:
                self.fail('未出现预期输出：' + repr(self.output))
            if select.select([self.master], [], [], .1)[0]:
                self.output += os.read(self.master, 65536)

    def restored(self):
        self.process.wait(timeout=3)
        after = termios.tcgetattr(self.slave)
        # macOS 内核会自行设置 PENDIN（待重显输入），它不是被修改的终端模式。
        after[3] &= ~getattr(termios, 'PENDIN', 0)
        self.before[3] &= ~getattr(termios, 'PENDIN', 0)
        self.assertEqual(after, self.before)
        self.assertIn(b'\x1b[?25h', self.output)

    def test_arrows_select_without_numeric_input(self):
        self.start("ui.choose('Select model', ['first', 'second'])")
        self.until(b'second')
        os.write(self.master, b'\x1b[B\r')
        self.until(b'RESULT 1')
        self.restored()

    def test_space_multiselect_can_uncheck_default(self):
        self.start("ui.multiselect('Skills', ['music', 'lights', 'other'], default=[0])")
        self.until(b'other')
        os.write(self.master, b' \x1b[B \r')
        self.until(b'RESULT [1]')
        self.restored()

    def test_multiselect_allows_empty_selection(self):
        self.start("ui.multiselect('Skills', ['music'], default=[0])")
        self.until(b'music')
        os.write(self.master, b' \r')
        self.until(b'RESULT []')
        self.restored()

    def test_interrupt_restores_echo_and_cursor(self):
        self.start("ui.choose('Select', ['first', 'second'])")
        self.until(b'second')
        self.process.send_signal(signal.SIGINT)
        self.until(b'CANCELLED')
        self.restored()

    def test_dumb_terminal_uses_numbered_fallback(self):
        self.start("ui.multiselect('Skills', ['music', 'lights'])", term='dumb')
        self.until('请选择'.encode())
        os.write(self.master, b'2\n')
        self.until(b'RESULT [1]')
        self.assertNotIn(b'\x1b', self.output)

    def test_small_terminal_scrolls_to_choices_beyond_first_page(self):
        self.start("ui.choose('Select', ['choice-' + str(i) for i in range(12)])", size=(24, 8))
        self.until(b'choice-3')
        os.write(self.master, b'\x1b[B' * 8 + b'\r')
        self.until(b'RESULT 8')
        self.restored()

    def test_secret_input_is_not_echoed(self):
        self.start("bool(ui.ask('API Key', secret=True))")
        self.until('：'.encode())
        os.write(self.master, b'private-test-key\n')
        self.until(b'RESULT true')
        self.assertNotIn(b'private-test-key', self.output)
