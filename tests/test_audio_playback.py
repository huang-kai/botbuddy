"""音频准备、原厂播放反馈及退出清理。"""
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from botbuddy.voice.audio import AudioOutput
from botbuddy.core.engine import CleanupUnconfirmed
from botbuddy.integrations.primebot.robot_audio import AudioError, RobotAudio
from types import SimpleNamespace
from unittest.mock import Mock
from botbuddy.integrations.primebot.native_media import NativeMedia, matched_publishers
from tempfile import TemporaryDirectory
import wave
from botbuddy.voice.audio_format import wav_16k


class AudioOutputTests(unittest.TestCase):
    def setUp(self):
        """只替换原厂服务，保留文件校验、播放锁以及播报完成回调。"""
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'prompt.wav'
        self.path.write_bytes(wav_16k(bytes(32000)))
        self.events = []
        self.robot = Mock()
        self.robot.close.side_effect = lambda: self.events.append('node_close')
        self.media = NativeMediaTests().player()
        self.media.robot = self.robot
        self.media.submitted = False
        self.media.start = lambda path, seconds: self.events.append(('play', path, seconds))
        self.media.poll = lambda: True
        self.media.stop = lambda: self.events.append('stop_owned')
        self.media.close = Mock()
        self.checkpoint = Mock()
        self.output = AudioOutput(self.checkpoint)
        self.addCleanup(self.output.close)
        for name, instance in [('RobotAudio', self.robot), ('NativeMedia', self.media)]:
            patched = patch('botbuddy.voice.audio.' + name, return_value=instance)
            patched.start()
            self.addCleanup(patched.stop)
        self.output.prepare(Mock())

    def test_callbacks_and_cleanup_follow_confirmed_playback(self):
        self.output.play(self.path, on_finished=lambda: self.events.append('finished'))
        self.output.close()
        self.assertEqual(self.events, [('play', self.path, 1), 'finished', 'stop_owned', 'node_close'])

    def test_recovery_requires_confirmed_idle_audio(self):
        self.output.ensure_idle()
        self.output.media = SimpleNamespace(submitted=True, close=lambda: None)
        with self.assertRaises(CleanupUnconfirmed):
            self.output.ensure_idle()
        self.output.media.submitted = False
        self.output.ensure_idle()
        with self.output.lock:
            with self.assertRaises(CleanupUnconfirmed):
                self.output.ensure_idle()
        self.output.close()
        with self.assertRaises(CleanupUnconfirmed):
            self.output.ensure_idle()

    def test_failed_callback_stops_audio_and_unlocks(self):
        def failed():
            raise RuntimeError('effect failed')
        with self.assertRaisesRegex(RuntimeError, 'effect failed'):
            self.output.play(self.path, on_finished=failed)
        self.output.ensure_idle()
        self.assertEqual(self.events[-1], 'stop_owned')

    def test_cancel_while_waiting_for_speaker_does_not_submit_play(self):
        """已预热的节点在等待播放锁时被取消，只释放资源。"""
        self.checkpoint.side_effect = RuntimeError('cancelled')
        with self.output.lock, self.assertRaisesRegex(RuntimeError, 'cancelled'):
            self.output.play(self.path)
        self.output.close()
        self.assertEqual(self.events, ['node_close'])

    def test_only_normal_local_wav_files_can_play(self):
        """网络地址、链接、截断文件和非标准采样率均不能提交给原厂。"""
        link = self.path.with_name('link.wav')
        link.symlink_to(self.path)
        for source in ('https://example.com/a', link, self.path.with_name('missing.wav')):
            with self.subTest(source=source), self.assertRaises(AudioError):
                self.output.play(source)
        valid = self.path.read_bytes()
        for data in (valid[:-2], valid[:24] + (8000).to_bytes(4, 'little') + valid[28:],
                     valid[:22] + bytes([2, 0]) + valid[24:]):
            self.path.write_bytes(data)
            with self.assertRaises(AudioError):
                self.output.play(self.path)
        self.assertEqual(self.events, [])

    def test_callback_cannot_reenter_playback(self):
        with self.assertRaisesRegex(AudioError, '重复'):
            self.output.play(self.path, on_finished=lambda: self.output.play(self.path))

    def test_two_callers_cannot_overlap_playback_or_cleanup(self):
        first_ready, second_waiting, release = (threading.Event() for _ in range(3))
        failures = []
        def wait():
            """延迟第一轮清理，给第二个调用者留出争用锁的时间。"""
            first_ready.set()
            if not release.wait(2):
                raise TimeoutError('test blocked')
            self.events.append('stop_owned')
        def run():
            try:
                self.output.play(self.path)
            except BaseException as error:
                failures.append(error)
        self.media.stop = wait
        first, second = threading.Thread(target=run), threading.Thread(target=run)
        first.start()
        self.assertTrue(first_ready.wait(1))
        self.checkpoint.side_effect = second_waiting.set
        second.start()
        try:
            self.assertTrue(second_waiting.wait(1))
            self.assertEqual(len(self.events), 1)
        finally:
            release.set()
            first.join(2)
            second.join(2)
        self.assertEqual(failures, [])
        self.assertFalse(first.is_alive() or second.is_alive())
        self.output.close()
        self.assertEqual(self.events, [('play', self.path, 1), 'stop_owned'] * 2 + ['node_close'])

    def test_queued_callbacks_keep_playback_timing_with_nonblocking_host_checkpoint(self):
        # 真机复现：32 个旧 callback + 每次额外等待 50ms，把正常 4.72 秒播放测成提前结束。
        for host_wait in (.05, 0):
            now, players = [0.0], []
            self.path.write_bytes(wav_16k(bytes(151040)))  # 4.72 秒
            def buffered_robot(checkpoint, *, context):
                """在真实播放节点的 spin 外围模拟有积压的 DDS 执行器。"""
                robot = RobotAudio.__new__(RobotAudio)
                robot.pending = [(0, lambda: None) for _ in range(32)]
                robot.checkpoint = checkpoint
                robot.close = Mock()
                def spin_once(timeout_sec):
                    if robot.pending:
                        ready_at, callback = robot.pending[0]
                        now[0] += min(timeout_sec, max(0, ready_at - now[0]))
                        if ready_at <= now[0]:
                            robot.pending.pop(0)
                            callback()
                robot.executor = SimpleNamespace(spin_once=spin_once)
                return robot
            def media(robot):
                player = NativeMediaTests().player()
                player.robot, player.submitted = robot, False
                player.play_type = SimpleNamespace(Request=lambda: SimpleNamespace(
                    media_file_req=SimpleNamespace(priority_level=SimpleNamespace(value=0))))
                def call(client, request):
                    started_at = now[0]
                    for offset, status in ((0, 2), (4.72, 3)):
                        message = SimpleNamespace(trace_id=player.trace_id, tts_status=SimpleNamespace(value=status))
                        robot.pending.append((started_at + offset, lambda message=message: player.on_status(message)))
                    return SimpleNamespace(tts_resp=SimpleNamespace(is_success=True))
                player.call = call
                player.close = player.stop
                players.append(player)
                return player
            def host_checkpoint():
                now[0] += host_wait
            with self.subTest(host_wait=host_wait), \
                    patch('botbuddy.voice.audio.RobotAudio', buffered_robot), \
                    patch('botbuddy.voice.audio.NativeMedia', media), \
                    patch('botbuddy.integrations.primebot.native_media.time.monotonic', side_effect=lambda: now[0]):
                output = AudioOutput(host_checkpoint)
                try:
                    output.prepare(Mock())
                    if host_wait:
                        with self.assertRaisesRegex(AudioError, '提前停止'):
                            output.play(self.path)
                    else:
                        output.play(self.path)
                    self.assertFalse(players[0].submitted)
                finally:
                    output.close()


class NativeMediaTests(unittest.TestCase):
    def player(self):
        player = NativeMedia.__new__(NativeMedia)
        player.trace_id = 'owned'
        player.events = []
        player.submitted = True
        player.duration = 35
        player.requested_at = 1
        player.playing_status, player.end_status = 2, 3
        player.confirmed_terminal, player.failure_statuses = {3, 4}, {5, 7}
        player.stop_failed = False
        player.subscription = SimpleNamespace(get_publisher_count=lambda: 1)
        player.play_client = player.stop_client = SimpleNamespace(service_is_ready=lambda: True)
        return player

    def test_target_prefixed_enums_distinguish_stopped_from_error(self):
        import sys
        class StatusType:
            TTS_STATUS_TYPE_PLAYING = 2
            TTS_STATUE_TYPE_END = 3
            TTS_STATUS_TYPE_STOP = 4
            TTS_STATUS_TYPE_ERROR = 5
            TTS_STATUS_TYPE_NOT_INQUE = 7
        class Status:
            def __init__(self): self.tts_status = StatusType()
        with patch.dict(sys.modules, {'aimdk_msgs.msg': SimpleNamespace(TtsStatus=Status),
                'aimdk_msgs.srv': SimpleNamespace(PlayMediaFile=object, StopTtsTraceId=object)}):
            p = NativeMedia(SimpleNamespace(node=Mock(), qos=object()))
        self.assertEqual((p.playing_status, p.end_status), (2, 3))
        self.assertEqual(p.confirmed_terminal, {3, 4})
        self.assertTrue(p.failure_statuses.isdisjoint(p.confirmed_terminal))

    def test_waits_for_actual_subscription_match_before_play_request(self):
        p = self.player()
        p.submitted = False
        p.robot = Mock()
        p.play_type = SimpleNamespace(Request=lambda: SimpleNamespace(
            media_file_req=SimpleNamespace(priority_level=SimpleNamespace(value=0))))
        p.play_client = object()
        order = []
        p.robot.spin.side_effect = lambda **kwargs: order.append('spin')
        p.call = Mock(side_effect=lambda *args: (order.append('play'),
            SimpleNamespace(tts_resp=SimpleNamespace(is_success=True)))[1])
        with patch('botbuddy.integrations.primebot.native_media.matched_publishers', side_effect=[0, 0, 1]):
            p.start('/tmp/test/audio.wav', 1)
        self.assertEqual(order, ['spin', 'spin', 'play'])

    def test_cached_wav_uses_original_path_and_local_sample_rate(self):
        """模拟原厂服务受理和反馈，校验实际提交的文件、采样率及回调顺序。"""
        player = self.player()
        player.submitted = False
        player.play_type = SimpleNamespace(Request=lambda: SimpleNamespace(
            media_file_req=SimpleNamespace(priority_level=SimpleNamespace(value=0))))
        player.play_client = object()
        order = []
        def accept(client, request):
            """原厂接受播放后还没有发出开始和结束事件。"""
            media = request.media_file_req
            self.assertEqual(media.file_name, str(path))
            self.assertEqual(media.sample_rate, 16000)
            self.assertEqual(media.trace_id, player.trace_id)
            order.append('accepted')
            return SimpleNamespace(tts_resp=SimpleNamespace(is_success=True))
        def spin():
            """每次轮询投递下一条状态。"""
            status = next(states)
            order.append(status)
            player.on_status(SimpleNamespace(trace_id=player.trace_id, tts_status=SimpleNamespace(value=status)))
        states = iter([2, 3])
        player.robot = SimpleNamespace(spin=spin)
        player.call = accept
        with TemporaryDirectory() as root, patch('subprocess.Popen', side_effect=AssertionError('禁止外部进程')):
            path = Path(root) / 'prompt.wav'
            path.write_bytes(wav_16k(bytes(16000)))
            player.play(path, on_finished=lambda: order.append('finished'))
        self.assertEqual(order, ['accepted', 2, 3, 'finished'])

    def test_unmatched_subscription_never_submits_play(self):
        p = self.player()
        p.submitted = False
        p.robot, p.call = Mock(), Mock()
        with patch('botbuddy.integrations.primebot.native_media.matched_publishers', return_value=0),\
                patch('botbuddy.integrations.primebot.native_media.time.monotonic', side_effect=[0, 7]):
            with self.assertRaisesRegex(AudioError, '尚未匹配'):
                p.start('/tmp/test/audio.wav', 1)
        self.assertFalse(p.submitted)
        p.call.assert_not_called()

    def test_humble_match_count_uses_protected_rcl_handle(self):
        class Handle:
            pointer = 123
            entered = False
            def __enter__(self): self.entered = True
            def __exit__(self, *args): self.entered = False
        handle = Handle()
        def query(pointer, count):
            self.assertTrue(handle.entered)
            self.assertEqual(pointer, handle.pointer)
            count._obj.value = 2
            return 0
        with patch('ctypes.CDLL', return_value=SimpleNamespace(rcl_subscription_get_publisher_count=query)):
            self.assertEqual(matched_publishers(SimpleNamespace(handle=handle)), 2)
        self.assertFalse(handle.entered)

    def test_unavailable_match_query_is_not_treated_as_matched(self):
        with patch('ctypes.CDLL', side_effect=OSError()):
            with self.assertRaises(AudioError):
                matched_publishers(SimpleNamespace())

    def event(self, player, status, trace='owned', at=2):
        from unittest.mock import patch
        with patch('botbuddy.integrations.primebot.native_media.time.monotonic', return_value=at):
            player.on_status(SimpleNamespace(trace_id=trace, tts_status=SimpleNamespace(value=status)))

    def test_foreign_end_cannot_finish_own_playback(self):
        p = self.player()
        self.event(p, 2, at=2)
        self.event(p, 3, trace='other', at=37)
        self.assertIsNone(p.poll(now=38))
        self.assertTrue(p.submitted)

    def test_requires_started_and_full_duration(self):
        p = self.player()
        self.event(p, 3, at=37)
        with self.assertRaises(AudioError):
            p.poll(now=37)
        p = self.player()
        self.event(p, 2, at=2)
        self.event(p, 3, at=5)
        with self.assertRaises(AudioError):
            p.poll(now=5)

    def test_long_playback_finishes_on_real_end(self):
        p = self.player()
        self.event(p, 2, at=2)
        self.assertIsNone(p.poll(now=34))
        self.event(p, 3, at=37.2)
        self.assertTrue(p.poll(now=37.2))
        self.assertFalse(p.submitted)

    def test_error_or_stop_does_not_report_success(self):
        for status in (4, 5, 7):
            p = self.player()
            self.event(p, 2)
            self.event(p, status, at=10)
            with self.assertRaises(AudioError):
                p.poll(now=10)
            self.assertEqual(p.submitted, status in (5, 7))

    def test_missing_feedback_times_out_without_resubmit(self):
        p = self.player()
        with self.assertRaises(AudioError):
            p.poll(now=20)
        self.assertTrue(p.submitted)

    def test_missing_start_is_logged_before_an_unconfirmed_stop(self):
        """原厂受理文件后没有任何状态，清理超时不能掩盖开播超时。"""
        p = self.player()
        p.submitted = False
        p.robot = Mock()
        p.play_type, p.stop_type = Mock(), Mock()
        p.call = Mock()
        p.call.return_value.tts_resp.is_success = True
        with TemporaryDirectory() as root, patch('botbuddy.integrations.primebot.native_media.time') as timer:
            path = Path(root) / 'prompt.wav'
            path.write_bytes(wav_16k(bytes(32000)))
            timer.monotonic.side_effect = [0, 0, 13, 13, 13, 19]
            with self.assertLogs('botbuddy.integrations.primebot.native_media', level='INFO') as logs:
                with self.assertRaisesRegex(AudioError, '停止未确认'):
                    p.play(path)
            self.assertIn('MEDIA_ACCEPTED', logs.output[0])
            self.assertIn('开始未确认', logs.output[-1])
            self.assertIn(p.trace_id, logs.output[-1])
            self.assertEqual(p.call.call_count, 2)
            self.assertTrue(p.stop_failed)

    def test_stop_targets_only_own_trace_even_when_cancelled(self):
        p = self.player()
        p.stop_type = SimpleNamespace(Request=lambda: SimpleNamespace(trace_id=''))
        p.stop_client = object()
        p.robot = Mock()
        def call(client, request, cancellable):
            self.assertEqual(request.trace_id, 'owned')
            self.assertFalse(cancellable)
            self.event(p, 4, at=5)
        p.call = call
        p.stop()
        self.assertFalse(p.submitted)

    def test_error_during_stop_does_not_confirm_release_or_repeat_request(self):
        for status in (5, 7):
            p = self.player()
            p.stop_type = SimpleNamespace(Request=lambda: SimpleNamespace(trace_id=''))
            p.stop_client, p.robot = object(), Mock()
            p.events = [(2, status)]
            p.call = Mock()
            with patch('botbuddy.integrations.primebot.native_media.time.monotonic', side_effect=[0, 0, 6]):
                with self.assertRaisesRegex(AudioError, '停止未确认'):
                    p.stop()
            self.assertTrue(p.submitted)
            with self.assertRaisesRegex(AudioError, '未重复提交'):
                p.stop()
            p.call.assert_called_once()

    def test_natural_end_while_waiting_to_stop_needs_no_stop_request(self):
        p = self.player()
        p.stop_type = SimpleNamespace(Request=lambda: SimpleNamespace(trace_id=''))
        p.stop_client, p.call = object(), Mock()
        p.wait_feedback = lambda **kwargs: self.event(p, 3, at=37)
        p.stop()
        self.assertFalse(p.submitted)
        p.call.assert_not_called()

    def test_non_native_rate_cannot_reach_player_or_reopen_listening(self):
        """拒绝过期的 24 kHz 文件，不提交服务请求，也不调用接话回调。"""
        player = self.player()
        player.robot, player.start, player.stop = Mock(), Mock(), Mock()
        player.poll = lambda: True
        opened = Mock()
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'old.wav'
            with wave.open(str(path), 'wb') as output:
                output.setparams((1, 2, 24000, 0, 'NONE', ''))
                output.writeframes(bytes(48000))
            with self.assertRaisesRegex(AudioError, '16 kHz'):
                player.play(path, on_finished=opened)
            player.start.assert_not_called()
            opened.assert_not_called()
            self.assertEqual(list(path.parent.iterdir()), [path])
