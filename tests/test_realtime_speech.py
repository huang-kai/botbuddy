"""模拟百炼实时合成协议，检查音频分片和终止事件。"""
import io
import json
import unittest
import wave
from unittest.mock import patch

from botbuddy.providers.qianwen import build_config, realtime, tts
from botbuddy.providers.errors import TtsError

SETTINGS = {'api_host': 'demo.cn-beijing.maas.aliyuncs.com', 'api_key': 'test'}


class Peer:
    def __init__(self, messages):
        self.sent = []
        self.pending = iter(messages)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def send(self, message):
        self.sent.append(json.loads(message) if isinstance(message, str) else message)

    def recv(self, timeout):
        assert 0 < timeout <= 30
        msg = next(self.pending)
        return json.dumps(msg)


class RealtimeTests(unittest.TestCase):
    def test_realtime_tts_builds_complete_playable_wav_with_selected_voice(self):
        model = 'qwen3-tts-flash-realtime'
        config = build_config('tts', model, SETTINGS, {'tts_voice':'Ono Anna'})
        peer = Peer([{'type':'session.updated'}, {'type':'response.audio.delta','delta':'AAE='},
                     {'type':'response.audio.delta','delta':'AgM='}, {'type':'response.done',
                      'response':{'status':'completed'}}, {'type':'session.finished'}])
        with patch.object(realtime, 'connect', return_value=peer):
            data = tts.synthesize_wav('连接测试', config)
        with wave.open(io.BytesIO(data)) as wav:
            self.assertEqual(wav.getframerate(), 24000)
            self.assertEqual(wav.readframes(2), bytes(range(4)))
        self.assertEqual(peer.sent[0]['session']['voice'], 'Ono Anna')
        self.assertEqual([m['type'] for m in peer.sent[1:]], ['input_text_buffer.append','input_text_buffer.commit','session.finish'])

    def test_error_or_truncated_audio_is_never_reported_as_success(self):
        config = build_config('tts', 'qwen3-tts-flash-realtime', SETTINGS, {'tts_voice':'custom'})
        for messages in ([{'type':'session.updated'}, {'type':'error','error':{'message':'private-value'}}],
                         [{'type':'session.updated'}, {'type':'response.audio.delta','delta':'AA=='},
                          {'type':'session.finished'}]):
            with patch.object(realtime, 'connect', return_value=Peer(messages)), self.assertRaises(TtsError) as result:
                tts.synthesize_wav('测试', config)
            self.assertNotIn('private-value', str(result.exception))
