"""音色选择须跟随 TTS 模型，显式选择后才保存。"""
import os
import io
import urllib.error
import tempfile
import unittest
from unittest.mock import Mock, patch

from botbuddy.config.storage import config_path, read_config, write_config


PAGE = '<script>"<h3>qwen-audio-3.1-tts-plus</h3><tr><td>voice 参数: injected</td></tr>"</script>\n<h2>系统音色</h2><h3>qwen-audio-3.1-tts-plus<span></span></h3>\n<table><tr><td><strong>名称</strong>: 龙安灵心<p>voice 参数: <code>longanlingxin_v3.1</code></p></td></tr>\n<tr><td>名称: 许南川<p>voice 参数: <code>xunanchuan_v3.1</code></p></td></tr>\n<tr><td>名称: 新音色<p>voice 参数: <code>brand-new-cloud-voice</code></p></td></tr></table>\n<h3>qwen-audio-3.0-tts-plus</h3><table><tr><td>名称：旧音色voice参数：longanlingxin特质：温暖</td></tr></table>\n<h2>基础音色</h2><table><tr><td>名称：不能混入voice参数：unrelated</td></tr></table>'


class VoiceSelectionTests(unittest.TestCase):
    def setUp(self):
        opener = patch('botbuddy.providers.qianwen.voices.urllib.request.build_opener')
        self.opener = opener.start().return_value
        self.opener.open.side_effect = lambda *args, **kwargs: io.BytesIO(PAGE.encode())
        self.addCleanup(opener.stop)

    def test_live_document_fetches_new_voice_without_bundled_catalog(self):
        from botbuddy.providers.qianwen.voices import list_voices
        voices = list_voices('qwen-audio-3.1-tts-plus')
        self.assertEqual(list(voices), ['longanlingxin_v3.1', 'xunanchuan_v3.1', 'brand-new-cloud-voice'])
        request = self.opener.open.call_args.args[0]
        self.assertIsNone(request.get_header('Authorization'))
        self.assertTrue(request.full_url.startswith('https://help.aliyun.com/'))

    def test_empty_or_changed_document_is_not_a_successful_empty_list(self):
        from botbuddy.providers.qianwen.voices import list_voices
        from botbuddy.config.storage import SetupError
        for html in ('<html>error</html>', '<h3>qwen-audio-3.1-tts-plus</h3><table><tr><td>voice 参数: !!!</td></tr></table>'):
            with self.subTest(html=html):
                self.opener.open.side_effect = lambda *args, **kwargs: io.BytesIO(html.encode())
                with self.assertRaises(SetupError):
                    list_voices('qwen-audio-3.1-tts-plus')

    def test_new_model_heading_requires_no_code_catalog_change(self):
        from botbuddy.providers.qianwen.voices import parse_voices
        voices = parse_voices(PAGE.replace('qwen-audio-3.1-tts-plus', 'qwen-audio-future-tts'), 'qwen-audio-future-tts')
        self.assertIn('brand-new-cloud-voice', voices)
        self.assertNotIn('longanlingxin', voices)

    def test_failed_fetch_can_return_to_model_selection(self):
        from botbuddy.providers.qianwen import configure_voice
        from botbuddy.config.storage import SetupError
        self.opener.open.side_effect = TimeoutError()
        ui = Mock()
        ui.choose.return_value = 2
        with self.assertRaisesRegex(SetupError, '重新选择 TTS 模型'):
            configure_voice(ui, 'qwen-audio-3.1-tts-plus')
        ui.ask.assert_not_called()
        self.assertEqual(self.opener.open.call_count, 1)

    def test_oversized_document_is_rejected(self):
        from botbuddy.providers.qianwen.voices import list_voices
        from botbuddy.config.storage import SetupError
        self.opener.open.side_effect = lambda *args, **kwargs: io.BytesIO(b'x' * (2 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(SetupError, '读取上限'):
            list_voices('qwen-audio-3.1-tts-plus')

    def test_failed_fetch_can_retry_without_static_fallback(self):
        from botbuddy.providers.qianwen import configure_voice
        self.opener.open.side_effect = [urllib.error.URLError('private upstream error'), io.BytesIO(PAGE.encode())]
        ui = Mock()
        ui.choose.side_effect = [0, 2]
        self.assertEqual(configure_voice(ui, 'qwen-audio-3.1-tts-plus'), 'brand-new-cloud-voice')
        self.assertEqual(self.opener.open.call_count, 2)
        self.assertNotIn('private upstream error', str(ui.info.call_args_list))

    def test_31_plus_offers_compatible_system_voices(self):
        from botbuddy.providers.qianwen import configure_voice
        ui = Mock()
        ui.choose.return_value = 1
        self.assertEqual(configure_voice(ui, 'qwen-audio-3.1-tts-plus'), 'xunanchuan_v3.1')
        labels = ui.choose.call_args.args[1]
        self.assertTrue(any('龙安灵心' in label for label in labels))
        self.assertTrue(any('longanlingxin_v3.1' in label for label in labels))
        self.assertFalse(any('（longanlingxin）' in label for label in labels))
        ui.ask.assert_not_called()

    def test_current_system_voice_is_default(self):
        from botbuddy.providers.qianwen import configure_voice
        ui = Mock()
        ui.choose.return_value = 1
        configure_voice(ui, 'qwen-audio-3.1-tts-plus', 'xunanchuan_v3.1')
        self.assertEqual(ui.choose.call_args.kwargs['default'], 1)

    def test_manual_input_validates_id_without_static_voice_rules(self):
        from botbuddy.providers.qianwen import configure_voice
        ui = Mock()
        ui.choose.side_effect = lambda label, choices, default: len(choices) - 1
        ui.ask.side_effect = ['bad\tvoice', 'private-custom-voice']
        self.assertEqual(configure_voice(ui, 'qwen-audio-3.1-tts-plus'), 'private-custom-voice')
        self.assertEqual(ui.ask.call_count, 2)
        self.assertIn('音色 ID', str(ui.info.call_args_list))

    def test_same_model_custom_voice_can_be_kept_explicitly(self):
        from botbuddy.providers.qianwen import configure_voice
        ui = Mock()
        ui.choose.side_effect = lambda label, choices, default: len(choices) - 1
        ui.ask.return_value = 'custom-enrolled-voice'
        self.assertEqual(configure_voice(ui, 'qwen-audio-3.1-tts-plus', 'custom-enrolled-voice'), 'custom-enrolled-voice')
        self.assertEqual(ui.ask.call_args.args[1], 'custom-enrolled-voice')

    def test_previous_wrong_version_voice_is_not_offered(self):
        from botbuddy.providers.qianwen import configure_voice
        ui = Mock()
        ui.choose.side_effect = lambda label, choices, default: default
        self.assertEqual(configure_voice(ui, 'qwen-audio-3.1-tts-plus', 'longanlingxin'), 'longanlingxin_v3.1')
        self.assertIn('未在本次列表中', str(ui.info.call_args_list))

    def test_unknown_model_requires_manual_input_without_default_voice(self):
        from botbuddy.providers.qianwen import configure_voice
        ui = Mock()
        ui.choose.return_value = 1
        ui.ask.return_value = 'model-specific-voice'
        self.assertEqual(configure_voice(ui, 'future-tts'), 'model-specific-voice')
        self.assertEqual(ui.ask.call_args.args[1], '')

    def test_onboard_saves_selected_voice_and_cancel_keeps_original(self):
        from botbuddy.config.models import configure_model
        cloud = {'asr': ['qwen3-asr-flash'], 'llm': ['qwen-plus'], 'tts': ['qwen-audio-3.1-tts-plus']}
        for selected in (1, KeyboardInterrupt):
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as temp, patch.dict(
                    os.environ, {'BOTBUDDY_HOME': temp}), patch('botbuddy.providers.qianwen.list_models', return_value=cloud):
                original = {'tts': {'model': 'qianwen:qwen-audio-3.0-tts-plus', 'tts_voice': 'longanlufeng'}}
                write_config(config_path('config.yaml'), original)
                before = config_path('config.yaml').read_bytes()
                ui = Mock()
                ui.ask.side_effect = ['dashscope.aliyuncs.com', 'test-key']
                ui.choose.side_effect = [0, 0, 0, 0, selected]
                ui.confirm.return_value = False
                if selected is KeyboardInterrupt:
                    with self.assertRaises(KeyboardInterrupt):
                        configure_model(ui)
                    self.assertEqual(config_path('config.yaml').read_bytes(), before)
                    self.assertFalse(config_path('providers.yaml').exists())
                else:
                    configure_model(ui)
                    self.assertEqual(read_config(config_path('config.yaml'))['tts']['tts_voice'], 'xunanchuan_v3.1')
                    self.assertEqual(ui.choose.call_args_list[4].args[0], 'TTS 音色')
                    self.assertNotIn('longanlufeng', str(ui.choose.call_args_list[4]))


if __name__ == '__main__':
    unittest.main()
