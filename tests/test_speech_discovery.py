"""云目录与实际调用协议必须一致，系统和账号音色须属于选定模型。"""
import io
import json
import unittest
from unittest.mock import Mock, patch

from botbuddy.providers.qianwen import catalog, voices

SETTINGS = {'api_host': 'demo.cn-beijing.maas.aliyuncs.com', 'api_key': 'test-key'}


class DiscoveryTests(unittest.TestCase):
    def test_catalog_accepts_namespaces_and_only_offers_callable_entries(self):
        rows = [
            ('qwen-audio-4.2-asr-flash-2030-01-01', 'ASR', []),
            ('qwen3-asr-flash-realtime', 'Realtime-ASR', []),
            ('fun-asr-realtime', 'Realtime-ASR', []),
            ('asr-file-only', 'ASR', []),
            ('vendor/chat', 'TG', ['function-calling']),
            ('writer-only', 'TG', []),
            ('MiniMax/speech-2.8-hd', 'TTS', []),
            ('qwen3-tts-flash', 'TTS', []),
            ('qwen3-tts-flash-realtime', 'Realtime-Text-to-Speech', []),
            ('cosyvoice-v5-flash', 'TTS', [])]
        entries = [dict(model=name, capabilities=[cap], features=features) for name, cap, features in rows]
        response = io.BytesIO(json.dumps({'success':True, 'output':{'models':entries, 'total':len(rows)}}).encode())
        with patch('urllib.request.build_opener') as build:
            build.return_value.open.return_value = response
            actual = catalog.list_models(SETTINGS)
        self.assertEqual(actual['asr'], [r[0] for r in rows[:3]])
        self.assertEqual(actual['llm'], ['vendor/chat'])
        self.assertEqual(actual['tts'], [r[0] for r in rows[-3:]])

    def test_model_paragraph_scope_and_complete_voice_with_spaces(self):
        html = """<h2>实时</h2><p>以下音色支持<code>qwen3-tts-flash-realtime</code>模型。</p>
        <table><tr><td>名称：实时<p>voice参数：<code>Realtime</code></p></td></tr></table>
        <h2>非实时</h2><p>以下音色支持<code>qwen3-tts-flash</code>模型。</p>
        <table><tr><td>名称：小野<p>voice参数：<code>Ono Anna</code></p>描述：日语</td></tr></table>"""
        self.assertEqual(voices.parse_voices(html, 'qwen3-tts-flash'), {'Ono Anna':'小野'})

    def test_only_documented_empty_system_list_uses_account_voices_immediately(self):
        ui = Mock()
        ui.choose.return_value = 0
        with patch.object(voices, 'list_voices', return_value={}), patch.object(
                voices, 'account_voices', return_value={'approved': 'approved'}) as account:
            self.assertEqual(voices.configure_voice(ui, 'cosyvoice-v5-flash', settings=SETTINGS), 'approved')
        account.assert_called_once_with('cosyvoice-v5-flash', SETTINGS)
        self.assertEqual(ui.choose.call_args.args[0], '账号音色')

    def test_empty_custom_only_model_can_return_without_forcing_a_voice_id(self):
        from botbuddy.config.models import ReselectTts
        ui = Mock()
        ui.choose.return_value = 0
        with patch.object(voices, 'list_voices', return_value={}), patch.object(
                voices, 'account_voices', return_value={}), self.assertRaises(ReselectTts):
            voices.configure_voice(ui, 'cosyvoice-future', settings=SETTINGS)
        self.assertIn('返回选择 TTS 模型', ui.choose.call_args.args[1])
        ui.ask.assert_not_called()

    def test_markdown_format_change_uses_same_official_models_html_without_auth(self):
        html = '<h2>cosyvoice-v5-flash</h2><table><tr><td>名称：云端<p>voice 参数：new-voice</p></td></tr></table>'
        with patch('urllib.request.build_opener') as build:
            client = build.return_value.open
            client.side_effect = [io.BytesIO(b'# changed'), io.BytesIO(html.encode())]
            self.assertEqual(voices.list_voices('cosyvoice-v5-flash'), {'new-voice': '云端'})
            urls = [call.args[0].full_url for call in client.call_args_list]
            self.assertEqual(urls, [urls[1] + '.md', 'https://help.aliyun.com/zh/model-studio/cosyvoice-voice-list'])
            self.assertTrue(all(call.args[0].get_header('Authorization') is None for call in client.call_args_list))

    def test_account_list_is_paginated_filtered_and_never_sent_to_public_docs(self):
        def respond(request, **kwargs):
            body=json.loads(request.data)
            self.assertTrue(request.full_url.startswith('https://' + SETTINGS['api_host'] + '/'))
            self.assertEqual(request.get_header('Authorization'), 'Bearer test-key')
            self.assertEqual(body['input']['action'], 'list_voice')
            page=body['input']['page_index']
            rows=[{'voice_id':'other-' + str(i), 'status':'OK','target_model':'other'} for i in range(body['input']['page_size'])] if page == 0 else [
                {'voice_id':'my-new-voice', 'status':'OK', 'target_model':'cosyvoice-v5-flash'},
                {'voice_id':'pending', 'status':'DEPLOYING','target_model':'cosyvoice-v5-flash'}]
            return io.BytesIO(json.dumps({'output':{'voice_list':rows}}).encode())
        with patch('urllib.request.build_opener') as build:
            build.return_value.open.side_effect = respond
            self.assertEqual(list(voices.account_voices('cosyvoice-v5-flash', SETTINGS)), ['my-new-voice'])
            self.assertEqual(build.return_value.open.call_count, 2)

if __name__ == '__main__':
    unittest.main()
