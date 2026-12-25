"""验证向导、门控对话与提示音预热使用同一份分语言音色设置。"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from botbuddy.cli.onboarding import onboard
from botbuddy.config.models import configure_language, load_voice_models
from botbuddy.config.storage import SetupError, config_path, read_config, write_config
from botbuddy.providers.qianwen import LANGUAGES, voice_models
from botbuddy.providers.qianwen.protocols import tts_request
from botbuddy.voice.speech_cache import SpeechCache


class LanguageVoiceTests(unittest.TestCase):
    """使用临时连接和配置验证菜单，不调用云端或设备。"""

    def setUp(self):
        """为每个测试隔离配置、百炼连接和音频缓存。"""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict(os.environ, BOTBUDDY_HOME=folder.name)
        env.start()
        self.addCleanup(env.stop)
        self.settings = {'api_host': 'dashscope.aliyuncs.com', 'api_key': 'fixture'}
        write_config(config_path('providers.yaml'), {'qianwen': self.settings})
        self.config = config_path('config.yaml')

    def test_onboard_language_then_voice_before_skills(self):
        """选择粤语后只列兼容方言的音色，沿用已有的百炼连接。"""
        ui = Mock()
        ui.confirm.side_effect = [False, True, False]
        ui.choose.side_effect = [list(LANGUAGES).index('yue'), 1]
        with patch('botbuddy.cli.onboarding.configure_robot'), patch('urllib.request.build_opener') as cloud:
            onboard(ui)
        languages, voices = ui.choose.call_args_list
        self.assertIn('语言', languages.args[0])
        self.assertIn('粤语', voices.args[0])
        self.assertIn('音色', voices.args[0])
        self.assertEqual(len(voices.args[1]), 4)
        self.assertIn('龙安灵心', voices.args[1][voices.kwargs['default']])
        self.assertIn('默认', voices.args[1][0])
        self.assertEqual(read_config(self.config)['voice']['dialect'], 'yue')
        tts = load_voice_models('yue')[1]
        self.assertIn(tts['voice'], voices.args[1][1])
        self.assertEqual(tts['language_hint'], 'zh-yue')
        ui.ask.assert_not_called()
        cloud.assert_not_called()

    def test_catalog_preserves_all_defaults_and_filters_specialists(self):
        """核对各语言原有默认值、专用音色和多语种音色的适用范围。"""
        from botbuddy.providers.qianwen import voice_choices
        for dialect in LANGUAGES:
            with self.subTest(dialect=dialect):
                choices = voice_choices(dialect)
                self.assertEqual(next(iter(choices)), voice_models(self.settings, dialect)[1]['voice'])
                self.assertEqual(len(choices) == 1, dialect in ('ar', 'bg', 'ru', 'es', 'th'))
                self.assertEqual('David_v3.1' in choices, dialect == 'en')
                self.assertEqual('yuxiaoyun_v3.1' in choices, dialect == 'zh')
                self.assertEqual('loongbella_v3.1' in choices, dialect in ('zh', 'en'))
        self.assertIn('qwen-audio-3.1-tts-flash-nagi_ja', voice_choices('ja'))
        self.assertNotIn('qwen-audio-3.1-tts-flash-nagi_ja', voice_choices('ko'))

    def test_language_override_reopen_and_reset(self):
        """按语言记住选择，临时切换和恢复默认都不修改其他语言。"""
        ui = Mock()
        ui.choose.return_value = 1
        configure_language(ui, 'zh', False)
        selected = load_voice_models('zh')[1]
        self.assertNotEqual(selected['voice'], 'longanlingxin_v3.1')
        before = self.config.read_bytes()
        self.assertEqual(load_voice_models('yue')[1]['voice'], 'longanlingxin_v3.1')
        self.assertEqual(load_voice_models('en')[1]['voice'], 'David_v3.1')
        self.assertEqual(self.config.read_bytes(), before)
        configure_language(ui, 'en', False)
        english = load_voice_models('en')[1]
        self.assertNotEqual(english['voice'], 'David_v3.1')
        self.assertEqual(load_voice_models('zh')[1], selected)
        ui.choose.return_value = 0
        configure_language(ui, 'zh', False)
        self.assertEqual(ui.choose.call_args.kwargs['default'], 1)
        self.assertEqual(load_voice_models('en')[1], english)
        default = load_voice_models('zh')[1]
        self.assertEqual(default['voice'], 'longanlingxin_v3.1')
        self.assertNotEqual(SpeechCache(self.root, config=selected).identity,
                            SpeechCache(self.root, config=default).identity)

    def test_single_voice_and_cancellation(self):
        """只有一种音色时展示名称，取消下一次选择时保留原文件。"""
        ui = Mock()
        configure_language(ui, 'bg', False)
        ui.choose.assert_not_called()
        self.assertIn('Zora', str(ui.info.call_args_list))
        before = self.config.read_bytes()
        ui.choose.side_effect = [list(LANGUAGES).index('zh'), KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            configure_language(ui, 'bg', True)
        self.assertEqual(self.config.read_bytes(), before)

    def test_synthesis_request_keeps_selected_voice_and_hint(self):
        """音色选择随语言提示进入实际合成请求。"""
        ui = Mock()
        ui.choose.return_value = 2
        configure_language(ui, 'yue', False)
        tts = load_voice_models('yue')[1]
        body = tts_request(tts['model'], tts['voice'], '你好', tts['language_hint'])[1]
        self.assertEqual(body['input']['language_hints'], ['zh-yue'])
        self.assertEqual(body['input']['voice'], tts['voice'])
        self.assertNotEqual(tts['voice'], 'longanlingxin_v3.1')

    def test_invalid_override_cannot_reach_service(self):
        """拒绝手工填入的错误类型或不兼容音色，错误消息不泄露配置内容。"""
        for bad in (None, 'private-value', {'yue': []}, {'yue': 'David_v3.1'}, {'yue': 'private-value'}):
            write_config(self.config, {'voice': {'tts_voices': bad}})
            with self.assertRaisesRegex(SetupError, '音色') as error:
                load_voice_models('yue')
            self.assertNotIn('private-value', str(error.exception))
