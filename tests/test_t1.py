"""T1/Q1 音频互斥和 SDK 播报服务。"""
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
        """实际播放客户端就绪且状态已匹配时，不引入固定等待。"""
        from botbuddy.integrations.primebot.native_media import NativeMedia
        robot = Mock()
        robot.node.create_client.return_value.service_is_ready.return_value = True
        robot.node.create_subscription.return_value.get_publisher_count.return_value = 1
        with patch.dict(sys.modules, {'aimdk_msgs.srv': NS(PlayMediaFile=Mock(), StopTtsTraceId=Mock()),
                                      'aimdk_msgs.msg': NS(TtsStatus=Mock())}):
            player = NativeMedia(robot)
            self.addCleanup(player.close)
            player.wait_ready()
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
        self.state = message_class('CommonState', definitions, cache)
        self.tts = NS(Request=message_class('Request', definitions, cache),
                      Response=message_class('Response', definitions, cache))
        modules = {
            'aimdk_msgs': NS(),
            'aimdk_msgs.msg': NS(CommonState=self.state),
            'aimdk_msgs.srv': NS(PlayTts=self.tts),
        }
        patcher = patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.node = Mock()
        self.node.get_name.return_value = 'botbuddy_test'
        self.node.get_namespace.return_value = '/'
        self.node.get_node_names_and_namespaces.return_value = [('botbuddy_test', '/')]
        self.node.get_clock.return_value.now.return_value = NS(to_msg=lambda: NS(sec=123, nanosec=0), nanoseconds=123)
        self.bridge = SdkBridge(self.node, 'botbuddy')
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
        self.assertEqual(sdk_types(), (self.tts, self.state))
        with patch.dict(sys.modules, {'aimdk_msgs.msg': NS(CommonState=NS())}):
            with self.assertRaisesRegex(SetupError, '字段不匹配'):
                sdk_types()

    def test_cutoff_only_registers_the_tts_service(self):
        self.bridge.start()
        self.node.get_publishers_info_by_topic.assert_not_called()
        self.node.create_publisher.assert_not_called()
        self.node.create_service.assert_called_once_with(self.tts, '/botbuddy/PlayTts', self.bridge.on_tts)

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

    def test_all_modes_refuse_existing_tts_servers(self):
        self.assertEqual(set(ENDPOINTS), {'botbuddy', 'native'})
        for mode, service in ENDPOINTS.items():
            bridge = SdkBridge(self.node, mode)
            self.node.get_node_names_and_namespaces.return_value = [('factory', '/')]
            self.node.get_service_names_and_types_by_node.return_value = [(service, ['aimdk_msgs/srv/PlayTts'])]
            with self.assertRaisesRegex(SetupError, '占用'):
                bridge.start()
            self.node.create_service.assert_not_called()

    def test_late_conflict_rejects_request_and_stops_accepting_tts(self):
        self.bridge.start()
        self.bridge.busy = False
        self.node.get_node_names_and_namespaces.return_value = [('late', '/')]
        self.node.get_service_names_and_types_by_node.return_value = [(self.bridge.service_name, [])]
        self.assertFalse(self.submit().tts_resp.is_success)
        with self.assertRaises(SetupError):
            self.bridge.check()
        self.assertIsNone(self.bridge.pending)

    def listening_mic(self):
        mic = CutoffVoiceInput(None, NS(node=self.node))
        mic.set_vad = Mock()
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

    def test_unknown_stop_during_sdk_speech_propagates_to_host(self):
        """SDK 播报也必须上报停止未确认，避免与下一轮声音重叠。"""
        from botbuddy.core.engine import CleanupUnconfirmed
        mic = self.listening_mic()
        self.bridge.busy = False
        self.submit()
        with self.assertRaises(CleanupUnconfirmed):
            self.bridge.drain(Mock(side_effect=CleanupUnconfirmed('停止未确认')), mic)
        self.assertIsNone(self.bridge.pending)

    def test_partial_start_and_normal_exit_destroy_owned_endpoints(self):
        self.node.create_service.side_effect = RuntimeError('failed')
        with self.assertRaises(RuntimeError):
            self.bridge.start()
        self.bridge.close()
        self.node.destroy_service.assert_not_called()
        self.node.create_service.side_effect = None
        self.bridge.start()
        self.bridge.close()
        self.bridge.close()
        self.node.destroy_service.assert_called_once_with(self.node.create_service.return_value)


class Q1BridgeTests(BridgeTests):
    sdk = SDK_ROOT / 'qyro-q1-sdk/aimdk_msgs'
