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

    @contextlib.contextmanager
    def playback_session(self, *, match_at=7, play_at=3, stop_at=9):
        """模拟主节点已发现服务，独立播放节点的两个客户端和状态订阅先后连上。"""
        from botbuddy.voice.audio_format import wav_16k
        from botbuddy.voice.session import serve
        robot, player = Mock(), Mock()
        # 保留旧预检的成功响应，确保回放旧代码时失败点仍是首播订阅超时。
        robot.check.return_value = dict(play_service=True, stop_service=True)
        now = 0
        def advance(**kwargs):
            """每处理一次播放节点的事件，模拟经过一秒。"""
            nonlocal now
            now += 1
        player.spin.side_effect = advance
        play, stop = Mock(), Mock()
        play.service_is_ready.side_effect = lambda: now >= play_at
        stop.service_is_ready.side_effect = lambda: now >= stop_at
        player.node.create_client.side_effect = [play, stop]
        subscription = player.node.create_subscription.return_value
        subscription.get_publisher_count.side_effect = lambda: int(now >= match_at)
        path = self.runtime / 'cached.wav'
        path.write_bytes(wav_16k(bytes(32000)))
        def accept(item):
            """按实际提交的 trace 返回开始和结束状态。"""
            callback = player.node.create_subscription.call_args.args[2]
            for state in (2, 3):
                callback(SimpleNamespace(trace_id=item.media_file_req.trace_id, tts_status=SimpleNamespace(value=state)))
                advance()
            future = Mock()
            future.done.return_value = True
            future.result.return_value.header.header.code = 0
            return future
        play.call_async.side_effect = accept
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict('sys.modules', {
                'aimdk_msgs.srv': SimpleNamespace(PlayMediaFile=Mock(), StopTtsTraceId=Mock()),
                'aimdk_msgs.msg': SimpleNamespace(TtsStatus=Mock())}))
            timer = stack.enter_context(patch('botbuddy.integrations.primebot.native_media.time'))
            timer.monotonic.side_effect = lambda: now
            make_player = stack.enter_context(patch('botbuddy.voice.audio.RobotAudio', return_value=player))
            cache = stack.enter_context(patch('botbuddy.voice.session.SpeechCache'))
            cache.return_value.prepare.return_value = path
            bridge = stack.enter_context(patch('botbuddy.integrations.primebot.sdk_bridge.SdkBridge')).return_value
            stack.enter_context(patch('botbuddy.config.runtime.private_runtime', return_value=self.runtime))
            stack.enter_context(patch('botbuddy.integrations.primebot.voice_cutoff.cutoff_types'))
            stack.enter_context(patch('botbuddy.config.models.load_voice_models', return_value=(
                {'model': 'test-only', 'dialect': '普通话'},
                {'provider': 'qianwen', 'model': 'test-only', 'endpoint': 'https://example.invalid'})))
            stack.enter_context(patch('botbuddy.integrations.primebot.robot_audio.audio_session',
                                      return_value=contextlib.nullcontext(robot)))
            stack.enter_context(patch('botbuddy.integrations.primebot.device.detect_device',
                return_value=SimpleNamespace(series='T1', sku='T1-2X', soc_index='0')))
            microphone = stack.enter_context(patch(
                'botbuddy.integrations.primebot.voice_cutoff.CutoffVoiceInput')).return_value
            microphone.error = None
            yield SimpleNamespace(run=lambda: serve(Mock(), Mock()), clock=lambda: now, microphone=microphone,
                                  bridge=bridge, player=player, play=play, stop=stop, make_player=make_player, host=robot)

    def test_immediate_tts_after_start_uses_already_matched_player(self):
        """首播时才建订阅会在第六秒超时，预检必须等到同一节点的最后一个接口可用。"""
        with self.playback_session() as session:
            ready = []
            session.microphone.start.side_effect = lambda: ready.append(session.clock())
            session.bridge.start.side_effect = lambda: ready.append(session.clock())
            def immediate(speak, microphone):
                """刚开放服务就播报，两次都应复用同一节点。"""
                speak('第一句')
                speak('第二句')
                raise KeyboardInterrupt
            session.bridge.drain.side_effect = immediate
            with self.assertRaises(KeyboardInterrupt):
                session.run()
            self.assertEqual(ready, [9, 9])
            session.microphone.prepare.assert_called_once()
            self.assertEqual(session.play.call_async.call_count, 2)
            session.make_player.assert_called_once()
            self.assertIs(session.make_player.call_args.kwargs['context'], session.host.context)
            session.player.node.create_subscription.assert_called_once()
            session.player.close.assert_called_once()

    def test_cancel_during_media_discovery_keeps_native_voice(self):
        """启动被中断时仍须清理两个节点上的订阅，不能写入门控。"""
        with self.playback_session() as session:
            session.player.spin.side_effect = AudioError('收到退出信号')
            with self.assertRaisesRegex(AudioError, '退出信号'):
                session.run()
            session.microphone.start.assert_not_called()
            session.microphone.close.assert_called_once()
            session.bridge.start.assert_not_called()
            session.player.node.destroy_subscription.assert_called_once()
            session.player.close.assert_called_once()

    def test_failed_preflight_names_component_and_does_not_take_over_agent(self):
        """播放、停止或反馈任一缺失，都不能写门控、接单或试播。"""
        for key, label in [('stop_at', '停止播放服务'), ('play_at', '播放服务'), ('match_at', '状态订阅')]:
            with self.subTest(key=key), self.playback_session(**{key: float('inf')}) as session:
                with self.assertRaisesRegex(AudioError, label):
                    session.run()
                session.microphone.start.assert_not_called()
                session.bridge.start.assert_not_called()
                session.play.call_async.assert_not_called()
                session.stop.call_async.assert_not_called()
                session.player.node.destroy_subscription.assert_called_once()
                self.assertEqual(session.player.node.destroy_client.call_count, 2)
                session.player.close.assert_called_once()

    def mock_ros(self):
        """创建两个独立节点和执行器，避免在单元测试中依赖 ROS 环境。"""
        ros = Mock()
        ros.create_node.side_effect = [Mock(), Mock()]
        modules = {
            'rclpy': ros,
            'rclpy.context': SimpleNamespace(Context=Mock()),
            'rclpy.executors': SimpleNamespace(SingleThreadedExecutor=Mock(side_effect=[Mock(), Mock()])),
            'rclpy.signals': SimpleNamespace(SignalHandlerOptions=Mock()),
            'rclpy.qos': SimpleNamespace(QoSProfile=Mock(), ReliabilityPolicy=Mock(), DurabilityPolicy=Mock()),
            'aimdk_msgs.srv': SimpleNamespace(),
            'aimdk_msgs.msg': SimpleNamespace(),
        }
        patcher = patch.dict('sys.modules', modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        return ros

    def test_audio_node_does_not_require_legacy_hal_playback(self):
        """门控和媒体共用节点封装，创建时不加载旧 HAL 播放类型或订阅。"""
        from botbuddy.integrations.primebot.robot_audio import RobotAudio
        self.mock_ros()
        robot = RobotAudio()
        self.addCleanup(robot.close)
        robot.node.create_subscription.assert_not_called()
        robot.node.create_client.assert_not_called()

    def test_player_reuses_host_context_without_shutting_it_down(self):
        """两个节点保留各自的执行器，只有会话节点负责关闭共用的通信环境。"""
        from botbuddy.integrations.primebot.robot_audio import RobotAudio
        ros = self.mock_ros()
        host = RobotAudio()
        player = RobotAudio(context=host.context)
        ros.init.assert_called_once()
        self.assertIsNot(host.node, player.node)
        self.assertIsNot(host.executor, player.executor)
        self.assertIs(player.context, host.context)
        player.close()
        player.node.destroy_node.assert_called_once()
        host.context.shutdown.assert_not_called()
        host.close()
        host.context.shutdown.assert_called_once()
