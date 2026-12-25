"""语音会话启动前检查和运控板限制。"""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from botbuddy.integrations.primebot.robot_audio import AudioError
from types import SimpleNamespace


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pb-', dir='/tmp')
        self.addCleanup(self.temp.cleanup)
        self.runtime = Path(self.temp.name)

    def test_start_on_brain_board_stops_before_models_or_gate(self):
        """两种机型都只能在运控板启动，误启动不能接管语音。"""
        from botbuddy.config.storage import SetupError
        from botbuddy.voice.session import serve
        for series in ('T1', 'Q1'):
            identity = SimpleNamespace(series=series, sku='test', soc_index='1')
            with self.subTest(series=series), \
                    patch('botbuddy.integrations.primebot.device.detect_device', return_value=identity), \
                    patch('botbuddy.config.models.load_voice_models', side_effect=AssertionError('不得加载模型')), \
                    patch('botbuddy.integrations.primebot.voice_cutoff.CutoffVoiceInput') as microphone:
                with self.assertRaisesRegex(SetupError, '运控板.*botbuddy start'):
                    serve(Mock(), Mock())
                microphone.assert_not_called()

    def test_cli_shows_safe_audio_error(self):
        from botbuddy.cli.commands import main
        output = io.StringIO()
        with patch('sys.argv', ['botbuddy']),\
                patch('botbuddy.cli.commands.dispatch_command', side_effect=AudioError('播放服务未就绪')),\
                contextlib.redirect_stderr(output):
            self.assertEqual(main(), 1)
        self.assertIn('播放服务未就绪', output.getvalue())

    def test_failed_preflight_names_component_and_does_not_take_over_agent(self):
        from botbuddy.voice.session import serve
        registry, context, robot = Mock(), Mock(), Mock()
        robot.check.return_value = dict(play_service=True, stop_service=False)
        registry.planning_context.return_value = {'skills': []}
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch('botbuddy.config.runtime.private_runtime', return_value=self.runtime))
            stack.enter_context(patch('botbuddy.integrations.primebot.voice_cutoff.cutoff_types'))
            stack.enter_context(patch('botbuddy.config.models.load_voice_models', return_value=(
                {'model': 'test-only', 'dialect': '普通话'},
                {'provider': 'qianwen', 'model': 'test-only', 'endpoint': 'https://example.invalid'})))
            stack.enter_context(patch('botbuddy.integrations.primebot.robot_audio.audio_session',
                                      return_value=contextlib.nullcontext(robot)))
            stack.enter_context(patch('botbuddy.integrations.primebot.device.detect_device',
                return_value=SimpleNamespace(series='T1', sku='T1-2X', soc_index='0')))
            microphone = stack.enter_context(patch('botbuddy.integrations.primebot.voice_cutoff.CutoffVoiceInput'))
            with self.assertRaisesRegex(AudioError, '停止播放服务'):
                serve(registry, context)
            microphone.assert_not_called()

    def test_audio_node_does_not_require_legacy_hal_playback(self):
        """门控和媒体共用节点封装，创建时不加载旧 HAL 播放类型或订阅。"""
        from botbuddy.integrations.primebot.robot_audio import RobotAudio
        ros = Mock()
        modules = {
            'rclpy': ros,
            'rclpy.context': SimpleNamespace(Context=Mock()),
            'rclpy.executors': SimpleNamespace(SingleThreadedExecutor=Mock()),
            'rclpy.signals': SimpleNamespace(SignalHandlerOptions=Mock()),
            'rclpy.qos': SimpleNamespace(QoSProfile=Mock(), ReliabilityPolicy=Mock(), DurabilityPolicy=Mock()),
            'aimdk_msgs.srv': SimpleNamespace(),
            'aimdk_msgs.msg': SimpleNamespace(),
        }
        with patch.dict('sys.modules', modules):
            robot = RobotAudio()
            self.addCleanup(robot.close)
            robot.node.create_subscription.assert_not_called()
            robot.node.create_client.assert_not_called()
