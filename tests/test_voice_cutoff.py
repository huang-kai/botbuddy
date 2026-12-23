"""从原厂话题输入事件，检查门控服务收到的请求及交给会话的语句。"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from botbuddy.integrations.primebot.robot_audio import RobotAudio, AudioError
from botbuddy.integrations.primebot.voice_cutoff import CutoffVoiceInput
from test_t1 import SDK_ROOT, message_class


class CutoffTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runtime = Path(directory.name)
        self.now = 100
        timer = patch('time.monotonic', side_effect=lambda: self.now)
        timer.start()
        self.addCleanup(timer.stop)
        self.requests = []
        self.subscriptions = {}
        self.code, self.status = 0, 1

    def robot(self, series='t1'):
        sdk = SDK_ROOT / ('qyro-' + series + '-sdk') / 'aimdk_msgs'
        if sdk.exists():
            definitions = {p.stem: p.read_text() for p in sdk.rglob('*.msg')}
            definitions['Request'], definitions['Response'] = (sdk / 'agent/srv/SetVoiceCutoff.srv').read_text().split('\n---\n')
            cache = {}
            kws, vad, request, response = (message_class(name, definitions, cache)
                                           for name in ('KwsResult', 'VadResult', 'Request', 'Response'))
        else:
            class Request:
                MASK_KWS, MASK_VAD, MASK_ALL = 3, 7, 63
            class Kws:
                keyword = event_id = ''
                header = NS(stamp=NS(sec=0, nanosec=0))
            class Vad:
                BOS, CONTINUE, EOS = 1, 2, 3
                event_id, vad_state, pcm = '', 0, b''
                header = NS(stamp=NS(sec=0, nanosec=0))
            def response():
                return NS(header=NS(header=NS(code=0), status=NS(value=0)))
            kws, vad, request = Kws, Vad, Request
        self.kws, self.vad = kws, vad
        modules = {
            'aimdk_msgs': NS(), 'aimdk_msgs.msg': NS(KwsResult=kws, VadResult=vad),
            'aimdk_msgs.srv': NS(SetVoiceCutoff=NS(Request=request, Response=response)),
            'rclpy': NS(), 'rclpy.qos': NS(QoSProfile=lambda **kw: NS(**kw),
                ReliabilityPolicy=NS(BEST_EFFORT='best_effort'), DurabilityPolicy=NS(VOLATILE='volatile')),
        }
        sdk_modules = patch.dict(sys.modules, modules)
        sdk_modules.start()
        self.addCleanup(sdk_modules.stop)
        def subscribe(kind, topic, callback, qos):
            self.assertEqual((qos.depth, qos.reliability, qos.durability), (10, 'best_effort', 'volatile'))
            self.subscriptions[topic] = callback
            return topic
        def send(req):
            self.requests.append((req.mask, list(req.rules)))
            result = response()
            result.header.header.code, result.header.status.value = self.code, self.status
            return NS(done=lambda: True, result=lambda: result)
        def client(kind, name):
            self.assertEqual(name, '/aima/agent/speech/cutoff')
            return NS(service_is_ready=lambda: True, call_async=send)
        robot = RobotAudio.__new__(RobotAudio)
        robot.node = NS(create_client=client, destroy_client=lambda _: None, create_subscription=subscribe,
                        destroy_subscription=self.subscriptions.pop, count_publishers=lambda _: 1,
                        get_clock=lambda: NS(now=lambda: NS(nanoseconds=int(self.now * 1e9))))
        return robot

    def microphone(self, series='t1'):
        mic = CutoffVoiceInput(self.runtime, self.robot(series))
        self.addCleanup(mic.close)
        mic.start()
        return mic

    def publish(self, state=None, event='turn', pcm=b'\x01\x00' * 1600, stamp=None):
        if state is None:
            msg = self.kws()
            msg.keyword = 'yuan2 zai3'
            topic = '/aima/agent/kws_result'
        else:
            msg = self.vad()
            msg.vad_state, msg.pcm = state, pcm
            topic = '/aima/agent/vad_result'
        msg.event_id = event
        msg.header = NS(stamp=NS(sec=self.now if stamp is None else stamp, nanosec=0))
        self.subscriptions[topic](msg)

    def test_waits_for_keyword_and_requires_new_wake_at_30_seconds(self):
        mic = self.microphone()
        self.publish(1)
        self.publish(3)
        self.assertTrue(mic.events.empty())
        self.assertEqual(self.requests, [(3, [])])
        self.publish()
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
        self.now = 129
        mic.check_health()
        self.assertEqual(self.requests, [(3, []), (7, [])])
        self.now = 130
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.assertEqual(self.requests[-1], (3, []))
        self.publish(1)
        self.publish(3)
        self.publish(stamp=101)
        mic.check_health()
        self.assertTrue(mic.events.empty())
        self.publish(event='new')
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
        self.assertEqual(self.requests[-1], (7, []))

    def test_q1_only_passes_one_complete_current_event_including_bos_and_eos_samples(self):
        mic = self.microphone('q1')
        self.publish()
        mic.check_health()
        mic.events.get_nowait()
        self.publish(1, stamp=90)
        self.publish(3)
        self.publish(1, event='first')
        self.publish(2, event='other')
        self.publish(3, event='first')
        self.publish(1, pcm=b'\x00')
        self.publish(3)
        self.assertTrue(mic.events.empty())
        self.now = 129
        self.publish(1, event='answer', pcm=b'ab' * 1600)
        self.now = 130
        mic.check_health()
        self.publish(2, event='answer', pcm=b'cd' * 1600)
        self.publish(3, event='answer', pcm=b'ef' * 1600)
        self.publish(3, event='answer')
        self.assertEqual(mic.events.get_nowait(), (0, 'utterance', b'ab' * 1600 + b'cd' * 1600 + b'ef' * 1600))
        self.assertTrue(mic.events.empty())
        mic.close()
        self.assertEqual(self.requests[-1], (63, []))
        self.assertFalse(self.subscriptions)

    def test_cancelled_exit_still_requests_full_mask_with_empty_rules_once(self):
        from botbuddy.integrations.primebot.robot_audio import CANCEL
        mic = self.microphone('q1')
        calls = []
        def restore(client, request, *, cancellable):
            calls.append((request.mask, list(request.rules), cancellable))
        with patch.object(mic.robot, 'call', side_effect=restore):
            CANCEL.set()
            try:
                mic.close()
                mic.close()
            finally:
                CANCEL.clear()
        self.assertEqual(calls, [(63, [], False)])

    def test_failed_restore_is_visible_and_never_recorded_as_success(self):
        mic = self.microphone()
        self.status = 2
        with self.assertRaisesRegex(AudioError, 'mask=63'):
            mic.close()
        self.assertEqual(self.requests[-1], (63, []))
        self.assertEqual(mic.mask, 3)
        self.assertFalse(self.subscriptions)

    def test_rejected_first_mask_does_not_replace_another_apps_rules_on_cleanup(self):
        self.status = 2
        with self.assertRaises(AudioError):
            self.microphone()
        self.doCleanups()
        self.assertEqual(self.requests, [(3, [])])
        self.assertFalse(self.subscriptions)

    def test_unknown_first_response_also_attempts_restore(self):
        self.status = 0
        with self.assertRaises(AudioError):
            self.microphone()
        self.status = 1
        self.doCleanups()
        self.assertEqual(self.requests, [(3, []), (63, [])])

    def test_unconfirmed_mask_change_stops_future_capture_and_restores_on_exit(self):
        mic = self.microphone()
        self.publish()
        mic.check_health()
        mic.events.get_nowait()
        self.publish(1)
        self.publish(3)
        mic.events.get_nowait()
        mic.idle(0)
        with patch.object(mic.robot, 'call', side_effect=AudioError('响应超时')) as call:
            with self.assertRaises(AudioError):
                mic.listen(0)
            self.publish(1)
            self.publish(3)
            self.assertTrue(mic.events.empty())
            with self.assertRaises(AudioError):
                mic.check_health()
            call.assert_called_once()
        mic.close()
        self.assertEqual(self.requests[-1], (63, []))

    def test_noise_or_replayed_wake_cannot_reopen_expired_window(self):
        mic = self.microphone()
        self.publish(event='kw1')
        mic.check_health()
        mic.events.get_nowait()
        self.now = 129
        self.publish(1)
        self.publish(3)
        mic.events.get_nowait()
        mic.idle(0)
        self.now = 131
        mic.listen(0, reset_deadline=False)
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.publish(event='kw1', stamp=0)
        mic.check_health()
        self.assertTrue(mic.events.empty())
        self.assertEqual(self.requests[-1], (3, []))

    def test_processing_and_playback_cannot_keep_silence_window_open(self):
        mic = self.microphone()
        self.publish()
        mic.check_health()
        mic.events.get_nowait()
        self.now = 112
        self.publish(1)
        self.publish(3)
        generation, kind, _ = mic.events.get_nowait()
        self.assertEqual(kind, 'utterance')
        mic.idle(generation)
        self.assertEqual(self.requests[-1], (3, []))
        self.publish(1)
        self.publish(3)
        self.now = 120
        mic.listen(generation)
        self.assertEqual(self.requests[-1], (7, []))
        self.now = 142
        self.publish(1)
        self.publish(3)
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        mic.listen(generation)
        self.assertEqual(self.requests[-1], (3, []))
        self.assertTrue(mic.events.empty())

    def test_long_task_uses_remaining_window_and_health_loss_prevents_reopening(self):
        mic = self.microphone()
        self.publish()
        mic.check_health()
        self.publish(1)
        self.publish(3)
        mic.idle(0)
        self.now += 29
        self.assertFalse(mic.window_expired())
        self.now += 1
        self.assertTrue(mic.window_expired())
        mic.robot.node.count_publishers = lambda topic: 0
        with self.assertRaises(AudioError):
            mic.check_health()
        with self.assertRaises(AudioError):
            mic.listen(0)
        self.assertEqual(self.requests[-1], (3, []))

    def test_unfinished_legacy_session_blocks_cutoff_writes(self):
        (self.runtime / 'agent_mode.json').write_text('{}')
        with self.assertRaisesRegex(AudioError, 'agent_mode'):
            self.microphone()
        self.assertEqual(self.requests, [])

    def test_incompatible_message_header_cannot_enable_cutoff(self):
        robot = self.robot()
        with patch.dict(sys.modules, {'aimdk_msgs.msg': NS(
                KwsResult=lambda: NS(event_id='', keyword=''), VadResult=self.vad)}):
            mic = CutoffVoiceInput(self.runtime, robot)
            self.addCleanup(mic.close)
            with self.assertRaisesRegex(AudioError, 'KwsResult'):
                mic.start()
        self.assertFalse(self.requests)

    def test_missing_service_definitions_fail_before_writing(self):
        with patch.dict(sys.modules, {'aimdk_msgs.srv': NS(), 'aimdk_msgs.msg': NS()}):
            from botbuddy.integrations.primebot.voice_cutoff import cutoff_types
            with self.assertRaisesRegex(AudioError, 'SetVoiceCutoff'):
                cutoff_types()
        self.assertFalse(self.requests)

    def dialogue(self, inputs, responses, registry=None, **options):
        from botbuddy.config.storage import config_path, write_config
        from botbuddy.core.engine import Context
        from botbuddy.skills.registry import Registry
        from botbuddy.voice.session import serve
        robot = self.robot('q1')
        def spin(seconds=.05, **kwargs):
            if seconds == 0:
                return
            action = next(events)
            if action == 'stop':
                raise KeyboardInterrupt()
            if action == 'timeout':
                self.now += 31
            elif isinstance(action, str):
                self.publish(event=action)
            else:
                self.publish(action)
        events = iter([*inputs, 'stop'])
        robot.spin = spin
        robot.check = lambda: dict(play_service=True, stop_service=True, soc0_ssh_connected=True)
        played = []
        def play(path, on_finished=None, **kwargs):
            played.append(path.read_bytes())
            if on_finished:
                on_finished()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict('os.environ', BOTBUDDY_HOME=str(self.runtime)))
            write_config(config_path('providers.yaml'), {'qianwen': {
                'api_host': 'dashscope.aliyuncs.com', 'api_key': 'fixture'}})
            registry = registry or Registry()
            stack.callback(registry.close)
            stack.enter_context(patch('botbuddy.config.runtime.private_runtime', return_value=self.runtime))
            stack.enter_context(patch('botbuddy.integrations.primebot.device.detect_device',
                                      return_value=NS(series='Q1', sku='fixture', soc_index='0')))
            stack.enter_context(patch('botbuddy.integrations.primebot.robot_audio.connect_soc0'))
            stack.enter_context(patch('botbuddy.integrations.primebot.robot_audio.audio_session',
                                      return_value=contextlib.nullcontext(robot)))
            stack.enter_context(patch('botbuddy.voice.audio.AudioOutput',
                                     return_value=NS(play=play, close=lambda: None, ensure_idle=lambda: None)))
            opener = stack.enter_context(patch('urllib.request.build_opener'))
            http = opener.return_value.open
            http.side_effect = [io.BytesIO(r if isinstance(r, bytes) else json.dumps(r).encode()) for r in responses]
            with self.assertRaises(KeyboardInterrupt):
                serve(registry, Context(), sdk_bridge='off', **options)
        return played, [call.args[0] for call in http.call_args_list]

    def test_default_session_only_uses_omni_and_mandarin_without_asr_config(self):
        from test_tts import tts_fixture
        wav, result = tts_fixture()
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': '你好。'}}]}
        played, requests = self.dialogue(['wake', 1, 3], [answer, result, wav])
        first, second, download = requests
        self.assertIn('普通话', json.loads(first.data)['messages'][0]['content'])
        self.assertNotIn('language_hints', json.loads(second.data)['input'])
        self.assertEqual(played, [wav])
        self.assertEqual([mask for mask, _ in self.requests], [3, 7, 3, 7, 63])

    def test_exclusive_release_invalidates_old_callbacks_and_expired_answers(self):
        mic = self.microphone()
        self.publish()
        mic.check_health()
        self.publish(1)
        self.publish(3)
        mic.idle(0)
        generation = mic.suspend_interaction(0)
        self.assertTrue(mic.events.empty())
        self.now += 31
        mic.listen(0)
        mic.wait_for_listening(generation)
        self.assertEqual(mic.phase, 'exclusive')
        self.assertTrue(mic.window_expired())
        current = mic.reset_interaction(generation)
        mic.listen(generation)
        self.assertEqual(mic.phase, 'muted')
        mic.wait_for_listening(current)
        self.assertEqual(mic.phase, 'waiting')
        self.assertEqual(self.requests, [(3, []), (7, []), (3, []), (3, [])])

    def test_bad_or_incomplete_segments_do_not_extend_silence_deadline(self):
        mic = self.microphone()
        self.publish()
        mic.check_health()
        mic.events.get_nowait()
        self.publish(3)
        self.publish(1, pcm=b'')
        self.publish(3, pcm=b'xx')
        self.publish(1, pcm=bytes(32000 * 15))
        self.publish(3)
        self.publish(1)
        self.now += 4
        mic.check_health()
        self.publish(3)
        self.assertIsNone(mic.buffer)
        self.assertTrue(mic.events.empty())
        self.now = 130
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.assertEqual(self.requests[-1], (3, []))

    def test_host_reasserts_keyword_only_after_exclusive_child_even_if_cached(self):
        mic = self.microphone()
        generation = mic.suspend_interaction(0)
        self.publish()
        self.publish(1)
        self.publish(3)
        self.assertTrue(mic.events.empty())
        generation = mic.reset_interaction(generation)
        self.assertEqual(self.requests, [(3, []), (3, [])])
        mic.wait_for_listening(generation)
        self.assertTrue(mic.events.empty())
        mic.close()
        self.assertEqual(self.requests[-1], (63, []))

    def test_session_wake_wav_response_standby_and_cleanup(self):
        from test_tts import tts_fixture
        wav, result = tts_fixture()
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': '你好呀。'}}]}
        played, requests = self.dialogue([1, 3, None, 1, 3, 'timeout', 1, 3], [answer, result, wav], dialect='yue')
        self.assertEqual(played, [wav])
        self.assertEqual([mask for mask, _ in self.requests], [3, 7, 3, 7, 3, 63])
        first, second, download = requests
        self.assertEqual(json.loads(first.data)['messages'][-1]['content'][0]['type'], 'input_audio')
        self.assertEqual(json.loads(second.data)['input']['language_hints'], ['zh-yue'])
        self.assertIsNone(download.get_header('Authorization'))

    def test_foreign_confirmation_is_translated_without_audio_tools_or_execution(self):
        from test_tts import tts_fixture
        from test_voice import VoiceRegistry
        registry = VoiceRegistry()
        light = registry.load('yeelight')
        light.confirmation.side_effect = lambda *args: '打开餐桌灯'
        def tool(identifier, name, args):
            call = {'type': 'function', 'id': identifier, 'function': {'name': name, 'arguments': json.dumps(args)}}
            return {'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [call]}}]}
        task = dict(id='light', skill='yeelight', action='set_power', after=[],
                    args=dict(power=True, scope='device', room='', device='餐桌灯'))
        wav, result = tts_fixture()
        text = 'Да включа ли лампата 餐桌灯? Кажете „Потвърждавам“ или „Отказ“.'
        played, requests = self.dialogue(['kw1', 1, 3], [
            tool('read', 'read_skill_file', dict(skill='yeelight', path='SKILL.md')),
            tool('run', 'execute_tasks', {'tasks': [task]}),
            {'choices': [{'finish_reason': 'stop', 'message': {'content': text}}]}, result, wav,
        ], registry, dialect='bg')
        self.assertEqual(played, [wav])
        body = json.loads(requests[2].data)
        self.assertNotIn('tools', body)
        self.assertIn('保加利亚语', body['messages'][0]['content'])
        self.assertIn('餐桌灯', body['messages'][1]['content'])
        self.assertEqual(json.loads(requests[3].data)['input']['text'], text)
        light.run.assert_not_called()

    def test_confirmation_expires_with_wake_and_never_uses_skill_arguments_as_user_words(self):
        from test_tts import tts_fixture
        from test_voice import VoiceRegistry
        registry = VoiceRegistry()
        light = registry.load('yeelight')
        light.confirmation.side_effect = lambda *args: '打开餐桌灯'
        def tool(identifier, name, args):
            call = {'type': 'function', 'id': identifier, 'function': {'name': name, 'arguments': json.dumps(args)}}
            return {'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [call]}}]}
        task = dict(id='light', skill='yeelight', action='set_power', after=[],
                    args=dict(power=True, scope='device', room='', device='餐桌灯'))
        wav, result = tts_fixture()
        played, requests = self.dialogue(['kw1', 1, 3, 'timeout', 'kw2', 1, 3], [
            tool('read', 'read_skill_file', dict(skill='yeelight', path='SKILL.md')),
            tool('run', 'execute_tasks', {'tasks': [task]}), result, wav,
            tool('noise', 'voice_control', dict(words='无有效语音')),
        ], registry, dialect='yue')
        self.assertEqual(played, [wav])
        self.assertEqual(light.confirmation.call_args.args[2], '')
        question = json.loads(requests[2].data)['input']['text']
        self.assertIn('餐桌灯', question)
        self.assertIn('请讲', question)
        latest = json.loads(requests[-1].data)
        controls = next(t['function'] for t in latest['tools'] if t['function']['name'] == 'voice_control')
        self.assertNotIn('确认', controls['parameters']['properties']['words']['enum'])
        self.assertEqual(len(latest['messages']), 2)
        light.run.assert_not_called()
