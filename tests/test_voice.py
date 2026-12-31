"""语音会话、原厂监听、名称确认和资源交还。"""
import unittest
from types import SimpleNamespace
from botbuddy.integrations.primebot.voice_cutoff import CutoffVoiceInput
import contextlib
import copy
from pathlib import Path
from botbuddy.core.engine import Context, execute, CleanupUnconfirmed
from botbuddy.skills.registry import Registry
from botbuddy.integrations.primebot.robot_audio import AudioError
from botbuddy.integrations.primebot.native_media import NativeMedia
import json
from unittest.mock import Mock, patch
from botbuddy.core.grounding import confirmation_for
from botbuddy.providers.errors import ProviderNetworkError, TtsNetworkError
from botbuddy.voice.speech_cache import NETWORK_ERROR_PROMPT

QUIET_PCM = b'\x01\x00\xff\xff' * 1600  # 200 毫秒微弱非零信号，模拟已分好的语音。


class VoiceRegistry(Registry):
    """固定语音契约，不加载真实技能、账号配置或设备接口。"""
    def __init__(self):
        light_fields = dict(power={'type': 'boolean'}, scope={'type': 'string'},
                            room={'type': 'string'}, device={'type': 'string'})
        self.skills = {
            'yeelight': {'name': 'yeelight', 'description': '测试灯控', 'actions': {
                'set_power': {'parameters': light_fields, 'resources': ['lights']}}},
            'diangetai': {'name': 'diangetai', 'description': '测试音乐', 'actions': {
                'play': {'parameters': {'artist': {'type': 'string'}, 'song': {'type': 'string'}},
                         'resources': ['speaker']}}},
        }
        self.modules = {}
        self.check_resources = Mock()
        self.prepare_voice = Mock()
        for name in self.skills:
            self.modules[name] = SimpleNamespace(
                validate=Mock(), preflight=Mock(), run=Mock(),
                describe=(lambda action, args: '正在' + ('打开' if args['power'] else '关闭')
                          + (args['device'] or args['room'] or '全屋灯')) if name == 'yeelight'
                         else lambda action, args: '正在播放' + (args['song'] or args['artist']),
                confirmation=Mock(side_effect=lambda action, args, text, snapshot:
                                  '打开天际线灯' if text == '打开天气限灯' else None))

    def read_file(self, name, relative='SKILL.md'):
        return {'instructions': '语音测试技能', 'actions': self.skills[name]['actions']}


class DialogueTests(unittest.TestCase):
    def test_acknowledgement_precedes_write_and_verified_result_follows(self):
        registry = VoiceRegistry()
        events = []
        proposal = {'reply': '', 'tasks': [{'id': 'light', 'skill': 'yeelight', 'action': 'set_power',
            'args': {'power': True, 'scope': 'device', 'room': '', 'device': '餐桌灯'}, 'after': []}]}
        def run(*args):
            events.append('write-and-verify')
            return {'status': 'success', 'message': '餐桌灯已打开。'}
        with patch.object(registry.load('yeelight'), 'run', side_effect=run):
            execute(proposal, registry, Context(), events.append)
        self.assertTrue(events[0].startswith(('好的，', '收到，', '明白，')))
        self.assertIn('正在打开餐桌灯', events[0])
        self.assertEqual(events[1:], ['write-and-verify', '餐桌灯已打开。'])

    def prompt_player(self):
        """使用实际提示音播放器，在送到设备前替换媒体服务。"""
        player = NativeMedia.__new__(NativeMedia)
        player.robot = Mock()
        player.submitted = False
        player.start, player.poll, player.stop = Mock(), Mock(return_value=True), Mock()
        return player

    def test_native_rate_file_is_played_in_place(self):
        """16 kHz 缓存可直接交给原厂，原文件在播报后仍能重复使用。"""
        import tempfile
        from botbuddy.voice.audio_format import wav_16k
        player = self.prompt_player()
        data = wav_16k(bytes(16000))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'prompt.wav'
            path.write_bytes(data)
            player.play(path)
            player.start.assert_called_once_with(path, .5)
            self.assertEqual(path.read_bytes(), data)

    def test_immediate_answer_during_audio_cleanup_needs_no_wake(self):
        node = SimpleNamespace(get_clock=lambda: SimpleNamespace(now=lambda: SimpleNamespace(nanoseconds=1)))
        mic = CutoffVoiceInput(None, SimpleNamespace(node=node))
        mic.set_vad = Mock()
        mic.deadline = float('inf')
        player = self.prompt_player()
        def answer():
            """刚收到播放结束反馈就接话，此时播放锁尚未释放。"""
            mic.listen(0)
            for state in (1, 3):
                mic.on_audio(SimpleNamespace(event_id='turn', vad_state=state,
                    header=SimpleNamespace(stamp=SimpleNamespace(sec=0, nanosec=2)),
                    pcm=QUIET_PCM))
        path = Path(__file__).resolve().parents[1] / 'resource/voice/network-error.wav'
        player.play(path, on_finished=answer)
        self.assertIsNotNone(mic.buffer)
        mic.last_health_check = mic.last_packet_at
        with patch('time.monotonic', return_value=mic.last_packet_at + .45):
            mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'utterance')
        self.assertIsNone(mic.wake)

    def test_failed_playback_does_not_open_answer_window(self):
        player = self.prompt_player()
        opened = []
        player.poll.side_effect = AudioError('failed')
        path = Path(__file__).resolve().parents[1] / 'resource/voice/network-error.wav'
        with self.assertRaises(AudioError):
            player.play(path, on_finished=lambda: opened.append(True))
        player.stop.assert_called_once()
        self.assertEqual(opened, [])

    def dialogue(self, inputs, proposals, result=None, bridge=None, agent_messages=None, tool='yeelight',
                 executor=None, trace=None, prepare_error=None, ros_callbacks=None,
                 robot_series='T1', on_wait=None,
                 on_idle=None, on_plan=None, on_prepare=None, cancel_check=None, registry=None, simulate=True,
                 on_play=None, ensure_audio_idle=None):
        import tempfile
        from botbuddy.voice.session import serve
        registry = registry or VoiceRegistry()
        trace = [] if trace is None else trace
        def prepare_voice(context):
            trace.append(('prepare_voice', context.runtime.is_dir()))
            if prepare_error:
                raise prepare_error
        registry.prepare_voice.side_effect = prepare_voice
        node = SimpleNamespace(get_clock=lambda: SimpleNamespace(now=lambda: SimpleNamespace(nanoseconds=1)))
        checking_playback = [False]
        def spin(seconds=.05, **kwargs):
            if checking_playback[0]:
                trace.append(('playback_checkpoint_wait', seconds))
            if ros_callbacks:
                ros_callbacks.pop(0)()
        robot = SimpleNamespace(node=node, spin=spin)
        answers = iter(inputs)
        def play(text, on_finished=None):
            trace.append(('tts', text))
            if on_play:
                on_play(text)
            if on_finished:
                on_finished()
        def audio_output(checkpoint):
            def checked_play(text, on_finished=None, on_started=None):
                """模拟播放线程的非阻塞检查和本段开始通知。"""
                checking_playback[0] = True
                try:
                    checkpoint()
                finally:
                    checking_playback[0] = False
                if on_started:
                    on_started()
                return play(text, on_finished=on_finished)
            return SimpleNamespace(prepare=lambda host: None, play=checked_play, close=lambda: None,
                                   ensure_idle=ensure_audio_idle or (lambda: None))
        microphones = []
        class Microphone(CutoffVoiceInput):
            def prepare(self):
                """对话测试直接送入事件，无需连接原厂。"""
            def start(self):
                self.request = SimpleNamespace(MASK_VAD=7)
                self.set_mask = Mock()
                self.set_vad = Mock()
                microphones.append(self)
                self.wait_for_listening(self.generation)
            def check_health(self):
                pass
            def idle(self, generation):
                super().idle(generation)
                if on_idle:
                    on_idle()
            def reset_interaction(self, generation):
                generation = super().reset_interaction(generation)
                trace.append(('interaction_generation', generation))
                return generation
            def wait_for_listening(self, generation):
                super().wait_for_listening(generation)
                trace.append(('waiting', self.phase))
                if on_wait:
                    on_wait(self, trace)
                self.deadline = float('inf')
                self.phase = 'muted'
                self.emit('native_listening')
                self.listen(generation)
            def listen(self, generation, **kwargs):
                trace.append(('listen', generation))
                super().listen(generation, **kwargs)
                # 在最后一句提示播放完成时立即送来回答；没有 wake/state 事件。
                for state in (1, 3):
                    self.on_audio(SimpleNamespace(event_id='turn', vad_state=state,
                        header=SimpleNamespace(stamp=SimpleNamespace(sec=0, nanosec=2)),
                        pcm=QUIET_PCM))
                if self.buffer is not None:
                    self.finish_utterance()
        def plan_audio(pcm, registry, config, history, skill_context, context, *, confirming, allow_followup, on_new_request):
            from botbuddy.core.planner import Proposal, plan_audio as real_plan_audio
            self.assertEqual(pcm, QUIET_PCM * 2)
            try:
                text = next(answers)
            except StopIteration:
                raise SystemExit('测试模拟的录音已用完')
            trace.append(('voice_input', text))
            if isinstance(text, BaseException):
                raise text
            if not text.strip() or text in ('退出助手', '退出语音助手') or (confirming and text in ('确认', '取消')):
                return Proposal({'reply': '', 'tasks': []}, None, control=text.strip() or '无有效语音')
            if text == '打开天气限灯':
                guard = registry.load('yeelight').confirmation
                guard.side_effect = None
                guard.return_value = '打开天际线灯'
            if agent_messages is not None:
                return real_plan_audio(pcm, registry, config, history, skill_context, context,
                                       confirming=confirming, allow_followup=allow_followup,
                                       on_new_request=on_new_request)
            return planner(text, registry, config, history)
        def prepare(text):
            if on_prepare:
                on_prepare(text)
            return text
        def run(*args):
            trace.append(('execute', args[1]))
            return result or {'status': 'success', 'message': '天际线灯已打开。'}
        snapshot = {'yeelight': {'status': 'success', 'rooms': ['客厅'],
                     'devices': [{'name': '天际线灯', 'room': '客厅'}]}}
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            patches = {
                'botbuddy.integrations.primebot.device.detect_device': lambda: SimpleNamespace(
                    series=robot_series, sku='T1-2X' if robot_series == 'T1' else 'Q1-1X', soc_index='0'),
                'botbuddy.integrations.primebot.voice_cutoff.CutoffVoiceInput': Microphone,
                'botbuddy.voice.audio.AudioOutput': audio_output,
                'botbuddy.integrations.primebot.robot_audio.audio_session': lambda _: contextlib.nullcontext(robot),
                'botbuddy.integrations.primebot.robot_audio.check_cancel': cancel_check or (lambda: None),
                'botbuddy.integrations.primebot.voice_cutoff.cutoff_types': lambda: None,
                'botbuddy.config.models.load_voice_models': lambda dialect: (
                    {'provider': 'qianwen', 'model': 'test-only', 'dialect': '普通话'}, {}),
                'botbuddy.voice.session.plan_audio': plan_audio,
                'botbuddy.config.runtime.private_runtime': lambda: Path(directory),
                'botbuddy.voice.session.SpeechCache': lambda _, config: SimpleNamespace(
                    prepare=prepare, fetch=lambda text: (prepare(text), None), store=lambda path, data: path),
            }
            for name, value in patches.items():
                stack.enter_context(patch(name, value))
            if executor is not None:
                stack.enter_context(patch('botbuddy.voice.session.execute',
                    side_effect=lambda *args, **kwargs: executor(*args, microphone=microphones[0],
                                                                  trace=trace, **kwargs)))
            if bridge:
                stack.enter_context(patch('botbuddy.integrations.primebot.sdk_bridge.SdkBridge', return_value=bridge))
            stack.enter_context(patch.object(registry, 'planning_context', return_value=snapshot))
            stack.enter_context(patch.object(registry.load(tool), 'run', side_effect=run))
            plans = iter(proposals)
            class Planned(dict):
                control = ''
            def propose(*args, **kwargs):
                trace.append(('planning_history', copy.deepcopy(args[3])))
                if on_plan:
                    on_plan()
                proposal = next(plans)
                if isinstance(proposal, BaseException):
                    raise proposal
                return Planned(proposal)
            if agent_messages is None:
                planner = Mock(side_effect=propose)
            else:
                messages = iter(agent_messages)
                planner = stack.enter_context(patch('botbuddy.core.planner.chat', side_effect=lambda *args: next(messages)))
            serve(registry, Context(simulate=simulate), sdk_bridge='botbuddy' if bridge else 'off')
            return trace, planner.call_args_list

    def test_playback_checkpoints_do_not_wait_on_the_host_executor(self):
        trace, _ = self.dialogue(['你好', '退出语音助手'], [{'reply': '你好。', 'tasks': []}])
        # 退出没有结束回调，普通回答有结束回调；两条播放分支均不得延迟媒体反馈。
        self.assertEqual([value for kind, value in trace if kind == 'playback_checkpoint_wait'], [0, 0])

    def test_successful_exclusive_application_asks_once_after_resource_verification(self):
        for reason in ('inactivity', 'exit'):
            registry = VoiceRegistry()
            registry.skills['diangetai']['actions']['play']['interaction'] = 'exclusive'
            proposal = {'reply': '', 'tasks': [{'id': 'game', 'skill': 'diangetai', 'action': 'play',
                        'args': {'artist': '', 'song': '交互应用测试'}, 'after': []}]}
            trace = []
            registry.load('diangetai')._verify = Mock(side_effect=lambda context: trace.append(('verified', True)))
            message = '成语接龙因两分钟无回应结束。' if reason == 'inactivity' else '成语接龙已结束。'
            with self.subTest(reason=reason), patch('botbuddy.voice.session.continue_plan') as continuation:
                self.dialogue(['开始游戏', '退出语音助手'], [proposal], registry=registry, trace=trace,
                    tool='diangetai', simulate=False,
                    result={'status': 'success', 'message': message, 'reason': reason, 'resources_released': True})
                spoken = [event[1] for event in trace if event[0] == 'tts']
                self.assertNotIn(message, spoken)
                self.assertEqual(spoken.count('接下来，你还想让我帮你做些什么呢？'), 1)
                self.assertEqual(len(spoken), 3)  # 开始任务、交接提问、显式退出 Buddy。
                self.assertIn('交互应用测试', spoken[0])
                self.assertLess(trace.index(('verified', True)), trace.index(('interaction_generation', 2)))
                self.assertLess(trace.index(('interaction_generation', 2)), trace.index(('tts', '接下来，你还想让我帮你做些什么呢？')))
                self.assertLess(trace.index(('tts', '接下来，你还想让我帮你做些什么呢？')), trace.index(('listen', 2)))
                registry.load('diangetai')._verify.assert_called_once()
                continuation.assert_not_called()
                self.assertEqual([event[1] for event in trace if event[0] == 'voice_input'], ['开始游戏', '退出语音助手'])

    def test_unsuccessful_exclusive_application_keeps_result_and_retry_prompt(self):
        for status in ('failed', 'clarification_required', 'auth_required'):
            registry = VoiceRegistry()
            registry.skills['diangetai']['actions']['play']['interaction'] = 'exclusive'
            registry.load('diangetai')._verify = Mock()
            proposal = {'reply': '', 'tasks': [{'id': 'game', 'skill': 'diangetai', 'action': 'play',
                        'args': {'artist': '', 'song': '交互应用测试'}, 'after': []}]}
            with self.subTest(status=status):
                trace, _ = self.dialogue(['开始游戏', '退出语音助手'], [proposal], registry=registry,
                    tool='diangetai', simulate=False,
                    result={'status': status, 'message': '应用尚未完成，请检查配置。', 'resources_released': True})
                spoken = [event[1] for event in trace if event[0] == 'tts']
                self.assertIn('应用尚未完成，请检查配置。', spoken)
                self.assertIn('接下来，你还想让我帮你做些什么呢？', spoken)
                registry.load('diangetai')._verify.assert_called_once()

    def test_handoff_reuses_host_cleanup_confirmation_without_second_status_process(self):
        registry = VoiceRegistry()
        registry.skills['diangetai']['actions']['play']['interaction'] = 'exclusive'
        skill = registry.load('diangetai')
        skill.take_cleanup_confirmation = Mock(return_value=True)
        skill._verify = Mock()
        proposal = {'reply': '', 'tasks': [{'id': 'game', 'skill': 'diangetai', 'action': 'play',
                    'args': {'artist': '', 'song': '交互应用测试'}, 'after': []}]}
        self.dialogue(['开始游戏', '退出语音助手'], [proposal], registry=registry,
                      tool='diangetai', simulate=False,
                      result={'status': 'success', 'message': '已结束。'})
        skill.take_cleanup_confirmation.assert_called_once()
        skill._verify.assert_not_called()

    def test_exclusive_application_keeps_host_muted_then_accepts_only_a_new_request(self):
        registry = VoiceRegistry()
        registry.skills['diangetai']['actions']['play']['interaction'] = 'exclusive'
        bridge = Mock()
        bridge.service_name = '/botbuddy/PlayTts'
        proposal = {'reply': '', 'tasks': [{'id': 'game', 'skill': 'diangetai', 'action': 'play',
                    'args': {'artist': '', 'song': '交互应用测试'}, 'after': []}]}
        calls = []
        def executor(proposal, registry, context, announce, checkpoint, microphone, trace, cleanup_checkpoint):
            calls.append(proposal['tasks'][0]['id'])
            if calls[-1] != 'game':
                return {'light': {'status': 'success', 'message': '灯已打开'}}
            self.assertTrue(bridge.busy)
            self.assertEqual((microphone.phase, microphone.generation), ('exclusive', 1))
            for _ in range(3):
                for state in (1, 3):
                    microphone.on_audio(SimpleNamespace(event_id='turn', vad_state=state,
                        header=SimpleNamespace(stamp=SimpleNamespace(sec=0, nanosec=2)), pcm=b'\0' * 6400))
                checkpoint()
            self.assertTrue(microphone.events.empty())
            self.assertEqual([event[1] for event in trace if event[0] == 'voice_input'], ['开始游戏'])
            microphone.events.put((1, 'utterance', b'late game answer'))
            microphone.buffer = bytearray(b'late partial answer')
            def verify(context):
                self.assertEqual((microphone.phase, microphone.generation), ('exclusive', 1))
                self.assertFalse(microphone.events.empty())
                trace.append(('resources_released', True))
            registry.load('diangetai')._verify = Mock(side_effect=verify)
            return {'game': {'status': 'success', 'message': '游戏已结束'}}
        from botbuddy.core.planner import continue_plan
        with patch('botbuddy.voice.session.continue_plan', wraps=continue_plan) as continuation:
            trace, planned = self.dialogue(['开始游戏', '打开天际线灯', '退出语音助手'],
                [proposal, self.proposal()], executor=executor, registry=registry, bridge=bridge, simulate=False)
        self.assertEqual(calls, ['game', 'light'])
        self.assertEqual(len(planned), 2)
        self.assertEqual(continuation.call_count, 1)
        self.assertEqual(continuation.call_args.args[0]['tasks'][0]['skill'], 'yeelight')
        self.assertLess(trace.index(('resources_released', True)), trace.index(('listen', 2)))
        self.assertEqual([event[1] for event in trace if event[0] == 'voice_input'],
                         ['开始游戏', '打开天际线灯', '退出语音助手'])
        registry.load('diangetai')._verify.assert_called_once()

    def test_exclusive_cleanup_failure_keeps_host_alive_until_explicit_shutdown(self):
        for failure in ('execute', 'status'):
            registry = VoiceRegistry()
            registry.skills['diangetai']['actions']['play']['interaction'] = 'exclusive'
            registry.load('diangetai')._verify = Mock(side_effect=CleanupUnconfirmed('尚未释放'))
            proposal = {'reply': '', 'tasks': [{'id': 'game', 'skill': 'diangetai', 'action': 'play',
                        'args': {'artist': '', 'song': '交互应用测试'}, 'after': []}]}
            trace, microphones = [], []
            def executor(*args, microphone, **kwargs):
                microphones.append(microphone)
                if failure == 'execute':
                    raise CleanupUnconfirmed('尚未释放')
                return {'game': {'status': 'success', 'message': '整局结束'}}
            def shutdown_after_retry():
                if registry.load('diangetai')._verify.call_count >= 2:
                    self.assertFalse(microphones[0].closed.is_set())
                    self.assertEqual(microphones[0].phase, 'exclusive')
                    raise KeyboardInterrupt()
            with self.subTest(failure=failure), self.assertRaises(KeyboardInterrupt), \
                    patch('botbuddy.voice.session.INTERACTION_RECOVERY_INTERVAL', 0):
                self.dialogue(['开始游戏'], [proposal], executor=executor, registry=registry,
                              trace=trace, simulate=False, cancel_check=shutdown_after_retry)
            self.assertEqual(microphones[0].generation, 1)
            self.assertNotIn(('tts', '接下来，你还想让我帮你做些什么呢？'), trace)
            self.assertNotIn(('listen', 2), trace)

    def test_exclusive_cleanup_retry_recovers_then_accepts_a_new_skill(self):
        for failure in ('execute', 'status'):
            registry = VoiceRegistry()
            registry.skills['diangetai']['actions']['play']['interaction'] = 'exclusive'
            proposal = {'reply': '', 'tasks': [{'id': 'game', 'skill': 'diangetai', 'action': 'play',
                        'args': {'artist': '', 'song': '交互应用测试'}, 'after': []}]}
            trace, microphones, attempts = [], [], []
            def verify(context, *, recover=False):
                self.assertEqual(microphones[0].phase, 'exclusive')
                self.assertEqual([v for k, v in trace if k == 'voice_input'], ['开始游戏'])
                attempts.append(recover)
                if len(attempts) == 1:
                    raise CleanupUnconfirmed('清理暂未完成')
                trace.append(('recovered', True))
            registry.load('diangetai')._verify = Mock(side_effect=verify)
            def executor(plan, registry, context, announce, microphone, **kwargs):
                if plan['tasks'][0]['id'] != 'game':
                    trace.append(('new_skill', True))
                    return {'light': {'status': 'success', 'message': '灯已打开'}}
                microphones.append(microphone)
                microphone.events.put((microphone.generation, 'utterance', b'old game answer'))
                if failure == 'execute':
                    context.cancelled.set()
                    raise CleanupUnconfirmed('游戏异常退出，设备清理未确认')
                return {'game': {'status': 'success', 'message': '整局结束'}}
            with self.subTest(failure=failure), patch('botbuddy.voice.session.INTERACTION_RECOVERY_INTERVAL', 0):
                self.dialogue(['开始游戏', '打开天际线灯', '退出语音助手'], [proposal, self.proposal()],
                              executor=executor, registry=registry, trace=trace, simulate=False)
            self.assertEqual(attempts, [failure == 'execute', True])
            self.assertLess(trace.index(('recovered', True)), trace.index(('listen', 2)))
            self.assertLess(trace.index(('listen', 2)), trace.index(('new_skill', True)))
            self.assertEqual([v for k, v in trace if k == 'voice_input'], ['开始游戏', '打开天际线灯', '退出语音助手'])

    def test_exclusive_failure_verifies_release_before_new_generation_and_error_prompt(self):
        registry = VoiceRegistry()
        registry.skills['diangetai']['actions']['play']['interaction'] = 'exclusive'
        trace = []
        registry.load('diangetai')._verify = Mock(side_effect=lambda context: trace.append(('verified', True)))
        proposal = {'reply': '', 'tasks': [{'id': 'game', 'skill': 'diangetai', 'action': 'play',
                    'args': {'artist': '', 'song': '交互应用测试'}, 'after': []}]}
        def executor(*args, **kwargs):
            raise RuntimeError('game failure after cleanup')
        self.dialogue(['开始游戏', '退出语音助手'], [proposal], executor=executor, registry=registry,
                      trace=trace, simulate=False)
        self.assertLess(trace.index(('verified', True)), trace.index(('listen', 2)))
        self.assertEqual(sum(event == ('verified', True) for event in trace), 1)

    def test_omni_network_failure_uses_offline_notice_and_suppresses_repeats(self):
        trace, calls = self.dialogue([ProviderNetworkError(), ProviderNetworkError(), '退出语音助手'], [])
        self.assertEqual([event[1] for event in trace if event[0] == 'tts'],
                         [NETWORK_ERROR_PROMPT, '语音助手已退出。'])
        self.assertEqual(calls, [])

    def test_noise_does_not_speak_publish_or_execute(self):
        bridge = Mock()
        bridge.service_name = '/botbuddy/PlayTts'
        trace, calls = self.dialogue(['', '  ', '你好', '退出语音助手'],
                                    [{'reply': '你好。', 'tasks': []}], bridge=bridge)
        self.assertEqual([event[1] for event in trace if event[0] == 'tts'],
                         ['你好。', '语音助手已退出。'])
        self.assertEqual([call.args[0] for call in calls], ['你好'])

    def test_noise_preserves_pending_confirmation(self):
        trace, calls = self.dialogue(['打开天气限灯', '', '确认', '退出语音助手'], [self.proposal()])
        self.assertEqual(len(calls), 1)
        self.assertEqual(sum(event[0] == 'execute' for event in trace), 1)
        self.assertFalse(any(event[0] == 'tts' and event[1].startswith('本轮未能完整完成')
                             for event in trace))

    def test_llm_network_failure_uses_notice_and_accepts_next_turn(self):
        trace, calls = self.dialogue(['你好', '退出语音助手'], [ProviderNetworkError()])
        self.assertEqual(sum(event == ('tts', NETWORK_ERROR_PROMPT) for event in trace), 1)
        self.assertEqual(len(calls), 1)

    def test_business_tts_network_failure_uses_offline_notice(self):
        def prepare(text):
            if text == '你好。':
                raise TtsNetworkError()
        trace, _ = self.dialogue(['你好', '退出语音助手'], [{'reply': '你好。', 'tasks': []}], on_prepare=prepare)
        self.assertEqual([event[1] for event in trace if event[0] == 'tts'],
                         [NETWORK_ERROR_PROMPT, '语音助手已退出。'])

    def test_skill_acknowledgement_network_failure_announces_after_task_cleanup(self):
        def prepare(text):
            if text.startswith(('好的，', '收到，', '明白，')):
                raise TtsNetworkError()
        trace, _ = self.dialogue(['播放小星星', '退出语音助手'], [self.proposal()], on_prepare=prepare)
        self.assertEqual(sum(event == ('tts', NETWORK_ERROR_PROMPT) for event in trace), 1)
        self.assertFalse(any(event[0] == 'execute' for event in trace))

    def test_interrupted_exclusive_acknowledgement_recovers_and_accepts_retry(self):
        registry = VoiceRegistry()
        registry.skills['diangetai']['actions']['play']['interaction'] = 'exclusive'
        trace = []
        registry.load('diangetai')._verify = Mock(
            side_effect=lambda context: trace.append(('verified_cancelled', context.cancelled.is_set())))
        proposal = {'reply': '', 'tasks': [{'id': 'game', 'skill': 'diangetai', 'action': 'play',
                    'args': {'artist': '', 'song': '交互应用测试'}, 'after': []}]}
        interrupted = []
        def play(text):
            if text.startswith(('好的，', '收到，', '明白，')) and not interrupted:
                interrupted.append(text)
                raise AudioError('原厂音频提前停止或播放失败。')
        self.dialogue(['开始游戏', '开始游戏', '退出语音助手'], [proposal, proposal],
                      registry=registry, trace=trace, tool='diangetai', simulate=False, on_play=play)
        error_prompt = next(event for event in trace if event[0] == 'tts' and event[1].startswith('本轮未能完整完成'))
        self.assertLess(trace.index(('verified_cancelled', True)), trace.index(error_prompt))
        self.assertLess(trace.index(error_prompt), trace.index(('listen', 2)))
        self.assertEqual(sum(event[0] == 'execute' for event in trace), 1)
        self.assertIn(('verified_cancelled', False), trace)
        self.assertIn(('tts', '接下来，你还想让我帮你做些什么呢？'), trace)
        self.assertIn(('tts', '语音助手已退出。'), trace)

    def test_interrupted_acknowledgement_with_unreleased_resources_does_not_resume(self):
        registry = VoiceRegistry()
        trace, blocked = [], []
        def check_resources(context, resources):
            if context.cancelled.is_set():
                blocked.append(context)
                raise CleanupUnconfirmed('扬声器尚未释放')
        registry.check_resources.side_effect = check_resources
        def play(text):
            if text.startswith(('好的，', '收到，', '明白，')):
                raise AudioError('原厂音频提前停止或播放失败。')
        with self.assertRaisesRegex(CleanupUnconfirmed, '扬声器尚未释放'):
            self.dialogue(['播放小星星'], [self.proposal()], registry=registry,
                          trace=trace, on_play=play, simulate=False)
        self.assertEqual(len(blocked), 1)
        self.assertFalse(any(event[0] == 'tts' and event[1].startswith('本轮未能完整完成') for event in trace))
        self.assertFalse(any(event[0] == 'execute' for event in trace))

    def test_voice_exit_never_reopens_input_if_goodbye_tts_fails(self):
        trace = []
        def prepare(text):
            if text == '语音助手已退出。':
                raise TtsNetworkError()
        with self.assertRaises(TtsNetworkError):
            self.dialogue(['退出语音助手'], [], trace=trace, on_prepare=prepare)
        self.assertEqual(trace.count(('listen', 0)), 1)
        self.assertNotIn(('tts', NETWORK_ERROR_PROMPT), trace)

    def test_startup_is_silent_before_wake(self):
        trace, _ = self.dialogue(['退出语音助手'], [])
        self.assertEqual([text for event, text in trace if event == 'tts'], ['语音助手已退出。'])
        self.assertLess(trace.index(('waiting', 'waiting')), trace.index(('voice_input', '退出语音助手')))

    def test_sdk_tts_network_failure_uses_offline_notice_and_keeps_session(self):
        bridge = Mock()
        bridge.service_name = '/botbuddy/PlayTts'
        errors = [TtsNetworkError()]
        def drain(*_):
            if errors:
                raise errors.pop()
        bridge.drain.side_effect = drain
        trace, _ = self.dialogue(['退出语音助手'], [], bridge=bridge)
        self.assertEqual(sum(event == ('tts', NETWORK_ERROR_PROMPT) for event in trace), 1)
        self.assertIn(('tts', '语音助手已退出。'), trace)

    def test_generic_error_tts_network_failure_also_uses_offline_notice(self):
        def prepare(text):
            if text.startswith('本轮未能完整完成'):
                raise TtsNetworkError()
        trace, _ = self.dialogue(['你好', '退出语音助手'], [ValueError('invalid')], on_prepare=prepare)
        self.assertEqual(sum(event == ('tts', NETWORK_ERROR_PROMPT) for event in trace), 1)

    def test_value_error_log_identifies_failure_without_credentials_or_audio(self):
        """保留可定位的错误原因，避免把密钥、整段音频或伪造的日志行写进日志。"""
        error = ValueError('无效的语音会话控制指令。\nAuthorization: Bearer sk-test-key '
                           'api_key=secret-value data:audio/wav;base64,' + 'Q' * 500)
        with self.assertLogs('botbuddy.voice.session', level='ERROR') as logs:
            self.dialogue([error, '退出助手'], [])
        line = next(line for line in logs.output if 'TURN_ERROR ValueError' in line)
        self.assertIn('无效的语音会话控制指令。', line)
        for private in ('\n', 'sk-test-key', 'secret-value', 'Q' * 16):
            self.assertNotIn(private, line)

    def test_non_network_provider_error_retains_generic_result(self):
        trace, _ = self.dialogue([ValueError('Omni HTTP 401'), '退出语音助手'], [])
        self.assertFalse(any(event == ('tts', NETWORK_ERROR_PROMPT) for event in trace))
        self.assertTrue(any(event[0] == 'tts' and event[1].startswith('本轮未能完整完成') for event in trace))

    def test_skill_network_result_stops_cloud_return_and_only_announces_once(self):
        result = {'status': 'failed', 'message': NETWORK_ERROR_PROMPT, 'error_code': 'network_unavailable'}
        with patch('botbuddy.voice.session.continue_plan') as continuation:
            trace, _ = self.dialogue(['播放小星星', '退出语音助手'], [self.proposal()], result=result)
        continuation.assert_not_called()
        self.assertEqual(sum(event == ('tts', NETWORK_ERROR_PROMPT) for event in trace), 1)
        self.assertNotIn(('tts', '接下来，你还想让我帮你做些什么呢？'), trace)

    def test_failed_offline_notice_waits_for_native_and_accepts_next_turn(self):
        prepared = []
        def prepare(text):
            prepared.append(text)
            if text == NETWORK_ERROR_PROMPT:
                raise AudioError('本地提示音无法播放')
        trace, _ = self.dialogue([ProviderNetworkError(), '退出语音助手'], [], on_prepare=prepare)
        self.assertEqual(prepared.count(NETWORK_ERROR_PROMPT), 1)
        self.assertEqual(sum(event[0] == 'waiting' for event in trace), 2)
        self.assertIn(('tts', '语音助手已退出。'), trace)

    def test_failed_recovery_prompt_keeps_host_available(self):
        def play(text):
            if text.startswith(('好的，', '收到，', '明白，', '本轮未能完整完成')):
                raise AudioError('原厂音频被打断')
        trace, _ = self.dialogue(['播放小星星', '你好', '退出语音助手'],
                                [self.proposal(), {'reply': '你好。', 'tasks': []}], on_play=play)
        self.assertEqual(sum(event[0] == 'waiting' for event in trace), 2)
        self.assertIn(('tts', '你好。'), trace)
        self.assertIn(('tts', '语音助手已退出。'), trace)

    def test_failed_recovery_prompt_with_unconfirmed_audio_does_not_resume(self):
        def play(text):
            if text.startswith('本轮未能完整完成'):
                raise AudioError('停止未确认')
        idle = Mock(side_effect=[None, CleanupUnconfirmed('停止未确认')])
        trace = []
        with self.assertRaises(CleanupUnconfirmed):
            self.dialogue(['你好'], [ValueError('invalid')], trace=trace,
                          on_play=play, ensure_audio_idle=idle)
        self.assertEqual(trace.count(('waiting', 'waiting')), 1)

    def test_global_exit_during_recovery_prompt_still_exits(self):
        stopped = []
        def play(text):
            if text.startswith('本轮未能完整完成'):
                stopped.append(True)
                raise AudioError('收到退出信号')
        def check():
            if stopped:
                raise AudioError('收到退出信号')
        trace = []
        with self.assertRaisesRegex(AudioError, '退出信号'):
            self.dialogue(['你好'], [ValueError('invalid')], trace=trace, on_play=play, cancel_check=check)
        self.assertEqual(trace.count(('waiting', 'waiting')), 1)

    def test_exit_signal_during_gate_change_prevents_audio_upload(self):
        import threading
        stopped = threading.Event()
        prepared, trace = [], []
        def check():
            if stopped.is_set():
                raise AudioError('收到退出信号')
        with self.assertRaisesRegex(AudioError, '退出信号'):
            self.dialogue(['你好'], [], trace=trace, on_idle=stopped.set,
                          on_prepare=prepared.append, cancel_check=check)
        self.assertFalse(any(event[0] == 'planning_history' for event in trace))
        self.assertEqual(prepared, [])

    def test_exit_signal_after_llm_prevents_cloud_tts_preparation(self):
        import threading
        stopped = threading.Event()
        prepared = []
        def check():
            if stopped.is_set():
                raise AudioError('收到退出信号')
        with self.assertRaisesRegex(AudioError, '退出信号'):
            self.dialogue(['你好'], [{'reply': '你好，请说。', 'tasks': []}], on_plan=stopped.set,
                          on_prepare=prepared.append, cancel_check=check)
        self.assertEqual(prepared, [])

    def test_startup_resource_check_precedes_any_tts(self):
        trace, _ = self.dialogue(['退出语音助手'], [])
        self.assertLess(trace.index(('prepare_voice', True)),
                        trace.index(('waiting', 'waiting')))

    def test_startup_unreleased_resource_blocks_all_tts(self):
        trace = []
        with self.assertRaises(CleanupUnconfirmed):
            self.dialogue([], [], trace=trace, prepare_error=CleanupUnconfirmed('旧播放未确认停止'))
        self.assertEqual(trace, [('prepare_voice', True)])

    def test_startup_waits_for_native_listening_without_self_opening(self):
        trace = []
        def waiting(microphone, events):
            self.assertEqual(microphone.phase, 'waiting')
            self.assertFalse(any(event[0] in ('listen', 'voice_input') for event in events))
            for state in (1, 3):
                microphone.on_audio(SimpleNamespace(event_id='turn', vad_state=state,
                    header=SimpleNamespace(stamp=SimpleNamespace(sec=0, nanosec=2)), pcm=b'\0' * 6400))
            self.assertTrue(microphone.events.empty())
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.dialogue([], [], trace=trace, on_wait=waiting)
        self.assertFalse(any(event[0] == 'tts' for event in trace))
        self.assertFalse(any(event[0] in ('listen', 'voice_input') for event in trace))

    def test_cleanup_checkpoint_pumps_ros_without_playback_or_new_tasks(self):
        callbacks = []
        trace = []
        def executor(proposal, registry, context, announce, checkpoint, microphone, trace, cleanup_checkpoint):
            context.cancelled.set()
            def packet(state):
                def callback():
                    self.assertTrue(context.cancelled.is_set())
                    self.assertEqual(microphone.phase, 'muted')
                    microphone.on_audio(SimpleNamespace(event_id='turn', vad_state=state,
                        header=SimpleNamespace(stamp=SimpleNamespace(sec=0, nanosec=2)), pcm=b'\0' * 6400))
                    trace.append(('cleanup_vad', state))
                return callback
            callbacks.extend([packet(1), packet(3)])
            trace.append(('cleanup', 'start'))
            cleanup_checkpoint()
            cleanup_checkpoint()
            self.assertTrue(microphone.events.empty())
            trace.append(('cleanup', 'complete'))
            raise CleanupUnconfirmed('设备状态未确认')
        with self.assertRaises(CleanupUnconfirmed):
            self.dialogue(['播放小星星'], [self.proposal()], executor=executor,
                          trace=trace, ros_callbacks=callbacks)
        self.assertEqual([event for event in trace if event[0] == 'cleanup_vad'],
                         [('cleanup_vad', 1), ('cleanup_vad', 3)])
        self.assertFalse(any(event[0] == 'tts' for event in trace))
        self.assertEqual([event for event in trace if event[0] == 'voice_input'], [('voice_input', '播放小星星')])

    def test_ordinary_vad_text_does_not_cancel_active_task(self):
        def executor(proposal, registry, context, announce, checkpoint, microphone, trace, cleanup_checkpoint):
            for state in (1, 3):
                microphone.on_audio(SimpleNamespace(event_id='turn', vad_state=state,
                    header=SimpleNamespace(stamp=SimpleNamespace(sec=0, nanosec=2)), pcm=b'\0' * 6400))
            checkpoint()
            trace.append(('continued', context.cancelled.is_set()))
            return {}
        trace, calls = self.dialogue(['播放小星星', '退出语音助手'], [self.proposal()],
                                     executor=executor)
        self.assertIn(('continued', False), trace)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sum(event == ('tts', '接下来，你还想让我帮你做些什么呢？') for event in trace), 1)

    def test_independent_music_completion_reopens_two_rounds_without_wake(self):
        proposal = {'reply': '', 'tasks': [{'id': 'music', 'skill': 'diangetai', 'action': 'play',
                    'args': {'artist': '', 'song': '小星星'}, 'after': []}]}
        trace, calls = self.dialogue(['播放小星星', '再播放一首', '退出语音助手'], [proposal, proposal],
                    result={'status': 'success', 'message': '歌曲播放完毕。'}, tool='diangetai')
        self.assertEqual(len([event for event in trace if event[0] == 'execute']), 2)
        self.assertEqual([event[1] for event in trace if event[0] == 'voice_input'],
                         ['播放小星星', '再播放一首', '退出语音助手'])
        self.assertEqual(len([event for event in trace if event == ('tts', '接下来，你还想让我帮你做些什么呢？')]), 2)

    def test_sdk_bridge_closes_when_dialogue_exits(self):
        from unittest.mock import Mock
        bridge = Mock()
        bridge.service_name = '/botbuddy/PlayTts'
        self.dialogue(['你好', '退出语音助手'], [{'reply': '你好。', 'tasks': []}], bridge=bridge)
        bridge.start.assert_called_once()
        bridge.close.assert_called_once()
        self.assertTrue(bridge.drain.called)

    def test_sdk_start_failure_still_closes_bridge(self):
        from unittest.mock import Mock
        bridge = Mock()
        bridge.start.side_effect = RuntimeError('endpoint conflict')
        with self.assertRaisesRegex(RuntimeError, 'endpoint conflict'):
            self.dialogue([], [], bridge=bridge)
        bridge.close.assert_called_once()

    def proposal(self):
        return {'reply': '', 'tasks': [{'id': 'light', 'skill': 'yeelight', 'action': 'set_power',
            'args': {'power': True, 'scope': 'device', 'room': '', 'device': '天际线灯'}, 'after': []}]}

    def test_explicit_confirmation_executes_saved_plan_without_replanning(self):
        trace, calls = self.dialogue(['打开天气限灯', '确认', '退出语音助手'], [self.proposal()])
        self.assertEqual(len(calls), 1)
        execute_at = next(i for i, item in enumerate(trace) if item[0] == 'execute')
        self.assertLess(trace.index(('voice_input', '确认')), execute_at)
        self.assertTrue(any(k == 'tts' and '请确认：打开天际线灯' in v for k, v in trace[:execute_at]))
        self.assertIn(('tts', '天际线灯已打开。'), trace[execute_at + 1:])

    def test_cancel_does_not_execute_pending_task(self):
        trace, calls = self.dialogue(['打开天气限灯', '取消', '退出语音助手'], [self.proposal()])
        self.assertFalse(any(k == 'execute' for k, _ in trace))
        self.assertEqual(len(calls), 1)

    def test_speech_uses_full_sentences_and_listens_only_after_the_last_part(self):
        """短回复整段播，长回复在句末切分，不能在两段之间打开麦克风。"""
        first = '今天上午可以先去西湖边走走，沿着苏堤慢慢往南走，沿途有不少可以停下来拍照的地方。中午可以去附近吃碗片儿川，下午再去中国茶叶博物馆。'
        last = '如果你们有老人和孩子同行，傍晚可以坐观光车回到西湖边，一起欣赏日落，或者找一家安静的茶馆休息。'
        short = first + '傍晚如果还有精力，建议回到湖边看看日落，或者找一家安静的茶馆休息。'
        trace, _ = self.dialogue(['怎么安排', '换个方案', '退出助手'],
                                 [{'reply': short, 'tasks': []}, {'reply': first + last, 'tasks': []}])
        events = [text if event == 'tts' else '接话' for event, text in trace if event in ('tts', 'listen')]
        self.assertEqual(events[:-1], ['接话', short, '接话', first, last, '接话'])
        history = [h for event, h in trace if event == 'planning_history'][-1]
        self.assertEqual(history[-1]['content'], short)

    def test_cancel_and_noise_preserve_answers_but_not_confirmation_or_device(self):
        """取消和无效语音不占对话轮次，确认问题和任务参数不能回填到历史。"""
        answer = {'reply': '四乘六等于二十四。', 'tasks': []}
        trace, _ = self.dialogue(['四乘六', '打开天气限灯', '取消', '', '再加五', '退出助手'],
                                 [answer, self.proposal(), {'reply': '二十九。', 'tasks': []}])
        histories = [h for event, h in trace if event == 'planning_history']
        self.assertEqual(histories[-1], [{'role': 'user', 'content': '（上一轮语音）'},
                                        {'role': 'assistant', 'content': answer['reply']}])
        self.assertFalse(any(event == 'execute' for event, _ in trace))

    def test_skill_turn_only_remembers_spoken_result_and_clears_on_failure(self):
        """用真实执行器核对任务成功、需要补充信息和执行失败时的记忆。"""
        reply = {'reply': '四乘六等于二十四。', 'tasks': []}
        for status, message, expected in (
                ('success', '天际线灯已打开。', [reply['reply'], '天际线灯已打开。']),
                ('clarification_required', '需要补充信息。', [reply['reply']]),
                ('auth_required', '登录已过期。', []),
                ('failed', '设备未响应。', [])):
            with self.subTest(status=status):
                trace, _ = self.dialogue(['四乘六', '打开天际线灯', '刚才说了什么', '退出助手'],
                                         [reply, self.proposal(), reply],
                                         result={'status': status, 'message': message, 'private': '仅供技能内部使用'})
                history = [h for event, h in trace if event == 'planning_history'][-1]
                self.assertEqual([item['content'] for item in history[1::2]], expected)
                self.assertNotIn('仅供技能内部使用', str(history))

    def test_multiple_successful_tasks_count_as_one_spoken_turn(self):
        """同一句发起两项任务，保留两条播出的结果，合计只占一轮。"""
        plan = self.proposal()
        second = copy.deepcopy(plan['tasks'][0])
        second.update(id='other', after=['light'])
        second['args']['device'] = '壁灯'
        plan['tasks'].append(second)
        def execute_pair(plan, registry, context, announce, **kwargs):
            """模拟执行器按顺序播报每项结果，附上不应传给模型的内部数据。"""
            results = {}
            for task in plan['tasks']:
                message = task['args']['device'] + '已打开。'
                announce('正在处理。')
                announce(message)
                results[task['id']] = {'status': 'success', 'message': message, 'internal': 123}
            return results
        trace, _ = self.dialogue(['开两盏灯', '刚打开了什么', '退出助手'],
                                 [plan, {'reply': '两盏灯。', 'tasks': []}], executor=execute_pair)
        history = [h for event, h in trace if event == 'planning_history'][-1]
        self.assertEqual(history, [{'role': 'user', 'content': '（上一轮语音）'},
                                   {'role': 'assistant', 'content': '天际线灯已打开。 壁灯已打开。'}])

    def test_failed_playback_drops_previous_and_unheard_answers(self):
        """播报失败时清空已有记忆，未听到的回复也不能写入。"""
        def play(text):
            """只中断第二轮播放，保留错误恢复和下一轮的真实路径。"""
            if text == '二十九。':
                raise AudioError('开始未确认')
        trace, _ = self.dialogue(['四乘六', '再加五', '你好', '退出助手'],
                                 [{'reply': text, 'tasks': []} for text in ('二十四。', '二十九。', '你好。')],
                                 on_play=play)
        histories = [h for event, h in trace if event == 'planning_history']
        self.assertEqual(histories[1][1]['content'], '二十四。')
        self.assertEqual(histories[2], [])

    def test_processing_failure_clears_history_and_recovery_notice_is_not_an_answer(self):
        """模型和网络处理失败后重新开始，错误提示不作为上一轮回答。"""
        answer = {'reply': '二十四。', 'tasks': []}
        for error in (ValueError('invalid'), ProviderNetworkError('offline')):
            with self.subTest(error=type(error).__name__):
                trace, _ = self.dialogue(['四乘六', '再加一', '你好', '退出助手'], [answer, error, answer])
                histories = [h for event, h in trace if event == 'planning_history']
                self.assertTrue(histories[1])
                self.assertEqual(histories[2], [])

    def test_clarification_remembers_previous_question_without_wake(self):
        trace, calls = self.dialogue(['打开灯', '天际线灯', '退出语音助手'],
            [{'reply': '要打开哪盏灯？', 'tasks': []}, self.proposal()])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1].args[0], '天际线灯')
        history = [v for k, v in trace if k == 'planning_history'][1]
        self.assertEqual(history[0]['content'], '（上一轮语音）')
        self.assertIn('要打开哪盏灯', history[1]['content'])
        self.assertIn(('tts', '要打开哪盏灯？'), trace)
        self.assertEqual(sum(k == 'execute' for k, _ in trace), 1)

    def test_q1_uses_the_same_gate_for_followup_turns(self):
        trace, calls = self.dialogue(['你好', '退出语音助手'], [{'reply': '你好。', 'tasks': []}], robot_series='Q1')
        self.assertEqual(len(calls), 1)
        self.assertEqual([kind for kind, _ in trace if kind == 'waiting'], ['waiting'])
        self.assertEqual([v for k, v in trace if k == 'tts'], ['你好。', '语音助手已退出。'])

    def test_unverified_result_never_announces_success(self):
        trace, _ = self.dialogue(['打开天际线灯', '退出语音助手'], [self.proposal()],
            {'status': 'failed', 'message': '灯控请求已发送，但目标状态尚未确认，请检查灯具。'})
        self.assertFalse(any(k == 'tts' and '已打开' in v for k, v in trace))

    def agent_messages(self, final='还想做什么？'):
        def tool(name, args, identifier):
            return {'role': 'assistant', 'content': '', 'tool_calls': [
                {'id': identifier, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]}
        return [tool('read_skill_file', {'skill': 'yeelight', 'path': 'SKILL.md'}, 'read'),
                tool('get_skill_context', {'skill': 'yeelight'}, 'context'),
                tool('execute_tasks', {'tasks': self.proposal()['tasks']}, 'execute'),
                {'role': 'assistant', 'content': final}]

    def test_agent_query_confirmation_and_actual_feedback_share_voice_session(self):
        trace, calls = self.dialogue(['打开天气限灯', '确认', '退出语音助手'], [], agent_messages=self.agent_messages())
        execute_at = next(i for i, item in enumerate(trace) if item[0] == 'execute')
        self.assertLess(trace.index(('voice_input', '确认')), execute_at)
        self.assertEqual(len(calls), 4)
        self.assertIn(('tts', '天际线灯已打开。'), trace[execute_at + 1:])
        self.assertEqual(calls[-1].args[0][-1]['role'], 'tool')

    def test_agent_summary_cannot_override_unverified_business_feedback(self):
        trace, _ = self.dialogue(['打开天际线灯', '退出语音助手'], [],
            {'status': 'failed', 'message': '灯的实际状态尚未确认。'},
            agent_messages=self.agent_messages(final='天际线灯已打开。'))
        self.assertIn(('tts', '灯的实际状态尚未确认。'), trace)
        self.assertFalse(any(k == 'tts' and '已打开' in v for k, v in trace))


class GroundingTests(unittest.TestCase):
    def setUp(self):
        self.registry = VoiceRegistry()
        self.guard = self.registry.load('yeelight').confirmation
        self.guard.side_effect = None
        self.guard.return_value = None
        self.snapshot = {'yeelight': {'status': 'success', 'rooms': ['客厅'], 'vocabulary': ['客厅', '天际线灯'],
                                     'devices': [{'name': '天际线灯', 'room': '客厅'}]}}
        self.plan = {'reply': '', 'tasks': [{'id': 'light', 'skill': 'yeelight', 'action': 'set_power',
            'args': {'power': False, 'scope': 'device', 'room': '', 'device': '天际线灯'}, 'after': []}]}

    def test_exact_name_does_not_need_extra_confirmation(self):
        self.assertIsNone(confirmation_for(self.plan, self.registry, '关闭天际线灯', self.snapshot))
        self.guard.assert_called_once_with('set_power', self.plan['tasks'][0]['args'],
                                           '关闭天际线灯', self.snapshot['yeelight'])

    def test_phonetic_candidate_requires_confirmation(self):
        self.guard.return_value = '关闭天际线灯'
        question = confirmation_for(self.plan, self.registry, '关闭天气限灯', self.snapshot)
        self.assertIn('关闭天际线灯', question)
        self.assertIn('确认', question)

    def test_skill_target_validation_failure_is_not_silently_confirmed(self):
        for reason in ('目标不存在', '目标重名'):
            with self.subTest(reason=reason):
                self.guard.side_effect = ValueError(reason)
                with self.assertRaisesRegex(ValueError, reason):
                    confirmation_for(self.plan, self.registry, '关闭天际线灯', self.snapshot)

    def test_full_plan_is_named_in_confirmation(self):
        self.guard.return_value = '关闭天际线灯'
        self.plan['tasks'].append({'id': 'music', 'skill': 'diangetai', 'action': 'play',
                                  'args': {'artist': '周杰伦', 'song': ''}, 'after': []})
        question = confirmation_for(self.plan, self.registry, '关闭天气限灯并播放周杰伦', self.snapshot)
        self.assertIn('周杰伦', question)

    def test_cli_preview_target_is_kept_even_when_adapter_description_is_generic(self):
        self.guard.return_value = '请确认：关闭客厅的天际线灯？'
        self.registry.load('yeelight').describe = Mock(return_value='正在控制灯光')
        self.plan['tasks'].append({'id': 'music', 'skill': 'diangetai', 'action': 'play',
                                  'args': {'artist': '周杰伦', 'song': ''}, 'after': []})
        question = confirmation_for(self.plan, self.registry, '关闭天气限灯并播放周杰伦', self.snapshot)
        self.assertIn('关闭客厅的天际线灯', question)
        self.assertIn('播放周杰伦', question)
        self.assertEqual(question.count('请确认'), 1)
        self.registry.load('yeelight').describe.assert_not_called()

    def test_no_confirmation_does_not_run_description_queries(self):
        description = self.registry.load('yeelight').describe = Mock()
        self.assertIsNone(confirmation_for(self.plan, self.registry, '关闭天际线灯', self.snapshot))
        description.assert_not_called()
