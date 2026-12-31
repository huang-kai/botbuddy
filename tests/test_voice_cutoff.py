"""从原厂话题输入事件，检查门控服务收到的请求及交给会话的语句。"""
import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from botbuddy.integrations.primebot.robot_audio import RobotAudio, AudioError
from botbuddy.integrations.primebot.voice_cutoff import CutoffVoiceInput
from test_t1 import SDK_ROOT, message_class


class CutoffTests(unittest.TestCase):
    """以两种机型的门控消息模拟完整语音窗口和退出清理。"""
    def setUp(self):
        """隔离运行目录，固定时钟并初始化模拟的服务状态。"""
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
        """优先解析机载 SDK 定义，缺少 SDK 时使用仅供离线测试的类型。"""
        sdk = SDK_ROOT / ('qyro-' + series + '-sdk') / 'aimdk_msgs'
        if sdk.exists():
            definitions = {p.stem: p.read_text() for p in sdk.rglob('*.msg')}
            definitions['Request'], definitions['Response'] = (sdk / 'agent/srv/SetVoiceCutoff.srv').read_text().split('\n---\n')
            cache = {}
            kws, vad, tts, request, response = (message_class(name, definitions, cache)
                                                for name in ('KwsResult', 'VadResult', 'TtsResult', 'Request', 'Response'))
        else:
            class Request:
                """最小门控请求定义。"""
                MASK_VAD, MASK_ALL = 7, 63
            class Kws:
                """最小唤醒消息定义。"""
                keyword = event_id = ''
                header = NS(stamp=NS(sec=0, nanosec=0))
            class Vad:
                """最小语音分段消息定义。"""
                BOS, CONTINUE, EOS = 1, 2, 3
                event_id, vad_state, pcm = '', 0, b''
                header = NS(stamp=NS(sec=0, nanosec=0))
            class Tts:
                """用事件号和终态关联原厂唤醒应答。"""
                STATE_STARTED, STATE_FINISHED, STATE_INTERRUPTED, STATE_FAILED = 1, 2, 3, 4
                event_id, state = '', 0
                header = NS(stamp=NS(sec=0, nanosec=0))
            def response():
                """按服务约定构造嵌套响应头。"""
                return NS(header=NS(header=NS(code=0), status=NS(value=0)))
            kws, vad, tts, request = Kws, Vad, Tts, Request
        self.kws, self.vad, self.tts = kws, vad, tts
        modules = {
            'aimdk_msgs': NS(), 'aimdk_msgs.msg': NS(KwsResult=kws, VadResult=vad, TtsResult=tts),
            'aimdk_msgs.srv': NS(SetVoiceCutoff=NS(Request=request, Response=response)),
            'rclpy': NS(), 'rclpy.qos': NS(QoSProfile=lambda **kw: NS(**kw),
                ReliabilityPolicy=NS(BEST_EFFORT='best_effort'), DurabilityPolicy=NS(VOLATILE='volatile')),
        }
        sdk_modules = patch.dict(sys.modules, modules)
        sdk_modules.start()
        self.addCleanup(sdk_modules.stop)
        def subscribe(kind, topic, callback, qos):
            """记录话题回调并检查实时音频的订阅策略。"""
            self.assertEqual((qos.depth, qos.reliability, qos.durability), (10, 'best_effort', 'volatile'))
            self.assertNotIn(topic, self.subscriptions)
            self.subscriptions[topic] = callback
            return NS(topic=topic)
        def send(req):
            """记录门控档位和规则，模拟服务应答。"""
            self.requests.append((req.mask, list(req.rules)))
            result = response()
            result.header.header.code, result.header.status.value = self.code, self.status
            return NS(done=lambda: True, result=lambda: result)
        def client(kind, name):
            """只允许向约定的语音门控服务发送请求。"""
            self.assertEqual(name, '/aima/agent/speech/cutoff')
            return NS(service_is_ready=lambda: True, call_async=send)
        robot = RobotAudio.__new__(RobotAudio)
        robot.node = NS(create_client=client, destroy_client=lambda _: None, create_subscription=subscribe,
                        destroy_subscription=lambda handle: self.subscriptions.pop(handle.topic),
                        count_publishers=lambda _: 1,
                        get_clock=lambda: NS(now=lambda: NS(nanoseconds=int(self.now * 1e9))))
        return robot

    def microphone(self, series='t1', *, directional=False):
        """启动模拟输入并注册测试结束后的清理。"""
        mic = CutoffVoiceInput(self.runtime, self.robot(series), directional=directional)
        self.addCleanup(mic.close)
        mic.prepare()
        mic.start()
        return mic

    def publish(self, state=None, event='turn', pcm=b'\x01\x00' * 1600, stamp=None, doa=0, mode=0):
        """向原有订阅注入唤醒事件或语音片段。"""
        if state is None:
            msg = self.kws()
            msg.keyword = 'yuan2 zai3'
            msg.doa, msg.doa_mode = doa, mode
            topic = '/aima/agent/kws_result'
        else:
            msg = self.vad()
            msg.vad_state, msg.pcm = state, pcm
            topic = '/aima/agent/vad_result'
        msg.event_id = event
        msg.header = self.header(stamp)
        if topic in self.subscriptions:
            self.subscriptions[topic](msg)

    def header(self, stamp=None):
        """让模拟消息和节点时钟使用相同的纳秒时间戳。"""
        sec, ns = divmod(int((self.now if stamp is None else stamp) * 1e9), 10**9)
        return NS(stamp=NS(sec=sec, nanosec=ns))

    def reply(self, event='turn', state=2, stamp=None):
        """只通过原厂播报话题驱动唤醒应答。"""
        msg = self.tts()
        msg.event_id, msg.state, msg.header = event, state, self.header(stamp)
        self.subscriptions['/aima/agent/tts_result'](msg)

    def open_window(self, mic, event='turn'):
        """正常唤醒，等待同一事件的原厂回答结束。"""
        self.publish(event=event)
        mic.check_health()
        self.reply(event)
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')

    def settle(self, mic):
        """推进时钟越过相邻分段的合并期限。"""
        self.now += .45
        mic.check_health()

    def test_t1_wake_reply_excludes_early_fragment(self):
        """按 T1 的 315ms 短段和 909ms 应答结束顺序重放，不提交唤醒声。"""
        mic = self.microphone()
        self.publish(event='first')
        mic.check_health()
        self.now += .008
        self.reply('first', 1)
        self.now = 100.233
        self.publish(1, 'echo', bytes(7680))
        self.now = 100.315
        self.publish(3, 'echo', bytes(3520))
        self.reply('another')
        self.reply('first', stamp=90)
        self.settle(mic)
        self.assertEqual(self.requests, [(7, [])])
        self.assertTrue(mic.events.empty())
        self.now = 100.909
        self.reply('first')
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
        self.assertEqual(self.requests[-1], (7, []))
        self.publish(1, 'late-echo', stamp=100.3)
        self.publish(3, 'late-echo')
        self.publish(1, 'question', b'ab' * 16000)
        self.publish(3, 'question', b'cd' * 8000)
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait()[2], b'ab' * 16000 + b'cd' * 8000)
        self.assertTrue(mic.events.empty())

    def test_rewake_discards_current_and_pending_speech(self):
        """听到重复唤醒时，既要丢弃尚未结束的声音，也要撤销等待合并的那段。"""
        mic = self.microphone()
        self.open_window(mic, 'first')
        for i in range(2):
            self.now += 12
            self.publish(1, 'wake-sound', bytes(12160))
            if i:
                self.publish(3, 'wake-sound', bytes(16704))
            self.now += .1
            key = 'next' + str(i)
            self.publish(event=key)
            mic.check_health()
            self.now += .008
            self.publish(3, 'wake-sound', bytes(16704))
            self.reply('first')
            self.settle(mic)
            self.assertTrue(mic.events.empty())
            self.assertEqual(self.requests, [(7, [])])
            self.reply(key)
            mic.check_health()
            self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
            self.assertIsNone(mic.buffer)
            self.assertEqual(self.requests[-1], (7, []))
            self.publish(event=key)
            mic.check_health()
            self.assertTrue(mic.events.empty())
            self.assertEqual(mic.phase, 'listening')
        self.assertGreater(mic.deadline, 150)

    @patch('botbuddy.integrations.primebot.voice_direction.WakeDirection.start')
    def test_direction_lifecycle_in_standby_and_exclusive(self, start):
        """默认不打开阵列，开启时首次唤醒前就准备测向，超时清空目标，独占时释放。"""
        mic = self.microphone()
        self.open_window(mic)
        mic.close()
        start.assert_not_called()
        mic = self.microphone(directional=True)
        start.assert_called_once_with()
        self.assertEqual(self.requests[-1], (7, []))
        with patch.object(mic.direction, 'close', wraps=mic.direction.close) as close:
            self.open_window(mic)
            self.now += 31
            mic.check_health()
            self.assertEqual(mic.phase, 'waiting')
            close.assert_not_called()
            generation = mic.suspend_interaction(mic.generation)
            close.assert_called_once()
            start.reset_mock()
            mic.reset_interaction(generation)
            start.assert_called_once_with()
            mic.close()
            self.assertEqual(close.call_count, 2)

    @patch('botbuddy.integrations.primebot.voice_direction.WakeDirection.start')
    def test_direction_follows_each_wake_and_does_not_block_a_new_wake(self, start):
        """切换实际唤醒角度后，过滤旧声源，过期回调和重复唤醒不改变新方向。"""
        from test_voice_direction import heading
        mic = self.microphone(directional=True)
        start.assert_called_once_with()
        def frames(angle):
            """合成一次说话结束之前的方向序列。"""
            for n in range(10):
                mic.direction.samples.append((self.now - .4 + n * .04, heading(angle), .8))
        def segment(name, angle):
            """在同一段原厂语音期间提供稳定的时差。"""
            self.now += 1
            self.publish(1, name, bytes(12160))
            self.now += .6
            frames(angle)
            self.publish(3, name)
            self.settle(mic)
        for key, angle, old in [('first', 235, 70), ('second', 70, 235)]:
            self.now += 1
            frames(angle)
            self.publish(event=key, doa=angle, mode=1)
            self.now += .9
            self.reply(key)
            mic.check_health()
            self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
            self.publish(event=key, doa=old, mode=1)
            before = mic.deadline
            segment('off-axis', old)
            self.assertTrue(mic.events.empty())
            self.assertEqual(mic.deadline, before)
            segment('on-axis', angle)
            self.assertEqual(mic.events.get_nowait()[1], 'utterance')
            mic.idle(mic.generation)
            mic.listen(mic.generation)
        self.assertEqual(self.requests, [(7, [])])
        self.now += 31
        mic.check_health()
        self.assertIsNone(mic.direction.target)
        self.assertEqual(self.requests[-1], (7, []))

    @patch('botbuddy.integrations.primebot.voice_direction.WakeDirection.start')
    def test_side_speech_cannot_contaminate_a_pending_sentence(self, _start):
        """合并等待期间别处插话，仍只发送唤醒者的原句，计时不因插话延长。"""
        mic = self.microphone(directional=True)
        self.open_window(mic)
        with patch.object(mic.direction, 'accept', side_effect=[True, False]):
            self.publish(1, 'user', b'ab' * 6080)
            self.publish(3, 'user', b'cd' * 400)
            self.now += .15
            self.publish(1, 'other', b'xy' * 6080)
            self.now += .35
            self.publish(3, 'other')
            mic.check_health()
        self.assertEqual(mic.events.get_nowait()[2], b'ab' * 6080 + b'cd' * 400)
        self.assertEqual(mic.spoken_at, 100)

    def test_wake_during_processing_invalidates_old_playback_callback(self):
        """上一轮的播放回调不能清除新唤醒，旧的未消费指令不得进入后续计划。"""
        mic = self.microphone()
        self.open_window(mic)
        previous = mic.generation
        self.publish(1)
        self.publish(3)
        self.settle(mic)
        self.publish(event='new', doa=103, mode=1)
        self.assertTrue(mic.events.empty())
        mic.listen(previous)
        self.reply('new')
        mic.check_health()
        deadline = mic.deadline
        self.now += 9
        mic.listen(previous)
        self.assertEqual(mic.deadline, deadline)
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')

    def test_rewake_during_standby_sdk_playback_opens_a_new_window(self):
        """待机发起的 SDK 播报也能被唤醒，旧任务收尾不能撤销新订阅。"""
        mic = self.microphone()
        old = mic.generation
        mic.idle(old)
        mic.playback_generation = old
        self.assertIsNone(mic.vad_subscription)
        self.publish(event='speaker')
        mic.playback_generation = None
        mic.wait_for_listening(old)
        self.assertFalse(mic.current(old))
        self.assertEqual(mic.phase, 'waking')
        self.reply('speaker')
        mic.check_health()
        self.assertEqual(mic.phase, 'listening')
        self.assertEqual(mic.deadline, self.now + 30)
        self.assertEqual([mask for mask, _ in self.requests], [7])

    def test_wake_timeout_and_interrupted_or_failed_reply(self):
        """没有起始、丢失结束、应答中断或失败均不能让门控永久卡住。"""
        mic = self.microphone('q1')
        for i, state in enumerate((None, 1, 3, 4)):
            key = 'wake' + str(i)
            self.publish(event=key)
            mic.check_health()
            if state:
                self.reply(key, state)
            if state in (1, None):
                elapsed = 30 if state else 1.5
                self.now += elapsed - .01
                mic.check_health()
                self.assertTrue(mic.events.empty())
                self.assertEqual(self.requests[-1], (7, []))
                self.now += .02
            mic.check_health()
            if state == 1:
                self.assertEqual(mic.events.get_nowait()[1], 'timeout')
                self.assertEqual(self.requests[-1], (7, []))
                continue
            self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
            self.assertEqual(mic.phase, 'listening')
            self.now += 1

    def test_new_wake_replaces_pending_reply_and_ignores_delayed_events(self):
        """应答未结束又唤醒，只以新应答为准，旧唤醒即使重投也不能重置计时。"""
        mic = self.microphone()
        self.publish(event='old')
        self.reply('old', 1)
        self.now += .3
        self.publish(event='new')
        self.reply('old')
        self.publish(event='old', stamp=0)
        mic.check_health()
        self.assertTrue(mic.events.empty())
        self.assertEqual(self.requests, [(7, [])])
        self.now += .8
        self.reply('new')
        self.reply('new', 1)
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
        self.assertAlmostEqual(mic.deadline, 131.1)

    def test_long_wake_reply_preserves_first_native_preroll_after_end(self):
        """长应答中开始的语句丢弃，终态后首帧含 380ms 预录音，调度稍晚也完整接收。"""
        mic = self.microphone()
        self.publish()
        self.reply(state=1)
        self.now += 4
        mic.check_health()
        self.publish(1, 'echo')
        self.now += 1
        self.reply(stamp=104.98)
        mic.check_health()
        self.assertAlmostEqual(mic.deadline, 134.98)
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
        self.publish(3, 'echo')
        self.publish(1, 'near', b'ab' * 6080, stamp=104.99)
        self.publish(3, 'near')
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait()[2], b'ab' * 6080 + b'\x01\x00' * 1600)

    def test_merge_wait_does_not_discard_sentence_completed_before_limit(self):
        """首尾帧在 18 秒内收齐，合并等待本身不应使合法的录音失效。"""
        mic = self.microphone()
        self.open_window(mic)
        self.publish(1)
        for _ in range(6):
            self.now += 2.9
            self.publish(2)
        self.now = 117.9
        self.publish(3)
        self.now = 118.1
        mic.check_health()
        self.assertTrue(mic.events.empty())
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait()[1], 'utterance')

    def test_adjacent_segments_keep_order_and_reset_after_reply(self):
        """不同事件号相隔 320ms 和 160ms，合成一次提交，播报完重新计时。"""
        mic = self.microphone()
        self.open_window(mic)
        for gap, marker in ((1, b'aa'), (.32, b'bb'), (.16, b'cc')):
            self.now += gap
            mic.check_health()
            self.assertTrue(mic.events.empty())
            self.publish(1, marker, marker * 1600)
            self.now += .5
            mic.check_health()
            self.assertTrue(mic.events.empty())
            self.publish(3, marker, marker * 1600)
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait(), (0, 'utterance', b'aa'*3200 + b'bb'*3200 + b'cc'*3200))
        mic.idle(0)
        mic.listen(0)
        self.assertEqual(mic.deadline, self.now + 30)
        self.assertTrue(mic.events.empty())

    def test_late_bos_does_not_extend_earlier_utterance(self):
        """即使主循环还没轮询，超过合并期限的新起始也不能抢走第一句。"""
        mic = self.microphone()
        self.open_window(mic)
        self.publish(1, 'one')
        self.publish(3, 'one')
        self.now += .5
        self.publish(1, 'two')
        self.publish(3, 'two')
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait()[2], b'\x01\x00' * 3200)
        self.assertTrue(mic.events.empty())

    def test_merged_utterance_cannot_bypass_size_guard(self):
        """合并时按整句限制长度，不能把过长语句的前半条当指令。"""
        mic = self.microphone()
        self.open_window(mic)
        for event in ('one', 'two'):
            self.publish(1, event, bytes(8 * 32000))
            self.publish(3, event)
        self.settle(mic)
        self.assertTrue(mic.events.empty())
        self.assertIsNone(mic.buffer)

    def test_waits_for_keyword_and_requires_new_wake_at_30_seconds(self):
        """门控固定为 7，休眠时只有唤醒与应答订阅，再次唤醒能接收首句。"""
        mic = self.microphone()
        standby = {'/aima/agent/kws_result', '/aima/agent/tts_result'}
        vad = '/aima/agent/vad_result'
        self.assertEqual(set(self.subscriptions), standby)
        self.publish(1)
        self.publish(3)
        self.assertTrue(mic.events.empty())
        self.assertEqual(self.requests, [(7, [])])
        self.publish()
        self.assertIn(vad, self.subscriptions)
        self.reply()
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
        self.now = 129
        mic.check_health()
        self.assertIn(vad, self.subscriptions)
        self.now = 130
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.assertEqual(set(self.subscriptions), standby)
        self.publish(1)
        self.publish(3)
        self.publish(stamp=101)
        mic.check_health()
        self.assertTrue(mic.events.empty())
        self.open_window(mic, event='new')
        self.publish(1, 'question')
        self.publish(3, 'question')
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait()[1], 'utterance')
        mic.close()
        self.assertFalse(self.subscriptions)
        self.assertEqual(self.requests, [(7, []), (63, [])])

    def test_q1_only_passes_one_complete_current_event_including_bos_and_eos_samples(self):
        """Q1 按事件编号合并首尾在内的整句采样。"""
        mic = self.microphone('q1')
        self.open_window(mic)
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
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait(), (0, 'utterance', b'ab' * 1600 + b'cd' * 1600 + b'ef' * 1600))
        self.assertTrue(mic.events.empty())
        mic.close()
        self.assertEqual(self.requests[-1], (63, []))
        self.assertFalse(self.subscriptions)

    def test_old_subscription_cannot_deliver_frames_to_next_window(self):
        """旧订阅排队的消息即使没有采集时间，也不能进入新一轮对话。"""
        mic = self.microphone()
        self.open_window(mic, 'one')
        stale = self.subscriptions['/aima/agent/vad_result']
        self.now += 30
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.open_window(mic, 'two')
        for state in (1, 3):
            stale(NS(vad_state=state, pcm=bytes(6400), event_id='stale', header=self.header(0)))
        self.settle(mic)
        self.assertTrue(mic.events.empty())

    def test_subscription_failure_does_not_leave_ownership_or_submit_audio(self):
        """创建分段订阅失败时结束会话，关闭原有订阅并恢复全开。"""
        mic = self.microphone()
        with patch.object(mic.robot.node, 'create_subscription', side_effect=RuntimeError('offline')):
            with self.assertRaisesRegex(AudioError, 'VAD 订阅失败'):
                self.publish()
        self.assertTrue(mic.events.empty())
        mic.close()
        self.assertFalse(self.subscriptions)
        self.assertEqual(self.requests, [(7, []), (63, [])])

    def test_cancelled_exit_still_requests_full_mask_with_empty_rules_once(self):
        """收到取消信号后仍应请求一次全开并清空规则。"""
        from botbuddy.integrations.primebot.robot_audio import CANCEL
        mic = self.microphone('q1')
        calls = []
        def restore(client, request, *, cancellable):
            """记录恢复请求是否忽略了已经触发的退出信号。"""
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
        """检查恢复失败会向调用方报告。"""
        mic = self.microphone()
        self.status = 2
        with self.assertRaisesRegex(AudioError, 'mask=63'):
            mic.close()
        self.assertEqual(self.requests[-1], (63, []))
        self.assertEqual(mic.mask, 7)
        self.assertFalse(self.subscriptions)

    def test_rejected_first_mask_does_not_replace_another_apps_rules_on_cleanup(self):
        """首次写入被明确拒绝时不再覆盖其他应用的策略。"""
        self.status = 2
        with self.assertRaises(AudioError):
            self.microphone()
        self.doCleanups()
        self.assertEqual(self.requests, [(7, [])])
        self.assertFalse(self.subscriptions)

    def test_unknown_first_response_also_attempts_restore(self):
        """首次写入结果未知时仍尝试恢复全开。"""
        self.status = 0
        with self.assertRaises(AudioError):
            self.microphone()
        self.status = 1
        self.doCleanups()
        self.assertEqual(self.requests, [(7, []), (63, [])])

    def test_unconfirmed_reclaim_stops_future_capture_and_restores_on_exit(self):
        """独占交还时门控未确认，停止收音并在退出时恢复。"""
        mic = self.microphone()
        generation = mic.suspend_interaction(0)
        with patch.object(mic.robot, 'call', side_effect=AudioError('响应超时')) as call:
            with self.assertRaises(AudioError):
                mic.reset_interaction(generation)
            self.publish(1)
            self.publish(3)
            self.assertTrue(mic.events.empty())
            with self.assertRaises(AudioError):
                mic.check_health()
            call.assert_called_once()
        mic.close()
        self.assertEqual(self.requests[-1], (63, []))

    def test_rejected_audio_cannot_renew_the_listening_window(self):
        """原厂误报全静音和不足 200ms 的整句时，既不送模型也不延后退订。"""
        mic = self.microphone()
        self.open_window(mic)
        for second, samples in ((110, b'ab' * 3184), (120, bytes(6400)), (129, bytes(16000))):
            with self.subTest(second=second):
                self.now = second
                self.publish(1, pcm=samples[:1600])
                self.publish(3, pcm=samples[1600:])
                self.settle(mic)
                self.assertTrue(mic.events.empty())
                self.assertEqual(mic.deadline, 130)
        self.now = 130
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.assertNotIn('/aima/agent/vad_result', self.subscriptions)

    def test_two_short_segments_can_complete_one_quiet_utterance(self):
        """两段各 100 毫秒的低音量短答按整句判断，不提前丢弃首段。"""
        mic = self.microphone()
        self.open_window(mic)
        for event in ('first', 'second'):
            self.now += .2
            self.publish(1, event, b'\x01\x00' * 800)
            self.publish(3, event, b'\xff\xff' * 800)
            self.assertTrue(mic.events.empty())
            self.assertEqual(mic.deadline, 130)
        tail = self.now
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait()[2], (b'\x01\x00' * 800 + b'\xff\xff' * 800) * 2)
        self.assertEqual(mic.deadline, tail + 30)

    def test_merge_across_deadline_requires_a_valid_start_inside_window(self):
        """截止前已收到有效语音时保留紧随的后半句，纯静音不能让过期指令混入。"""
        mic = self.microphone()
        self.open_window(mic)
        self.now = 129.8
        self.publish(1, 'quiet', bytes(3200))
        self.publish(3, 'quiet', bytes(3200))
        self.now = 130.1
        self.publish(1, 'late')
        self.publish(3, 'late')
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.open_window(mic, 'again')
        self.now += 29.8
        self.publish(1, 'first', b'ab' * 1600)
        self.publish(3, 'first', b'cd' * 1600)
        self.now += .3
        self.publish(1, 'second', b'ef' * 1600)
        self.publish(3, 'second', b'gh' * 1600)
        tail = self.now
        self.settle(mic)
        self.assertEqual(mic.events.get_nowait()[2], b'ab' * 1600 + b'cd' * 1600 + b'ef' * 1600 + b'gh' * 1600)
        self.assertEqual(mic.deadline, tail + 30)

    def test_rms_200_is_observation_only_even_with_preroll(self):
        """整句低于阈值、只有尾帧响或恰好达到 200 时，均按原样送出并从尾帧续时。"""
        mic = self.microphone()
        self.open_window(mic)
        for pcm, rms, peak, frames in (
                (b'\xc7\x00' * 3200, '199.0', '199.0', '0/10'),
                (b'\x38\xff' * 3200, '200.0', '200.0', '10/10'),
                (bytes(12160) + b'\x90\x01' * 320, '89.4', '400.0', '1/20'),
                (bytes(6400) + b'\x00\x80', '579.2', '32768.0', '1/11'),
                (bytes(6400) + b'\x01\x00', '0.0', '1.0', '0/11')):
            with self.subTest(frames=frames):
                self.now += 1
                self.publish(1, pcm=pcm[:-640])
                self.publish(3, pcm=pcm[-640:])
                tail = self.now
                with self.assertLogs('botbuddy.integrations.primebot.voice_cutoff', level='INFO') as output:
                    self.settle(mic)
                self.assertEqual(mic.events.get_nowait()[2], pcm)
                self.assertEqual(mic.deadline, tail + 30)
                mic.listen(mic.generation, reset_deadline=False)
                log = ' '.join(output.output)
                self.assertIn('rms_mode=observe', log)
                self.assertIn(' rms=' + rms, log)
                self.assertIn('max_frame_rms=' + peak, log)
                self.assertIn('frames_ge_200=' + frames, log)

    @patch('botbuddy.integrations.primebot.voice_direction.WakeDirection.start')
    def test_wake_at_timeout_keeps_recent_measurements_but_not_previous_target(self, _start):
        """唤醒词跨越超时边界时仍能取到前半句时差，过期数据不能选中前一个人。"""
        from test_voice_direction import heading
        mic = self.microphone(directional=True)
        self.open_window(mic)
        mic.direction.target = heading(180)
        for n in range(8):
            mic.direction.samples.append((128 + .04 * n, heading(180), .8))
        for n in range(4):
            mic.direction.samples.append((129.8 + .04 * n, heading(0), .8))
        self.now = 130
        mic.check_health()
        self.assertIsNone(mic.direction.target)
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.now = 130.05
        self.publish(event='fresh', doa=0, mode=1)
        self.assertIsNotNone(mic.direction.target)
        self.assertGreater(mic.direction.target[0], .5)

    def test_discarded_audio_cannot_keep_the_window_open(self):
        """噪声返回得晚也要按原期限退订，旧请求不得缩短重新唤醒的期限。"""
        mic = self.microphone()
        self.open_window(mic)
        for t in (115, 129):
            self.now = t
            self.publish(1)
            self.publish(3)
            self.settle(mic)
            generation, event, _ = mic.events.get_nowait()
            self.assertEqual(event, 'utterance')
            self.now += 1
            mic.ignore_utterance(generation)
            if t == 115:
                self.assertEqual(mic.deadline, 130)
                self.assertEqual(mic.phase, 'listening')
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.assertEqual(mic.phase, 'waiting')
        self.open_window(mic, 'fresh')
        self.now += 1
        self.publish(1)
        self.publish(3)
        self.settle(mic)
        self.open_window(mic, 'switch')
        mic.ignore_utterance(generation)
        self.assertEqual(mic.deadline, self.now + 30)

    def test_complete_vad_renews_window_even_without_a_spoken_response(self):
        """尾帧刷新计时，模型未播报时也保留 30 秒；重复唤醒不能重开过期窗口。"""
        mic = self.microphone()
        self.open_window(mic, event='kw1')
        self.now = 129
        self.publish(1)
        self.publish(3)
        self.settle(mic)
        mic.events.get_nowait()
        mic.idle(0)
        self.now = 131
        mic.listen(0, reset_deadline=False)
        self.now = 158.99
        mic.check_health()
        self.assertTrue(mic.events.empty())
        self.assertIn('/aima/agent/vad_result', self.subscriptions)
        self.now = 159
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        self.publish(event='kw1', stamp=0)
        mic.check_health()
        self.assertTrue(mic.events.empty())
        self.assertNotIn('/aima/agent/vad_result', self.subscriptions)
        self.assertEqual(self.requests, [(7, [])])

    def test_gate_stays_open_but_audio_waits_for_playback_then_gets_full_window(self):
        """应答、处理和播音期间保留订阅，播完才计时，旧回声和残句均不提交。"""
        mic = self.microphone()
        self.publish()
        mic.check_health()
        self.assertEqual(self.requests, [(7, [])])
        self.now += 1
        self.reply()
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'native_listening')
        self.assertEqual(mic.deadline, 131)
        self.now = 112
        self.publish(1)
        self.publish(3)
        self.settle(mic)
        generation, kind, _ = mic.events.get_nowait()
        self.assertEqual(kind, 'utterance')
        mic.idle(generation)
        self.publish(1, 'echo')
        self.now = 152
        mic.listen(generation)
        self.publish(3, 'echo')
        self.assertEqual(self.requests, [(7, [])])
        self.assertEqual(mic.deadline, 182)
        self.now = 181.999
        mic.check_health()
        self.assertTrue(mic.events.empty())
        self.now = 182
        mic.check_health()
        self.assertEqual(mic.events.get_nowait()[1], 'timeout')
        mic.listen(generation)
        self.assertEqual(self.requests[-1], (7, []))
        self.assertTrue(mic.events.empty())

    def test_long_task_announcement_renews_window_and_health_loss_prevents_reopening(self):
        """长任务中的实际播报会续时，接口离线时不能继续收音。"""
        mic = self.microphone()
        self.open_window(mic)
        self.publish(1)
        self.publish(3)
        self.settle(mic)
        mic.idle(0)
        self.now = 129
        self.assertFalse(mic.window_expired())
        self.now += 1
        self.assertTrue(mic.window_expired())
        mic.playback_finished(0)
        self.assertFalse(mic.window_expired())
        self.assertEqual(mic.deadline, 160)
        self.assertEqual(mic.phase, 'muted')
        mic.robot.node.count_publishers = lambda topic: 0
        with self.assertRaises(AudioError):
            mic.check_health()
        with self.assertRaises(AudioError):
            mic.listen(0)
        self.assertEqual(self.requests, [(7, [])])
        self.assertEqual(mic.phase, 'muted')

    def test_unfinished_legacy_session_blocks_cutoff_writes(self):
        """遗留恢复记录未处理时禁止写门控。"""
        (self.runtime / 'agent_mode.json').write_text('{}')
        with self.assertRaisesRegex(AudioError, 'agent_mode'):
            self.microphone()
        self.assertEqual(self.requests, [])

    def test_incompatible_message_header_cannot_enable_cutoff(self):
        """不兼容的消息头在接管前被拒绝。"""
        robot = self.robot()
        with patch.dict(sys.modules, {'aimdk_msgs.msg': NS(
                KwsResult=lambda: NS(event_id='', keyword=''), TtsResult=self.tts, VadResult=self.vad)}):
            mic = CutoffVoiceInput(self.runtime, robot)
            self.addCleanup(mic.close)
            with self.assertRaisesRegex(AudioError, 'KwsResult'):
                mic.prepare()
        self.assertFalse(self.requests)

    def test_missing_service_definitions_fail_before_writing(self):
        """缺少接口定义时不会发出门控请求。"""
        with patch.dict(sys.modules, {'aimdk_msgs.srv': NS(), 'aimdk_msgs.msg': NS()}):
            from botbuddy.integrations.primebot.voice_cutoff import cutoff_types
            with self.assertRaisesRegex(AudioError, 'SetVoiceCutoff'):
                cutoff_types()
        self.assertFalse(self.requests)

    def dialogue(self, inputs, responses, registry=None, *, on_play=None, **options):
        """模拟原厂订阅、模型和音频输出，驱动实际语音主循环。"""
        from botbuddy.config.storage import config_path, write_config
        from botbuddy.core.engine import Context
        from botbuddy.skills.registry import Registry
        from botbuddy.voice.session import serve
        robot = self.robot('q1')
        def spin(seconds=.05, **kwargs):
            """按测试顺序向主循环注入事件。"""
            if seconds == 0:
                return
            action = next(events)
            if action == 'stop':
                raise KeyboardInterrupt()
            if action == 'tick':
                return
            if action == 'timeout':
                self.now += 31
            elif action is None or isinstance(action, str):
                self.publish(event=action or 'turn')
                self.reply(action or 'turn')
            else:
                self.publish(action)
                if action == 3:
                    self.now += .45
        events = iter([*inputs, 'stop'])
        robot.spin = spin
        played = []
        def play(path, on_finished=None, on_started=None):
            """模拟原厂开始、播报中的主节点检查和自然结束。"""
            played.append(path.read_bytes())
            if on_started:
                on_started()
            if on_play:
                on_play(len(played), output.call_args.args[0])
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
            stack.enter_context(patch('botbuddy.integrations.primebot.robot_audio.audio_session',
                                      return_value=contextlib.nullcontext(robot)))
            output = stack.enter_context(patch('botbuddy.voice.audio.AudioOutput',
                                               return_value=NS(prepare=lambda host: None, play=play,
                                                               close=lambda: None, ensure_idle=lambda: None)))
            opener = stack.enter_context(patch('urllib.request.build_opener'))
            http = opener.return_value.open
            http.side_effect = [io.BytesIO(r if isinstance(r, bytes) else json.dumps(r).encode()) for r in responses]
            with self.assertRaises(KeyboardInterrupt):
                serve(registry, Context(), sdk_bridge='off', **options)
        return played, [call.args[0] for call in http.call_args_list]

    def test_inaudible_turns_are_silent_and_missing_arguments_still_get_a_question(self):
        """连续无效输入和空回复不播报、不记忆，保留正常的补参追问。"""
        from test_tts import tts_fixture
        wav, result = tts_fixture()
        call = {'type': 'function', 'id': 'ignore', 'function': {
            'name': 'voice_control', 'arguments': json.dumps({'words': '无有效语音'})}}
        silent = {'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [call]}}]}
        empty = {'choices': [{'finish_reason': 'stop', 'message': {'content': ''}}]}
        question = '你想打开哪个房间的灯？'
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': question}}]}
        played, requests = self.dialogue(['kw1', *([1, 3] * 4)], [silent, silent, empty, answer, result, wav])
        self.assertEqual(played, [wav])
        self.assertEqual(json.loads(requests[4].data)['input']['text'], question)
        for request in requests[:4]:
            self.assertEqual(len(json.loads(request.data)['messages']), 2)

    def test_default_session_only_uses_omni_and_mandarin(self):
        """只配置百炼连接即可用默认普通话规划。"""
        from test_tts import tts_fixture
        wav, result = tts_fixture()
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': '你好。'}}]}
        played, requests = self.dialogue(['wake', 1, 3], [answer, result, wav])
        first, second, download = requests
        self.assertIn('普通话', json.loads(first.data)['messages'][0]['content'])
        self.assertNotIn('language_hints', json.loads(second.data)['input'])
        self.assertEqual(played, [wav])
        self.assertEqual([mask for mask, _ in self.requests], [7, 63])

    def test_rewake_during_story_skips_remaining_audio_and_preserves_completed_history(self):
        """在第一段播放时重新唤醒，验证下一轮只看见之前完整播出的回答。"""
        from test_tts import tts_fixture
        wav, _ = tts_fixture()
        story = '甲' * 64 + '。' + '乙' * 64 + '。' + '丙' * 52
        replies = ['四乘六是二十四。', story, '再加五是二十九。']
        responses = [{'choices': [{'finish_reason': 'stop', 'message': {'content': text}}]} for text in replies]

        def interrupt(index, checkpoint):
            """无效唤醒和普通分段不打断，新的唤醒使旧回调立即失效。"""
            if index == 2:
                self.publish(event='wake')
                self.publish(1)
                self.publish(3)
                checkpoint()
                self.now += .3
                self.publish(event='again')
                self.reply('again')
                checkpoint()

        with patch('botbuddy.voice.speech_cache.synthesize_wav', return_value=wav) as synth, \
                self.assertLogs('botbuddy', 'INFO') as logs:
            played, requests = self.dialogue(['wake', 1, 3, 1, 3, 'tick', 1, 3], responses, on_play=interrupt)
        self.assertEqual(len(played), 3)
        self.assertEqual(len(requests), 3)
        self.assertNotIn('丙' * 52, [call.args[0] for call in synth.call_args_list])
        history = json.loads(requests[-1].data)['messages'][1:-1]
        self.assertEqual([entry['content'] for entry in history[1::2]], [replies[0]])
        self.assertEqual(sum('VOICE_PLAYBACK_INTERRUPTED' in line for line in logs.output), 1)
        self.assertFalse(any('TURN_ERROR' in line or 'AUDIO_ERROR' in line for line in logs.output))
        self.assertEqual([mask for mask, _ in self.requests], [7, 63])

    def test_prepare_only_one_segment_ahead_and_play_in_order(self):
        """用事件验证合成和播放确实重叠，提前合成时不能占用播放线程或提交第三段。"""
        from botbuddy.voice.audio_format import wav_16k
        parts = ['甲' * 64 + '。', '乙' * 64 + '。', '丙' * 52]
        clips = [wav_16k(bytes(3200 + i * 2)) for i in range(3)]
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': ''.join(parts)}}]}
        prepared, observations = [], []
        ready = [threading.Event() for _ in parts]
        owner = threading.get_ident()

        def synthesize(text, config):
            """按文字生成能区分先后顺序的音频，通知主线程已开始准备。"""
            index = parts.index(text)
            prepared.append((index, threading.get_ident() == owner))
            ready[index].set()
            return clips[index]

        def observe(index, checkpoint):
            """模拟当前段还在播放，记录下一段是否已进入合成。"""
            if index < len(parts):
                observations.append((ready[index].wait(1), len(prepared), threading.get_ident() == owner))

        with patch('botbuddy.voice.speech_cache.synthesize_wav', side_effect=synthesize):
            played, _ = self.dialogue(['wake', 1, 3], [answer], on_play=observe)
        self.assertEqual(observations, [(True, 2, True), (True, 3, True)])
        self.assertEqual(prepared, [(0, True), (1, False), (2, False)])
        self.assertEqual(played, clips)

    def test_last_three_replies_survive_rewake_and_silence_without_old_audio(self):
        """直接再唤醒、静默退订后再唤醒都能接话，只发送当前这段录音。"""
        from test_tts import tts_fixture
        wav, result = tts_fixture()
        replies = ['四乘六是二十四。', '再加五是二十九。', '三十。', '三十一。', '三十二。']
        responses = []
        for reply in replies:
            responses.extend([{'choices': [{'finish_reason': 'stop', 'message': {'content': reply}}]}, result, wav])
        inputs = ['kw1', 1, 3, 'kw2', 1, 3, 1, 3, 1, 3, 'timeout', 'kw3', 1, 3]
        played, requests = self.dialogue(inputs, responses)
        self.assertEqual(played, [wav] * len(replies))
        self.assertEqual(len(requests), 3 * len(replies))
        for i, request in enumerate(requests[::3]):
            messages = json.loads(request.data)['messages']
            expected = []
            for reply in replies[max(0, i - 3):i]:
                expected.extend([{'role': 'user', 'content': '（上一轮语音）'},
                                 {'role': 'assistant', 'content': reply}])
            self.assertEqual(messages[1:-1], expected)
            self.assertEqual(messages[-1]['content'][0]['type'], 'input_audio')
        self.assertEqual([mask for mask, _ in self.requests], [7, 63])

    def test_rewake_ends_unfinished_request_but_keeps_the_spoken_question(self):
        """同一句追问在原窗口可以补充，重新唤醒后只能作为问答背景。"""
        from test_tts import tts_fixture
        from test_voice import VoiceRegistry
        wav, result = tts_fixture()
        question = '您要关哪个房间的灯？'
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': question}}]}
        noise = {'type': 'function', 'id': 'ignore', 'function': {
            'name': 'voice_control', 'arguments': json.dumps({'words': '无有效语音'})}}
        silent = {'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [noise]}}]}
        played, requests = self.dialogue(['kw1', 1, 3, 1, 3, 'kw2', 1, 3],
                                         [answer, result, wav, silent, silent], VoiceRegistry())
        self.assertEqual(played, [wav])
        before, after = [json.loads(request.data)['messages'] for request in requests[-2:]]
        self.assertEqual(before[1:-1], after[1:-1])
        self.assertEqual(after[-2]['content'], question)
        self.assertNotIn('当前没有待补充的操作', before[0]['content'])
        self.assertIn('当前没有待补充的操作', after[0]['content'])

    def test_restarting_with_same_cache_forgets_the_conversation(self):
        """退出后复用同一目录和提示音缓存，首次模型请求仍然没有上次回答。"""
        from test_tts import tts_fixture
        wav, result = tts_fixture()
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': '二十四。'}}]}
        self.dialogue(['kw1', 1, 3], [answer, result, wav])
        played, requests = self.dialogue(['kw2', 1, 3], [answer])
        self.assertEqual(played, [wav])
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(json.loads(requests[0].data)['messages']), 2)

    def test_empty_catalog_recovers_unavailable_skill_on_same_audio_turn(self):
        """重放空目录误读技能，核对同一段 WAV 继续问答并且只播模型的回答。"""
        from test_tts import tts_fixture
        wav, result = tts_fixture()
        call = {'type': 'function', 'id': 'absent', 'function': {
            'name': 'read_skill_file', 'arguments': json.dumps({'skill': 'weather', 'path': 'SKILL.md'})}}
        text = '我现在查不到实时天气。'
        played, requests = self.dialogue(['wake', 1, 3], [
            {'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [call]}}]},
            {'choices': [{'finish_reason': 'stop', 'message': {'content': text}}]}, result, wav])
        first, second, tts, download = requests
        initial, fallback = json.loads(first.data), json.loads(second.data)
        self.assertEqual([t['function']['name'] for t in initial['tools']], ['voice_control'])
        self.assertNotIn('tools', fallback)
        self.assertNotIn('response_format', fallback)
        self.assertEqual(initial['messages'][1], fallback['messages'][1])
        self.assertEqual(fallback['messages'][1]['content'][0]['type'], 'input_audio')
        self.assertEqual(json.loads(tts.data)['input']['text'], text)
        self.assertEqual(played, [wav])
        self.assertEqual([mask for mask, _ in self.requests], [7, 63])

    def test_exclusive_release_invalidates_old_callbacks_and_expired_answers(self):
        """交还独占交互时废弃旧回调与过期回答。"""
        mic = self.microphone()
        self.open_window(mic)
        self.publish(1)
        self.publish(3)
        self.settle(mic)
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
        self.assertEqual(self.requests, [(7, []), (7, [])])

    def test_bad_or_incomplete_segments_do_not_extend_silence_deadline(self):
        """错误的分段或残句不能延长接话截止时间。"""
        mic = self.microphone()
        self.open_window(mic)
        self.publish(3)
        self.publish(1, pcm=b'')
        self.publish(3, pcm=b'xx')
        self.settle(mic)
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
        self.assertEqual(self.requests[-1], (7, []))

    def test_host_reasserts_vad_after_exclusive_child_without_accepting_its_audio(self):
        """交出独占权时退订。应用可能改写门控，交还后重申 7，再按窗口恢复。"""
        mic = self.microphone()
        self.open_window(mic)
        generation = mic.suspend_interaction(0)
        self.assertNotIn('/aima/agent/vad_result', self.subscriptions)
        self.publish()
        self.publish(1)
        self.publish(3)
        self.assertTrue(mic.events.empty())
        generation = mic.reset_interaction(generation)
        self.assertEqual(self.requests, [(7, []), (7, [])])
        mic.listen(generation)
        self.assertIn('/aima/agent/vad_result', self.subscriptions)
        self.assertTrue(mic.events.empty())
        mic.close()
        self.assertEqual(self.requests[-1], (63, []))

    def test_session_wake_wav_response_standby_and_cleanup(self):
        """验证从唤醒、WAV 请求、播报到待机和退出的完整顺序。"""
        from test_tts import tts_fixture
        wav, result = tts_fixture()
        answer = {'choices': [{'finish_reason': 'stop', 'message': {'content': '你好呀。'}}]}
        from botbuddy.config.storage import write_config
        write_config(self.runtime / 'cfg/config.yaml', {'voice': {
            'dialect': 'zh', 'tts_voices': {'zh': 'yuxiaoyun_v3.1', 'yue': 'xunanchuan_v3.1'}}})
        played, requests = self.dialogue([1, 3, None, 1, 3, 'timeout', 1, 3], [answer, result, wav], dialect='yue')
        self.assertEqual(played, [wav])
        self.assertEqual([mask for mask, _ in self.requests], [7, 63])
        first, second, download = requests
        self.assertEqual(json.loads(first.data)['messages'][-1]['content'][0]['type'], 'input_audio')
        self.assertEqual(json.loads(second.data)['input']['language_hints'], ['zh-yue'])
        self.assertEqual(json.loads(second.data)['input']['voice'], 'xunanchuan_v3.1')
        self.assertIsNone(download.get_header('Authorization'))

    def test_foreign_confirmation_is_translated_without_audio_tools_or_execution(self):
        """外语确认只翻译提示文本，不开放执行工具。"""
        from test_tts import tts_fixture
        from test_voice import VoiceRegistry
        registry = VoiceRegistry()
        light = registry.load('yeelight')
        light.confirmation.side_effect = lambda *args: '打开餐桌灯'
        def tool(identifier, name, args):
            """构造带调用编号的模拟工具请求。"""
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
        """超时后再唤醒，提案参数不能充当用户原话。"""
        self.check_new_wake_confirmation(['timeout'])

    def test_rewake_while_listening_expires_unconfirmed_plan(self):
        """收音时立即再唤醒也要清空待确认计划。"""
        self.check_new_wake_confirmation([])

    def test_rewake_in_confirmation_speech_cannot_authorize_an_old_task(self):
        """确认问题还没播完就被打断，之后不再接受对这次操作的确认。"""
        self.check_new_wake_confirmation([], during_playback=True)

    def check_new_wake_confirmation(self, pause, *, during_playback=False):
        """用模拟灯控验证唤醒之后不能确认上一轮的动作。"""
        from test_tts import tts_fixture
        from test_voice import VoiceRegistry
        registry = VoiceRegistry()
        light = registry.load('yeelight')
        light.confirmation.side_effect = lambda *args: '打开餐桌灯'
        def tool(identifier, name, args):
            """构造带调用编号的模拟工具请求。"""
            call = {'type': 'function', 'id': identifier, 'function': {'name': name, 'arguments': json.dumps(args)}}
            return {'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [call]}}]}
        task = dict(id='light', skill='yeelight', action='set_power', after=[],
                    args=dict(power=True, scope='device', room='', device='餐桌灯'))
        wav, result = tts_fixture()
        previous_reply = '四乘六等于二十四。'
        def interrupt(index, checkpoint):
            """只打断第二次播放，即等待用户确认的提示。"""
            if during_playback and index == 2:
                self.publish(event='kw2')
                self.reply('kw2')
                checkpoint()
        wake = 'tick' if during_playback else 'kw2'
        played, requests = self.dialogue(['kw1', 1, 3, 1, 3, *pause, wake, 1, 3], [
            {'choices': [{'finish_reason': 'stop', 'message': {'content': previous_reply}}]}, result, wav,
            tool('read', 'read_skill_file', dict(skill='yeelight', path='SKILL.md')),
            tool('run', 'execute_tasks', {'tasks': [task]}), result, wav,
            tool('noise', 'voice_control', dict(words='无有效语音')),
        ], registry, dialect='yue', on_play=interrupt)
        self.assertEqual(played, [wav, wav])
        self.assertEqual(light.confirmation.call_args.args[2], '')
        question = json.loads(requests[-3].data)['input']['text']
        self.assertIn('餐桌灯', question)
        self.assertIn('请讲', question)
        latest = json.loads(requests[-1].data)
        controls = next(t['function'] for t in latest['tools'] if t['function']['name'] == 'voice_control')
        self.assertNotIn('确认', controls['parameters']['properties']['words']['enum'])
        self.assertIn('当前没有待补充的操作', latest['messages'][0]['content'])
        self.assertEqual(latest['messages'][1:-1], [
            {'role': 'user', 'content': '（上一轮语音）'}, {'role': 'assistant', 'content': previous_reply}])
        light.run.assert_not_called()

    def test_new_request_with_no_speech_expires_pending_confirmation(self):
        """判定为新请求后，即使重听同一段录音没有有效语音，下一句也不能确认旧灯控。"""
        from test_agent_loop import tool
        from test_tts import tts_fixture
        from test_voice import VoiceRegistry
        registry = VoiceRegistry()
        light = registry.load('yeelight')
        light.confirmation.side_effect = lambda *args: '打开餐桌灯'
        task = dict(id='light', skill='yeelight', action='set_power', after=[],
                    args=dict(power=True, scope='device', room='', device='餐桌灯'))
        wav, result = tts_fixture()
        def response(name, args, identifier):
            """按百炼响应格式封装一次工具调用。"""
            return {'choices': [{'finish_reason': 'tool_calls', 'message': tool(name, args, identifier)}]}
        played, requests = self.dialogue(['kw1', 1, 3, 1, 3, 1, 3], [
            response('read_skill_file', dict(skill='yeelight', path='SKILL.md'), 'read'),
            response('execute_tasks', {'tasks': [task]}, 'run'), result, wav,
            response('voice_control', dict(words='新请求'), 'new'),
            response('voice_control', dict(words='无有效语音'), 'noise'),
            {'choices': [{'finish_reason': 'stop', 'message': {'content': '十七。'}}]}, result, wav,
        ], registry)
        bodies = [json.loads(r.data) for r in requests if r.data]
        controls = [t['function']['parameters']['properties']['words']['enum']
                    for body in bodies for t in body.get('tools', []) if t['function']['name'] == 'voice_control']
        self.assertIn('确认', controls[1])
        self.assertNotIn('确认', controls[2])
        self.assertNotIn('确认', controls[3])
        light.run.assert_not_called()
        self.assertEqual(played, [wav, wav])
        spoken = [body['input']['text'] for body in bodies if 'input' in body]
        self.assertIn('餐桌灯', spoken[0])
        self.assertEqual(spoken[1:], ['十七。'])
