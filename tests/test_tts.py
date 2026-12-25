"""云端合成协议、音频校验及持久缓存。"""
import io
import json
import unittest
import urllib.error
import wave
from unittest.mock import Mock, patch
from botbuddy.providers.qianwen import build_config
from botbuddy.providers.qianwen.tts import TtsError, synthesize_wav
from pathlib import Path
import tempfile
from unittest.mock import Mock
from botbuddy.voice.speech_cache import SpeechCache, NETWORK_ERROR_PROMPT
from botbuddy.voice.audio_format import validate_wav
from botbuddy.voice.phrasing import speech_parts


def tts_fixture(rate=16000):
    """模拟百炼返回的 10 毫秒单声道 WAV 和短时下载地址。"""
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0\0' * (rate // 100))
    return output.getvalue(), {'output': {'finish_reason': 'stop', 'audio': {
        'url': 'http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/pre/test.wav?signature=test'}}}


class TtsTests(unittest.TestCase):
    def test_speech_keeps_numbers_times_and_words_together(self):
        """数值和单位、时间及英文词内部都不应当作停顿。"""
        for token in ('10:30', '23.5℃', '1,280公里', '12.5 kg', '12千瓦时', 'BotBuddy'):
            with self.subTest(token=token):
                prefix = '甲' * 97
                tail = token + '就可以了'
                self.assertEqual(speech_parts(prefix + tail), [prefix, tail])
                self.assertEqual(speech_parts('甲' * 70 + '，' + '乙' * 12 + tail * 2),
                                 ['甲' * 70 + '，', '乙' * 12 + tail * 2])
        self.assertEqual(speech_parts('w' * 210), ['w' * 100, 'w' * 100, 'w' * 10])

    def test_punctuation_just_beyond_tts_limit_never_makes_an_oversized_part(self):
        """上限以外的第一个标点、空格或单词不能把前一段推到 100 字以上。"""
        for ending in ('。', ' 然后继续', 'BotBuddy'):
            with self.subTest(ending=ending):
                self.assertEqual(speech_parts('甲' * 103 + ending), ['甲' * 100, '甲甲甲' + ending])

    def test_speech_never_sends_a_lone_full_stop_to_synthesis(self):
        """正文恰好填满一段时，将最后一个词和标点一起移动，避免合成空响。"""
        for last in ('好。', '好！”', 'BotBuddy.', '12.5公里。'):
            with self.subTest(last=last):
                prefix = '甲' * (100 - len(last.rstrip('。！”.')))
                self.assertEqual(speech_parts(prefix + last), [prefix, last])
        self.assertEqual(speech_parts('w' * 100 + '.'), ['w' * 99, 'w.'])

    def test_long_speech_prefers_pause_then_word_and_keeps_closing_quotes(self):
        """从真实停顿处切分，弱标点和空格不能挤掉完整句子的结尾。"""
        for first, gap, last in (
                ('甲' * 57 + '。”', '', '乙' * 21 + '，' + '丙' * 33),
                ('あ' * 66 + '。」', '', 'い' * 40),
                ('أ' * 65 + '؟', ' ', 'ب' * 42),
                ('甲' * 88 + '，', '', '可以稍作休息 再一起慢慢走回家'),
                ('open ' * 18 + 'your', ' ', 'bedroom window'),
                ('甲' * 95, '', '然后再告诉我时间'),
                ('甲' * 100, '', '乙' * 15)):
            with self.subTest(ending=first[-6:]):
                self.assertEqual(speech_parts(first + gap + last), [first, last])

    def test_voice_session_requests_and_keeps_native_wav(self):
        """语音会话应请求 16 kHz，下载后的标准文件逐字节保留。"""
        from botbuddy.providers.qianwen import voice_models
        _, config = voice_models({'api_host': 'dashscope.aliyuncs.com', 'api_key': 'fixture'}, 'zh')
        data, _ = tts_fixture(16000)
        opener = self.opener(audio=data)
        with patch('urllib.request.build_opener', return_value=opener):
            result = synthesize_wav('你好。', config)
        body = json.loads(opener.open.call_args_list[0].args[0].data)
        self.assertEqual(body['input']['sample_rate'], 16000)
        self.assertEqual(body['input']['format'], 'wav')
        self.assertEqual(result, data)
        self.assertEqual(validate_wav(result), .01)

    def test_foreign_languages_select_fixed_prompts_voice_and_hint(self):
        from botbuddy.providers.qianwen import LANGUAGES, voice_models
        from botbuddy.voice.speech_cache import COMMON_PROMPTS, prompts_for
        settings = {'api_host': 'dashscope.aliyuncs.com', 'api_key': 'fixture'}
        for code in set(LANGUAGES) - {'zh', 'yue', 'sh', 'ne', 'cq', 'sx', 'yn', 'nb', 'gs'}:
            prompts = prompts_for(code)
            self.assertEqual(prompts.keys(), COMMON_PROMPTS.keys())
            self.assertTrue(all(text and len(text) <= 90 and text != COMMON_PROMPTS[k] for k, text in prompts.items()))
        for lang, suffix, hint in [('bg', 'zora_bg', 'other'), ('ar', 'naseem_ar', 'ar'), ('en', 'David_v3.1', None)]:
            llm, tts = voice_models(settings, lang)
            self.assertEqual(llm['language'], lang)
            opener = self.opener()
            with patch('urllib.request.build_opener', return_value=opener):
                synthesize_wav(prompts_for(lang)['next'], tts)
            body = json.loads(opener.open.call_args_list[0].args[0].data)['input']
            self.assertTrue(body['voice'].endswith(suffix))
            self.assertEqual(body.get('language_hints'), [hint] if hint else None)

    def setUp(self):
        self.config = build_config('tts', 'qwen-audio-3.0-tts-plus', {'api_host': 'demo.cn-beijing.maas.aliyuncs.com', 'api_key': 'test-only'})
        self.wav, self.result = tts_fixture()

    def opener(self, result=None, audio=None):
        return Mock(open=Mock(side_effect=[
            io.BytesIO(json.dumps(self.result if result is None else result).encode()),
            io.BytesIO(self.wav if audio is None else audio),
        ]))

    def test_plus_http_contract_and_download_without_credentials(self):
        opener = self.opener()
        with patch('urllib.request.build_opener', return_value=opener):
            self.assertEqual(synthesize_wav('连接成功。', self.config), self.wav)
        request, download = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual(request.full_url,
                         'https://demo.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer')
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-only')
        self.assertEqual(json.loads(request.data), {
            'model': 'qwen-audio-3.0-tts-plus', 'input': {
                'text': '连接成功。', 'voice': 'longanlingxin',
                'format': 'wav', 'sample_rate': 16000, 'language_hints': ['zh']}})
        self.assertTrue(download.full_url.startswith('https://dashscope-result-bj.'))
        self.assertIsNone(download.get_header('Authorization'))

    def test_fixed_cantonese_uses_matching_synthesis_hint_and_separate_cache(self):
        from botbuddy.providers.qianwen import voice_models
        settings = {'api_host': 'dashscope.aliyuncs.com', 'api_key': 'fixture'}
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for dialect, hint in [('zh', None), ('yue', 'zh-yue'), ('sh', 'zh-sh'), ('ne', 'zh-ne'),
                                  ('cq', 'zh-cq'), ('sx', 'zh-sx'), ('yn', 'zh-yn'),
                                  ('nb', 'zh-nb'), ('gs', 'zh-gs')]:
                llm, tts = voice_models(settings, dialect)
                self.assertEqual(llm['model'], 'qwen3.8-omni-flash')
                opener = self.opener()
                with patch('urllib.request.build_opener', return_value=opener):
                    paths.append(SpeechCache(directory, config=tts).prepare('你好'))
                body = json.loads(opener.open.call_args_list[0].args[0].data)
                self.assertEqual(body['model'], 'qwen-audio-3.1-tts-flash')
                if hint:
                    self.assertEqual(body['input']['language_hints'], [hint])
                else:
                    self.assertNotIn('language_hints', body['input'])
                self.assertEqual(body['input']['voice'], 'longanlingxin_v3.1')
            self.assertEqual(len(set(paths)), len(paths))
        with self.assertRaisesRegex(ValueError, '方言'):
            voice_models(settings, 'unknown')

    def test_31_plus_uses_versioned_voice_with_existing_30_default(self):
        for options in (None, {'tts_voice': 'longanlingxin'}):
            with self.subTest(options=options):
                config = build_config('tts', 'qwen-audio-3.1-tts-plus', {
                    'api_host': 'demo.cn-beijing.maas.aliyuncs.com', 'api_key': 'test-only'}, options)
                opener = self.opener()
                with patch('urllib.request.build_opener', return_value=opener):
                    self.assertEqual(synthesize_wav('连接成功。', config), self.wav)
                body = json.loads(opener.open.call_args_list[0].args[0].data)
                self.assertEqual(body['model'], 'qwen-audio-3.1-tts-plus')
                self.assertEqual(body['input']['voice'], 'longanlingxin_v3.1')

    def test_switching_back_to_30_plus_restores_matching_system_voice(self):
        config = build_config('tts', 'qwen-audio-3.0-tts-plus', {
            'api_host': 'dashscope.aliyuncs.com', 'api_key': 'test-only'}, {'tts_voice': 'longanlingxin_v3.1'})
        self.assertEqual(config['voice'], 'longanlingxin')

    def test_31_plus_preserves_explicit_custom_voice(self):
        config = build_config('tts', 'qwen-audio-3.1-tts-plus', {
            'api_host': 'dashscope.aliyuncs.com', 'api_key': 'test-only'}, {'tts_voice': 'custom-voice'})
        self.assertEqual(config['voice'], 'custom-voice')

    def test_chat_configuration_is_not_reused_for_tts(self):
        config = build_config('llm', 'qwen-plus', {'api_host': 'dashscope.aliyuncs.com', 'api_key': 'test-only'})
        with patch('urllib.request.build_opener') as opener, self.assertRaises(TtsError):
            synthesize_wav('我在，请说。', config)
        opener.assert_not_called()

    def test_failed_incomplete_or_untrusted_response_does_not_download(self):
        for result in ({'code': 'InvalidParameter', 'message': 'private upstream detail'},
                       {'output': {'finish_reason': None, 'audio': self.result['output']['audio']}},
                       {'output': {'finish_reason': 'stop', 'audio': {'url': 'https://untrusted.example/a.wav'}}}):
            with self.subTest(result=result):
                opener = self.opener(result)
                with patch('urllib.request.build_opener', return_value=opener), self.assertRaises(TtsError) as raised:
                    synthesize_wav('连接成功。', self.config)
                self.assertNotIn('private upstream detail', str(raised.exception))
                self.assertEqual(opener.open.call_count, 1)

    def test_http_failure_is_reported_without_retrying_a_different_model(self):
        opener = Mock(open=Mock(side_effect=urllib.error.HTTPError(
                self.config['endpoint'], 403, 'private detail', {}, None)))
        with patch('urllib.request.build_opener', return_value=opener), self.assertRaises(TtsError) as raised:
            synthesize_wav('连接成功。', self.config)
        self.assertIn('403', str(raised.exception))
        self.assertNotIn('private detail', str(raised.exception))
        self.assertEqual(opener.open.call_count, 1)

    def test_truncated_audio_is_rejected(self):
        opener = self.opener(audio=self.wav[:-2])
        with patch('urllib.request.build_opener', return_value=opener), self.assertRaises(TtsError):
            synthesize_wav('连接成功。', self.config)

    def test_placeholder_lengths_preserve_the_actual_wav_rate(self):
        """只修复流式长度占位，保留音频格式和样本。"""
        for rate in (16000, 24000):
            data, _ = tts_fixture(rate)
            stream = bytearray(data)
            stream[4:8] = (0x7fffffbf).to_bytes(4, 'little')
            stream[40:44] = (0x7fffff9b).to_bytes(4, 'little')
            with self.subTest(rate=rate), patch('urllib.request.build_opener', return_value=self.opener(audio=stream)):
                self.assertEqual(synthesize_wav('测试。', self.config), data)


def wav():
    """返回可直接交给原厂播放的提示音。"""
    return tts_fixture()[0]


class SpeechCacheTests(unittest.TestCase):
    def test_voice_upgrade_regenerates_legacy_cache_only_on_demand(self):
        """旧缓存不送播，同一句首次使用时重新合成一次，随后复用。"""
        import hashlib
        from botbuddy.providers.qianwen import voice_models
        _, config = voice_models({'api_host': 'dashscope.aliyuncs.com', 'api_key': 'fixture'}, 'zh')
        old_key = json.dumps(['qianwen', 'qwen-audio-3.1-tts-flash',
                              'https://dashscope.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer',
                              'longanlingxin_v3.1', 'pcm16-24k-v1'])
        with tempfile.TemporaryDirectory() as root:
            old = Path(root) / (hashlib.sha256((old_key + '\0我在。').encode()).hexdigest() + '.wav')
            old.write_bytes(tts_fixture(24000)[0])
            with patch('botbuddy.voice.speech_cache.synthesize_wav', return_value=wav()) as synth:
                cache = SpeechCache(root, config=config, limit=1)
                synth.assert_not_called()
                current = cache.prepare('我在。')
                self.assertEqual(cache.prepare('我在。'), current)
                synth.assert_called_once_with('我在。', config)
            self.assertFalse(old.exists())
            self.assertEqual(current.read_bytes(), wav())

    def test_unplayable_synthesis_is_not_cached(self):
        """合成服务若忽略采样率请求，不缓存不匹配的音频。"""
        with tempfile.TemporaryDirectory() as root:
            cache = SpeechCache(root, Mock(return_value=tts_fixture(24000)[0]))
            with self.assertRaisesRegex(TtsError, '16 kHz'):
                cache.prepare('你好。')
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_network_notice_is_available_without_cache_or_cloud(self):
        with tempfile.TemporaryDirectory() as root:
            synth = Mock(side_effect=TimeoutError('offline'))
            cache = SpeechCache(root, synth, limit=1)
            path = cache.prepare(NETWORK_ERROR_PROMPT)
            with wave.open(str(path)) as audio:
                self.assertEqual(audio.getparams()[:3], (1, 2, 16000))
            self.assertGreater(validate_wav(path.read_bytes()), 0)
            self.assertEqual(list(Path(root).iterdir()), [])
            # 缓存清空及更换模型都不会删除或重新合成故障提示。
            second = SpeechCache(root, synth, identity='different-voice')
            self.assertEqual(second.prepare(NETWORK_ERROR_PROMPT), path)
            synth.assert_not_called()

    def test_invalid_bundled_notice_does_not_fall_back_to_cloud(self):
        with tempfile.TemporaryDirectory() as root:
            asset = Path(root) / 'resource/voice/network-error.wav'
            asset.parent.mkdir(parents=True)
            asset.write_bytes(b'invalid')
            synth = Mock()
            with patch('botbuddy.voice.speech_cache.application_directory', return_value=Path(root)):
                with self.assertRaises(TtsError):
                    SpeechCache(Path(root) / 'cache', synth).prepare(NETWORK_ERROR_PROMPT)
            synth.assert_not_called()

    def test_repeated_prompt_and_new_session_do_not_call_cloud_again(self):
        with tempfile.TemporaryDirectory() as root:
            synth = Mock(return_value=wav())
            first = SpeechCache(Path(root), synth)
            path = first.prepare('正在关闭餐厅灯')
            self.assertEqual(first.prepare('正在关闭餐厅灯'), path)
            second = SpeechCache(Path(root), synth)
            self.assertEqual(second.prepare('正在关闭餐厅灯'), path)
            synth.assert_called_once_with('正在关闭餐厅灯')

    def test_corrupt_cache_is_regenerated(self):
        with tempfile.TemporaryDirectory() as root:
            synth = Mock(return_value=wav())
            cache = SpeechCache(Path(root), synth)
            path = cache.prepare('我在，请说。')
            path.write_bytes(b'truncated')
            self.assertEqual(cache.prepare('我在，请说。').read_bytes(), wav())
            self.assertEqual(synth.call_count, 2)

    def test_text_and_voice_revision_do_not_share_audio(self):
        with tempfile.TemporaryDirectory() as root:
            synth = Mock(return_value=wav())
            cache = SpeechCache(Path(root), synth, identity='voice-A')
            one = cache.prepare('开灯')
            two = cache.prepare('关灯')
            three = SpeechCache(Path(root), synth, identity='voice-B').prepare('开灯')
            self.assertEqual(len({one, two, three}), 3)

    def test_plus_upgrade_does_not_reuse_cached_cherry_audio(self):
        with tempfile.TemporaryDirectory() as root:
            old_identity = json.dumps([
                'https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation',
                'qwen3-tts-flash', 'Cherry', 'Chinese', 'pcm16-24k-v1'])
            old_path = SpeechCache(root, Mock(return_value=wav()), identity=old_identity).prepare('我在，请说。')
            synth = Mock(return_value=wav())
            new_path = SpeechCache(root, synth).prepare('我在，请说。')
            self.assertNotEqual(old_path, new_path)
            synth.assert_called_once_with('我在，请说。')

    def test_invalid_synthesis_is_never_cached(self):
        with tempfile.TemporaryDirectory() as root:
            cache = SpeechCache(Path(root), Mock(return_value=b'bad'))
            with self.assertRaises(Exception):
                cache.prepare('开灯')
            self.assertEqual(list(Path(root).glob('*.wav')), [])

    def test_cache_is_bounded(self):
        with tempfile.TemporaryDirectory() as root:
            cache = SpeechCache(Path(root), Mock(return_value=wav()), limit=2)
            for phrase in ('第一句', '第二句', '第三句'):
                path = cache.prepare(phrase)
                self.assertTrue(path.exists())
            self.assertEqual(len(list(Path(root).glob('*.wav'))), 2)
