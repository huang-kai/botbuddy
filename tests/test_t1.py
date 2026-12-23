"""T1/Q1 音频互斥与 SDK 兼容入口。"""
import fcntl
from pathlib import Path
import tempfile
import unittest
from botbuddy.integrations.primebot.robot_audio import AudioError, audio_session
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from botbuddy.integrations.primebot.sdk_bridge import ENDPOINTS, SdkBridge, sdk_types
from botbuddy.config.storage import SetupError
from botbuddy.integrations.primebot.voice_cutoff import CutoffVoiceInput
from botbuddy.providers.errors import TtsNetworkError


class AgentStartupTimingTests(unittest.TestCase):
    def test_ready_audio_services_do_not_require_discovery_sleep(self):
        from botbuddy.integrations.primebot.robot_audio import RobotAudio
        robot = RobotAudio.__new__(RobotAudio)
        robot.node, robot.spin, robot.runtime = Mock(), Mock(), Path('/tmp')
        services = NS(PlayMediaFile=type('PlayMediaFile', (), {}), StopTtsTraceId=type('StopTtsTraceId', (), {}))
        robot.node.create_client.return_value.wait_for_service.return_value = True
        with patch.dict(sys.modules, {'aimdk_msgs.srv': services}), \
                patch('botbuddy.integrations.primebot.robot_audio.soc0_connected', return_value=True):
            self.assertTrue(all(robot.check().values()))
        robot.spin.assert_not_called()

    def test_another_live_session_blocks_reentry_before_gate_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            runtime = Path(folder)
            with (runtime / 'audio.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(AudioError, '已有.*任务运行'):
                    with audio_session(runtime):
                        self.fail('已有会话时不能接管')


SDK_ROOT = Path(__file__).resolve().parents[3] / 'sdk'


def message_class(name, definitions, cache):
    if name in cache:
        return cache[name]
    fields, constants = {}, {}
    for line in definitions[name].splitlines():
        declaration = line.split('#', 1)[0].strip()
        if not declaration:
            continue
        kind, field = declaration.split(maxsplit=1)
        if '=' in field:
            key, value = field.split('=', 1)
            constants[key.strip()] = int(value.strip(), 0)
            continue
        if kind.endswith('[]'):
            factory = list
        elif kind == 'string':
            factory = str
        elif kind == 'bool':
            factory = bool
        elif kind.startswith('float'):
            factory = float
        elif kind.startswith(('uint', 'int')):
            factory = int
        elif kind == 'builtin_interfaces/Time':
            factory = lambda: NS(sec=0, nanosec=0)
        else:
            factory = message_class(kind, definitions, cache)
        fields[field] = factory
    def init(self):
        for key, factory in fields.items():
            setattr(self, key, factory())
    result = type(name, (), dict(constants, __slots__=tuple(fields), __init__=init))
    cache[name] = result
    return result


class BridgeTests(unittest.TestCase):
    sdk = SDK_ROOT / 'qyro-t1-sdk/aimdk_msgs'

    def setUp(self):
        if not self.sdk.is_dir():
            self.skipTest('需要工作区附带的 SDK 定义，测试不依赖 ROS 安装')
        definitions = {p.stem: p.read_text() for p in self.sdk.rglob('*.msg')}
        request, response = (self.sdk / 'interaction/srv/PlayTts.srv').read_text().split('\n---\n')
        definitions.update(Request=request, Response=response)
        cache = {}
        self.asr = message_class('AsrResult', definitions, cache)
        self.state = message_class('CommonState', definitions, cache)
        self.tts = NS(Request=message_class('Request', definitions, cache),
                      Response=message_class('Response', definitions, cache))
        modules = {
            'aimdk_msgs': NS(),
            'aimdk_msgs.msg': NS(AsrResult=self.asr, CommonState=self.state),
            'aimdk_msgs.srv': NS(PlayTts=self.tts),
            'rclpy': NS(),
            'rclpy.qos': NS(QoSProfile=lambda **kw: NS(**kw),
                ReliabilityPolicy=NS(RELIABLE='reliable'), DurabilityPolicy=NS(VOLATILE='volatile')),
        }
        patcher = patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.node = Mock()
        self.node.get_name.return_value = 'botbuddy_test'
        self.node.get_namespace.return_value = '/'
        self.node.get_publishers_info_by_topic.return_value = []
        self.node.get_node_names_and_namespaces.return_value = [('botbuddy_test', '/')]
        self.node.get_clock.return_value.now.return_value = NS(to_msg=lambda: NS(sec=123, nanosec=0), nanoseconds=123)
        self.bridge = SdkBridge(self.node, 'namespaced')
        self.addCleanup(self.bridge.close)

    def request(self, text='你好'):
        request = self.tts.Request()
        request.tts_req.text, request.tts_req.domain = text, 'test'
        request.tts_req.trace_id = 'test-trace'
        request.tts_req.priority_level.value = 6
        request.tts_req.is_interrupted = True
        return request

    def submit(self, request=None):
        return self.bridge.on_tts(request or self.request(), self.tts.Response())

    def test_installed_types_match_supplied_sdk_fields(self):
        self.assertEqual(sdk_types(), (self.asr, self.tts, self.state))
        with patch.dict(sys.modules, {'aimdk_msgs.msg': NS(AsrResult=lambda: NS(), CommonState=self.state)}):
            with self.assertRaisesRegex(SetupError, '字段不匹配'):
                sdk_types()

    def test_cutoff_serves_tts_without_loading_or_publishing_asr(self):
        with patch.dict(sys.modules, {'aimdk_msgs.msg': NS(CommonState=self.state)}):
            bridge = SdkBridge(self.node, 'namespaced', tts_only=True)
            self.addCleanup(bridge.close)
            bridge.start()
        self.node.get_publishers_info_by_topic.assert_not_called()
        self.node.create_publisher.assert_not_called()
        self.node.create_service.assert_called_once_with(self.tts, '/primebuddy/PlayTts', bridge.on_tts)

    def test_asr_typed_final_unique_id_sequence_and_no_fake_confidence(self):
        self.bridge.start()
        self.bridge.publish_asr('')
        self.bridge.publish_asr('打开灯')
        self.bridge.publish_asr('播放音乐')
        messages = [call.args[0] for call in self.bridge.publisher.publish.call_args_list]
        self.assertEqual(len(messages), 2)
        self.assertTrue(all(isinstance(m, self.asr) and m.is_final for m in messages))
        self.assertEqual(messages[0].text, '打开灯')
        self.assertEqual([m.header.sequence for m in messages], [0, 1])
        self.assertNotEqual(messages[0].event_id, messages[1].event_id)
        self.assertEqual(messages[0].header.stamp.sec, 123)
        self.assertEqual(messages[0].confidence, 0.0)
        self.assertEqual(messages[0].language, '')
        self.assertEqual(self.node.create_publisher.call_args.args[2].durability, 'volatile')

    def test_accepted_is_not_completed_and_only_one_request_can_wait(self):
        self.bridge.busy = False
        response = self.submit()
        self.assertTrue(response.tts_resp.is_success)
        self.assertEqual(response.header.header.code, 0)
        self.assertEqual(response.header.status.value, self.state.SUCCESS)
        self.assertIn('不代表播放完成', response.header.message)
        self.assertEqual(response.tts_resp.trace_id, 'test-trace')
        self.assertEqual(response.tts_resp.estimated_duration, 0)
        self.assertFalse(self.submit().tts_resp.is_success)

    def test_busy_invalid_and_unsupported_priority_requests_are_rejected(self):
        self.assertFalse(self.submit().tts_resp.is_success)
        self.bridge.busy = False
        for text, level, weight in [('', 6, 0), ('字' * 101, 6, 0), ('你好', 8, 0), ('你好', 6, 100)]:
            request = self.request(text)
            request.tts_req.priority_level.value = level
            request.tts_req.priority_weight = weight
            response = self.submit(request)
            self.assertFalse(response.tts_resp.is_success)
            self.assertNotEqual(response.header.header.code, 0)
            self.assertEqual(response.header.status.value, self.state.FAILURE)
            self.assertNotEqual(response.header.status.reason, 0)
            self.assertTrue(response.tts_resp.error_message)
            self.assertIsNone(self.bridge.pending)
        self.bridge.available = lambda: False
        self.assertFalse(self.submit().tts_resp.is_success)

    def test_both_modes_refuse_existing_servers_and_asr_publishers(self):
        for mode, (topic, service) in ENDPOINTS.items():
            bridge = SdkBridge(self.node, mode)
            self.node.get_node_names_and_namespaces.return_value = [('factory', '/')]
            self.node.get_service_names_and_types_by_node.return_value = [(service, ['aimdk_msgs/srv/PlayTts'])]
            with self.assertRaisesRegex(SetupError, '占用'):
                bridge.start()
            self.node.create_service.assert_not_called()
            bridge = SdkBridge(self.node, mode)
            self.node.get_service_names_and_types_by_node.return_value = []
            self.node.get_publishers_info_by_topic.return_value = [NS(node_name='factory', node_namespace='/')]
            with self.assertRaisesRegex(SetupError, '占用'):
                bridge.start()
            self.node.get_publishers_info_by_topic.return_value = []

    def test_late_conflict_rejects_request_and_stops_publishing(self):
        self.bridge.start()
        self.bridge.busy = False
        self.node.get_node_names_and_namespaces.return_value = [('late', '/')]
        self.node.get_service_names_and_types_by_node.return_value = [(self.bridge.service_name, [])]
        self.assertFalse(self.submit().tts_resp.is_success)
        with self.assertRaises(SetupError):
            self.bridge.publish_asr('不能重复执行')
        self.bridge.publisher.publish.assert_not_called()

    def listening_mic(self):
        mic = CutoffVoiceInput(None, NS(node=self.node))
        mic.request = NS(MASK_KWS=3, MASK_VAD=7)
        mic.set_mask = Mock()
        mic.deadline = float('inf')
        mic.listen(0)
        return mic

    def test_playback_mutes_input_rejects_reentry_and_reopens_after_finish(self):
        mic = self.listening_mic()
        self.bridge.busy = False
        self.assertTrue(self.submit().tts_resp.is_success)
        def speak(text, on_finished=None):
            self.assertEqual(text, '你好')
            self.assertEqual(mic.phase, 'muted')
            self.assertFalse(self.submit().tts_resp.is_success)
            on_finished()
            self.assertEqual(mic.phase, 'listening')
        self.bridge.drain(speak, mic)
        self.assertIsNone(self.bridge.pending)
        self.assertEqual(mic.phase, 'listening')

    def test_playback_failure_releases_slot_and_waits_for_wake(self):
        mic = self.listening_mic()
        self.bridge.busy = False
        self.submit()
        self.bridge.drain(Mock(side_effect=RuntimeError('failed')), mic)
        self.assertIsNone(self.bridge.pending)
        self.assertEqual(mic.phase, 'waiting')
        self.assertTrue(self.submit().tts_resp.is_success)

    def test_network_failure_releases_slot_and_propagates_to_offline_notice(self):
        mic = self.listening_mic()
        self.bridge.busy = False
        self.submit()
        with self.assertRaises(TtsNetworkError):
            self.bridge.drain(Mock(side_effect=TtsNetworkError()), mic)
        self.assertIsNone(self.bridge.pending)
        self.assertFalse(self.bridge.busy)
        self.assertEqual(mic.phase, 'waiting')
        self.assertTrue(self.submit().tts_resp.is_success)

    def test_partial_start_and_normal_exit_destroy_owned_endpoints(self):
        self.node.create_service.side_effect = RuntimeError('failed')
        with self.assertRaises(RuntimeError):
            self.bridge.start()
        publisher = self.bridge.publisher
        self.bridge.close()
        self.node.destroy_publisher.assert_called_once_with(publisher)
        self.node.destroy_service.assert_not_called()


class Q1BridgeTests(BridgeTests):
    sdk = SDK_ROOT / 'qyro-q1-sdk/aimdk_msgs'
