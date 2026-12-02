"""用真实请求编解码检查三种百炼实时语音会话及终止事件。"""
import base64
import io
import json
import unittest
import wave
from unittest.mock import patch

from botbuddy.providers.qianwen import asr, build_config, realtime, tts
from botbuddy.providers.errors import TtsError

SETTINGS = {'api_host': 'demo.cn-beijing.maas.aliyuncs.com', 'api_key': 'test'}


def wav_data():
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setparams((1, 2, 16000, 0, 'NONE', ''))
        wav.writeframes(bytes(6400))
    return buf.getvalue()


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
        if 'header' in msg:
            msg['header']['task_id'] = self.sent[0]['header']['task_id']
        return json.dumps(msg)


class RealtimeTests(unittest.TestCase):
    def test_qwen_realtime_asr_uses_final_transcript_and_closes_on_finished(self):
        peer = Peer([{'type': 'session.created'}, {'type': 'session.updated'},
                     {'type': 'conversation.item.input_audio_transcription.text','text':'临时'},
                     {'type': 'conversation.item.input_audio_transcription.completed','transcript':'连接测试'},
                     {'type': 'session.finished'}])
        model = 'qwen3-asr-flash-realtime-2030-01-01'
        config = build_config('asr', model, SETTINGS)
        with patch.object(realtime, 'connect', return_value=peer) as connect:
            self.assertEqual(asr.transcribe_wav(wav_data(), config), '连接测试')
        self.assertEqual(connect.call_args.args[0], 'wss://' + SETTINGS['api_host'] + '/api-ws/v1/realtime?model=' + model)
        self.assertEqual([m['type'] for m in peer.sent], ['session.update','input_audio_buffer.append',
                                                         'input_audio_buffer.commit','session.finish'])
        self.assertEqual(base64.b64decode(peer.sent[1]['audio']), bytes(6400))

    def test_inference_ws_streams_pcm_and_returns_only_final_sentences(self):
        def result(sentence):
            return {'header': {'event': 'result-generated'}, 'payload': {'output': {'sentence': sentence}}}
        for model in ('fun-asr-realtime', 'paraformer-realtime-v2', 'qwen-audio-3.1-asr-flash-message'):
            peer = Peer([{'header': {'event':'task-started'}},result({'text':'半句', 'end_time':None}),
                         result({'sentence_id':1,'text':'第一句','sentence_end':True}),
                         result({'sentence_id':2,'text':'第二句','end_time':100}),
                         {'header':{'event':'task-finished'}}])
            with self.subTest(model=model), patch.object(realtime, 'connect', return_value=peer) as connect:
                self.assertEqual(asr.transcribe_wav(wav_data(), build_config('asr', model, SETTINGS)), '第一句第二句')
            self.assertTrue(connect.call_args.args[0].endswith('/api-ws/v1/inference'))
            self.assertEqual(peer.sent[0]['payload']['model'], model)
            self.assertEqual(peer.sent[1:-1], [bytes(3200)] * 2)
            self.assertEqual(peer.sent[-1]['header']['action'], 'finish-task')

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
