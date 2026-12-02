"""模型菜单完全由 Host/Key 对应的云端目录生成。"""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error

from botbuddy.config.storage import SetupError


class ModelCatalogTests(unittest.TestCase):
    def setUp(self):
        voices = patch('botbuddy.providers.qianwen.voices.list_voices', return_value={'dynamic-voice': '云端音色'})
        voices.start()
        self.addCleanup(voices.stop)

    def settings(self, host='demo.cn-beijing.maas.aliyuncs.com'):
        return {'api_host': host, 'api_key': 'test-secret'}

    def response(self, models, total=None):
        return io.BytesIO(json.dumps({'success': True, 'output': {
            'total': len(models) if total is None else total, 'models': models}}).encode())

    def test_pagination_groups_models_for_supported_protocols(self):
        from botbuddy.providers.qianwen.catalog import list_models
        opener = Mock()
        opener.open.side_effect = [
            self.response([{'model': 'qwen-audio-future-asr-flash', 'capabilities': ['ASR']}], 3),
            self.response([{'model': 'chat-new', 'capabilities': ['TG'], 'features': ['function-calling']},
                           {'model': 'cosyvoice-future', 'capabilities': ['TTS']}], 3)]
        with patch('urllib.request.build_opener', return_value=opener):
            self.assertEqual(list_models(self.settings()), {
                'asr': ['qwen-audio-future-asr-flash'], 'llm': ['chat-new'], 'tts': ['cosyvoice-future']})
        request = opener.open.call_args_list[1].args[0]
        self.assertIn('page_no=2', request.full_url)
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-secret')

    def test_shared_host_is_queried_using_supplied_credentials(self):
        from botbuddy.providers.qianwen.catalog import list_models
        with patch('urllib.request.build_opener') as build:
            build.return_value.open.return_value = self.response([])
            self.assertEqual(list_models(self.settings('dashscope.aliyuncs.com')), {'asr': [], 'llm': [], 'tts': []})
        self.assertTrue(build.return_value.open.call_args.args[0].full_url.startswith(
            'https://dashscope.aliyuncs.com/api/v1/models?'))

    def test_invalid_or_incomplete_response_is_not_an_empty_catalog(self):
        from botbuddy.providers.qianwen.catalog import list_models
        for payload in ({'success': False}, {'success': True, 'output': {'total': 3, 'models': []}},
                        {'success': True, 'output': {'total': 1, 'models': [{'model': '\x1b[31m', 'capabilities': ['ASR']}]}}):
            with self.subTest(payload=payload), patch('urllib.request.build_opener') as build:
                build.return_value.open.return_value = io.BytesIO(json.dumps(payload).encode())
                with self.assertRaises(SetupError):
                    list_models(self.settings())

    def test_onboard_uses_only_fresh_cloud_models_after_credentials(self):
        from botbuddy.config.models import configure_model, load_model
        from botbuddy.config.storage import config_path, read_config, write_config
        ui = Mock()
        ui.ask.side_effect = ['demo.cn-beijing.maas.aliyuncs.com', 'test-secret', 'manual-voice']
        ui.choose.return_value = 0
        ui.confirm.return_value = False
        cloud = {'asr': ['new-asr'], 'llm': ['new-chat'], 'tts': ['new-voice']}
        def query(settings):
            self.assertEqual(ui.ask.call_count, 2)
            self.assertEqual(ui.choose.call_count, 1)
            self.assertEqual(settings['api_key'], 'test-secret')
            return cloud
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'BOTBUDDY_HOME': temp}), patch(
                'botbuddy.providers.qianwen.list_models', side_effect=query):
            write_config(config_path('providers.yaml'), {'qianwen': {
                **self.settings(), 'models': {'asr': ['old-asr'], 'llm': ['old-chat'], 'tts': ['old-voice']}}})
            configure_model(ui)
            for role in ('asr', 'llm', 'tts'):
                self.assertEqual(load_model(role)['model'], cloud[role][0])
            self.assertEqual(read_config(config_path('providers.yaml'))['qianwen']['models'], cloud)
        self.assertEqual([call.args[1] for call in ui.choose.call_args_list[:4]],
                         [['qianwen'], ['new-asr'], ['new-chat'], ['new-voice']])
        self.assertNotIn('test-secret', str(ui.info.call_args_list))

    def test_query_failure_or_empty_role_never_offers_fixed_choices_or_saves(self):
        from botbuddy.config.models import configure_model
        from botbuddy.config.storage import config_path, write_config
        for result in (urllib.error.URLError('test-secret'),
                       {'asr': [], 'llm': ['new-chat'], 'tts': ['new-voice']}):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as temp, patch.dict(
                    os.environ, {'BOTBUDDY_HOME': temp}), patch('botbuddy.providers.qianwen.list_models') as query:
                if isinstance(result, Exception):
                    query.side_effect = result
                else:
                    query.return_value = result
                write_config(config_path('providers.yaml'), {'qianwen': self.settings()})
                write_config(config_path('config.yaml'), {'asr': {'model': 'qianwen:previous'}})
                before = {name: config_path(name).read_bytes() for name in ('providers.yaml', 'config.yaml')}
                ui = Mock()
                ui.ask.side_effect = ['demo.cn-beijing.maas.aliyuncs.com', 'test-secret']
                ui.choose.side_effect = [0, KeyboardInterrupt]
                with self.assertRaises(KeyboardInterrupt):
                    configure_model(ui)
                self.assertEqual([call.args[0] for call in ui.choose.call_args_list], ['模型 provider', '模型 provider'])
                self.assertNotIn('test-secret', str(ui.info.call_args_list))
                for name, content in before.items():
                    self.assertEqual(config_path(name).read_bytes(), content)

    def test_retry_queries_again_and_does_not_reuse_previous_provider_models(self):
        from botbuddy.config.models import configure_model
        from botbuddy.config.storage import config_path, read_config
        ui = Mock()
        ui.ask.side_effect = ['dashscope.aliyuncs.com', 'first-key', 'demo.cn-beijing.maas.aliyuncs.com', 'second-key']
        ui.choose.return_value = 0
        ui.confirm.return_value = True
        first = {'asr': ['first-asr'], 'llm': ['first-chat'], 'tts': ['first-voice']}
        second = {'asr': ['second-asr'], 'llm': ['second-chat'], 'tts': ['second-voice']}
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'BOTBUDDY_HOME': temp}), patch(
                'botbuddy.providers.qianwen.list_models', side_effect=[first, second]) as query, patch(
                'botbuddy.config.models.check_model', side_effect=[{'ASR': 'failed'}, {'ASR': 'ok', 'LLM': 'ok', 'TTS': 'ok'}]):
            configure_model(ui)
            self.assertEqual(query.call_count, 2)
            self.assertEqual(read_config(config_path('providers.yaml'))['qianwen']['models'], second)
            self.assertEqual(read_config(config_path('config.yaml'))['asr']['model'], 'qianwen:second-asr')
        self.assertEqual(query.call_args_list[0].args[0]['api_key'], 'first-key')
        self.assertEqual(query.call_args_list[1].args[0]['api_key'], 'second-key')

    def test_overlapping_pages_do_not_claim_complete_catalog(self):
        from botbuddy.providers.qianwen.catalog import list_models
        with patch('urllib.request.build_opener') as build:
            build.return_value.open.side_effect = [
                self.response([{'model': 'same', 'capabilities': ['ASR']}], 2),
                self.response([{'model': 'same', 'capabilities': ['ASR']}], 2)]
            with self.assertRaisesRegex(SetupError, '分页不完整'):
                list_models(self.settings())

    def test_query_failure_is_actionable_and_does_not_leak_response(self):
        from botbuddy.config.models import discover_models
        ui = Mock()
        with patch('botbuddy.providers.qianwen.list_models', side_effect=urllib.error.URLError('test-secret')):
            with self.assertRaisesRegex(SetupError, '查询失败') as error:
                discover_models(ui, 'qianwen', self.settings())
        self.assertNotIn('test-secret', str(error.exception))


if __name__ == '__main__':
    unittest.main()
