"""T1 / Q1 固定原厂门控 7，通过订阅和退订 VAD 控制对话窗口。"""
import logging
import queue
import threading
import time
from collections import deque

from botbuddy.voice.audio_format import pcm_levels
from .robot_audio import AudioError, AudioRequestRejected, check_cancel

logger = logging.getLogger(__name__)
CUTOFF = '/aima/agent/speech/cutoff'
KWS = '/aima/agent/kws_result'
TTS = '/aima/agent/tts_result'
VAD = '/aima/agent/vad_result'
MERGE_SECONDS = .4
MIN_AUDIO_BYTES = 6400  # 16 kHz 单声道 PCM16 的 200 毫秒。
WAKE_REPLY_WAIT = 1.5
WINDOW_SECONDS = 30


def drop_reason(audio):
    """整句不足 200 毫秒或所有采样都为零时才丢弃，音量统计不参与判定。"""
    if len(audio) < MIN_AUDIO_BYTES:
        return 'too_short'
    if not any(audio):
        return 'silence'
    return None


def cutoff_types():
    """核对机载门控档位、分段常量和消息字段，类型不匹配时不写设备。"""
    try:
        from aimdk_msgs.msg import KwsResult, TtsResult, VadResult
        from aimdk_msgs.srv import SetVoiceCutoff
        request = SetVoiceCutoff.Request()
        header = SetVoiceCutoff.Response().header
        header.header.code, header.status.value
        if (request.MASK_VAD, request.MASK_ALL) != (7, 63):
            raise AttributeError()
        if (VadResult.BOS, VadResult.CONTINUE, VadResult.EOS) != (1, 2, 3):
            raise AttributeError()
        if (TtsResult.STATE_STARTED, TtsResult.STATE_FINISHED,
                TtsResult.STATE_INTERRUPTED, TtsResult.STATE_FAILED) != (1, 2, 3, 4):
            raise AttributeError()
        for message, fields in ((KwsResult(), ('event_id', 'keyword')),
                                (TtsResult(), ('event_id', 'state')),
                                (VadResult(), ('event_id', 'vad_state', 'pcm'))):
            stamp_ns(message)
            for field in fields:
                getattr(message, field)
        request.mask, request.rules = request.MASK_VAD, []
    except (ImportError, AttributeError, TypeError, AssertionError):
        raise AudioError('机载 SDK 缺少兼容的 SetVoiceCutoff、KwsResult、TtsResult 或 VadResult，未接管语音。') from None
    return SetVoiceCutoff, KwsResult, TtsResult, VadResult


def stamp_ns(msg):
    """把原厂事件时间戳换成纳秒，供收音窗口过滤延迟消息。"""
    stamp = msg.header.stamp
    return stamp.sec * 1_000_000_000 + stamp.nanosec


class CutoffVoiceInput:
    """管理唤醒、收音、暂停和独占交接，按会话编号隔离旧事件。"""
    def __init__(self, runtime, robot, *, directional=False):
        """先以静音状态创建有界事件队列，此时尚未接管原厂门控。"""
        from .voice_direction import WakeDirection
        self.runtime, self.robot = runtime, robot
        self.direction = WakeDirection() if directional else None
        self.events = queue.Queue(maxsize=16)
        self.closed = threading.Event()
        self.generation = 0
        self.playback_generation = None
        self.error = self.buffer = None
        self.subscriptions = []
        self.vad_subscription = None
        self.phase = 'muted'
        self.deadline = self.last_health_check = 0
        self.previous_deadline = 0
        self.client = self.mask = self.wake = None
        self.recent_wakes = deque(maxlen=16)
        self.merge_until = None
        self.owned = False
        self.spoken_at = None

    def current(self, generation):
        """判断事件或播放回调是否仍属于当前会话。"""
        return not self.closed.is_set() and generation == self.generation

    def emit(self, kind, value=None):
        """把事件交给主线程，队列满时报告错误，避免阻塞 ROS 回调。"""
        try:
            self.events.put_nowait((self.generation, kind, value))
        except queue.Full:
            self.error = AudioError('原厂语音事件积压，停止本次会话。')

    def reset_interaction(self, generation):
        """使旧事件失效，独占应用交还资源时重新确认门控 7。"""
        if not self.current(generation):
            return self.generation
        # 独占技能可能改变全局门控，交还时重新写入，不能沿用宿主缓存。
        returning = self.phase == 'exclusive'
        self.phase, self.wake, self.buffer = 'muted', None, None
        self.generation += 1
        while True:
            try:
                self.events.get_nowait()
            except queue.Empty:
                break
        if returning:
            self.set_mask(self.request.MASK_VAD)
            if self.direction:
                self.direction.start()
        return self.generation

    def suspend_interaction(self, generation):
        """移交独占交互前清空本轮残留，暂停宿主对语音事件的处理。"""
        if self.current(generation):
            self.reset_interaction(generation)
            self.phase = 'exclusive'
            self.set_vad(False)
            if self.direction:
                self.direction.close()
        return self.generation

    def prepare(self):
        """提前建立门控客户端与唤醒、应答订阅，和播放节点同时发现服务。"""
        for name in ('agent_mode.json', 'agent_one_turn.json', 'agent_voice_probe.json',
                     'agent_sdk_dependency_probe.json'):
            if (self.runtime / name).exists():
                raise AudioError(f'存在未完成的原厂模式恢复记录 {name}，请先用原工具恢复。')
        from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
        service, kws, tts, self.vad_type = cutoff_types()
        self.request = service.Request
        self.client = self.robot.node.create_client(service, CUTOFF)
        self.qos = QoSProfile(depth=10, reliability=ReliabilityPolicy.BEST_EFFORT,
                              durability=DurabilityPolicy.VOLATILE)
        for kind, topic, callback in ((kws, KWS, self.on_wake), (tts, TTS, self.on_reply)):
            self.subscriptions.append(self.robot.node.create_subscription(kind, topic, callback, self.qos))

    def start(self):
        """播放预检通过后确认门控和输入端可用，再接管原厂语音。"""
        deadline = time.monotonic() + 15
        while not self.client.service_is_ready() or any(
                self.robot.node.count_publishers(topic) == 0 for topic in (KWS, VAD)):
            if time.monotonic() >= deadline:
                raise AudioError('语音门控服务或唤醒、VAD 话题未就绪，未接管语音。')
            self.robot.spin()
        check_cancel()
        self.set_mask(self.request.MASK_VAD)
        self.wait_for_listening(self.generation)

    def set_vad(self, enabled):
        """只在窗口开关时改变 VAD 订阅，重复唤醒复用已有订阅。"""
        if enabled == (self.vad_subscription is not None):
            return
        try:
            if enabled:
                def receive(msg):
                    """只处理当前订阅的帧，隔离上个窗口迟到的无时间戳消息。"""
                    if self.vad_subscription is subscription:
                        self.on_audio(msg)
                subscription = self.robot.node.create_subscription(self.vad_type, VAD, receive, self.qos)
                self.vad_subscription = subscription
            else:
                if self.robot.node.destroy_subscription(self.vad_subscription) is False:
                    raise AudioError('节点未能释放订阅。')
                self.vad_subscription = None
        except Exception as error:
            self.phase, self.buffer = 'muted', None
            self.error = AudioError(f'原厂 VAD {"订阅" if enabled else "退订"}失败：{error}')
            raise self.error from error
        logger.info('VOICE_VAD %s', 'subscribed' if enabled else 'unsubscribed')

    def set_mask(self, mask):
        """用空规则写全局档位，区分明确拒绝与结果未知，保留退出时的恢复责任。"""
        request = self.request()
        request.mask, request.rules = mask, []
        self.owned = True
        try:
            self.robot.call(self.client, request, cancellable=False)
        except Exception as error:
            self.phase, self.buffer = 'muted', None
            if isinstance(error, AudioRequestRejected):
                self.owned = self.mask is not None
                self.error = AudioError(f'原厂服务拒绝语音门控 mask={mask}。')
            else:
                self.error = AudioError(f'语音门控 mask={mask} 结果未知，请核对原厂状态。')
            raise self.error from error
        self.mask = mask
        logger.info('VOICE_CUTOFF mask=%d', mask)

    def wait_for_listening(self, generation):
        """退订分段并清空接话窗口，门控和唤醒词订阅保持不变。"""
        if self.current(generation) and self.phase not in ('waiting', 'exclusive'):
            self.phase = 'muted'
            self.wake = self.buffer = self.merge_until = None
            self.deadline, self.spoken_at = 0, None
            self.set_vad(False)
            if self.direction:
                # 唤醒词可能跨过超时点。只解除旧方向，新唤醒仍仅取自身前 0.95 秒的时差。
                self.direction.target = None
                self.direction.start()
            self.opened_at_ns = self.robot.node.get_clock().now().nanoseconds
            self.phase = 'waiting'

    def idle(self, generation):
        """处理和播音期间仅在本地丢弃分段，避免重新开门时漏掉句首。"""
        if self.current(generation) and self.phase != 'exclusive':
            self.phase, self.buffer, self.merge_until = 'muted', None, None

    def window_expired(self):
        """长任务结束时，以上次用户说完或机器人播完的时间判断是否还需要提问。"""
        deadline = self.spoken_at + WINDOW_SECONDS if self.spoken_at is not None else self.deadline
        return time.monotonic() >= deadline

    def playback_finished(self, generation):
        """重置接话期限，不改变当前的本地收音状态。"""
        if self.current(generation) and self.phase == 'muted':
            self.spoken_at = None
            self.deadline = time.monotonic() + WINDOW_SECONDS

    def ignore_utterance(self, generation):
        """撤销无效输入在尾帧的临时续时。判断期间若已到期，立即退订。"""
        if self.current(generation) and self.phase == 'muted' and self.spoken_at is not None:
            self.deadline = self.previous_deadline
            self.listen(generation, reset_deadline=False)

    def listen(self, generation, *, reset_deadline=True, opened_at_ns=0):
        """播报完成后重新计时，未播报时沿用最近一次有效分段的截止时间。"""
        if self.error:
            raise self.error
        if not self.current(generation) or self.phase in ('waiting', 'waking', 'exclusive'):
            return
        if reset_deadline:
            self.playback_finished(generation)
        self.spoken_at = None
        if time.monotonic() >= self.deadline:
            self.wait_for_listening(generation)
            self.emit('timeout')
            return
        # 独占技能归还后若还有接话时间，在提问播完时恢复分段订阅。
        self.set_vad(True)
        self.opened_at_ns = opened_at_ns or self.robot.node.get_clock().now().nanoseconds
        self.phase = 'listening'

    def on_wake(self, msg):
        """新唤醒撤销半句和待合并音频，防止把唤醒词本身作为用户指令。"""
        if self.closed.is_set() or self.error or self.phase == 'exclusive':
            return
        # 待机时 SDK 也能发起宿主播报。此时还没有 VAD 订阅，仍允许新唤醒接管。
        if self.phase == 'muted' and self.playback_generation is None and (
                not self.deadline or self.vad_subscription is None):
            return
        stamp = stamp_ns(msg)
        if (not msg.keyword.strip() or not msg.event_id or msg.event_id in self.recent_wakes
                or (stamp and stamp < self.opened_at_ns)):
            return
        if self.phase != 'waiting':
            # 同一窗口内换人唤醒。撤销旧事件，旧播报完成回调也不能再开放收音。
            self.reset_interaction(self.generation)
        self.phase, self.wake = 'waking', msg.event_id
        self.recent_wakes.append(self.wake)
        self.buffer = self.merge_until = self.spoken_at = None
        self.opened_at_ns = stamp or self.robot.node.get_clock().now().nanoseconds
        if self.direction:
            self.direction.follow(self.opened_at_ns / 1e9, getattr(msg, 'doa', 0), getattr(msg, 'doa_mode', 0))
        self.woke_at, self.reply_state, self.reply_end_ns = time.monotonic(), 0, 0
        self.deadline = self.woke_at + WINDOW_SECONDS
        self.set_vad(True)

    def on_reply(self, msg):
        """只跟踪本次唤醒的原厂应答，迟到的开始消息不能推翻终态。"""
        if self.closed.is_set() or self.phase != 'waking' or msg.event_id != self.wake:
            return
        stamp = stamp_ns(msg)
        if (not stamp or stamp >= self.opened_at_ns) and self.reply_state < 2 and msg.state in (1, 2, 3, 4):
            self.reply_state = msg.state
            if msg.state >= 2:
                now_ns = self.robot.node.get_clock().now().nanoseconds
                self.reply_end_ns = min(stamp or now_ns, now_ns)
                # 只在收到终态时换算一次，后续用单调时钟，不让消息排队时间延长接话期。
                finished = time.monotonic() - (now_ns - self.reply_end_ns) / 1e9
                self.deadline = max(self.woke_at, finished) + WINDOW_SECONDS

    def check_wake_reply(self):
        """匹配应答结束后接收新语句。已开播却丢失结束事件时退订并休眠。"""
        elapsed = time.monotonic() - self.woke_at
        if self.reply_state < 2:
            if elapsed < (WINDOW_SECONDS if self.reply_state else WAKE_REPLY_WAIT):
                return
            logger.warning('VOICE_WAKE_REPLY_TIMEOUT state=%d wait=%.3fs', self.reply_state, elapsed)
            if self.reply_state:
                self.wait_for_listening(self.generation)
                self.emit('timeout')
                return
        else:
            logger.info('VOICE_WAKE_REPLY state=%d wait=%.3fs', self.reply_state, elapsed)
        self.phase, self.wake = 'muted', None
        self.emit('native_listening')
        self.listen(self.generation, reset_deadline=False, opened_at_ns=self.reply_end_ns)

    def finish_utterance(self):
        """合并后再判整句，只有通过的录音才从原尾帧开始续时。"""
        audio, self.buffer, self.merge_until = self.buffer, None, None
        reason = drop_reason(audio)
        if reason:
            logger.info('VOICE_VAD_DROP reason=%s audio_ms=%d', reason, len(audio) // 32)
            return
        self.spoken_at = self.last_packet_at
        self.previous_deadline = self.deadline
        self.deadline = self.last_packet_at + WINDOW_SECONDS
        self.phase = 'muted'
        logger.info('VOICE_UTTERANCE segments=%d audio_ms=%d rms_mode=observe rms=%.1f '
                    'max_frame_rms=%.1f frames_ge_200=%d/%d',
                    self.segments, len(audio) // 32, *pcm_levels(audio))
        self.emit('utterance', bytes(audio))

    def on_audio(self, msg):
        """逐段校验事件编号，短暂停顿后的新首帧接在上一段末尾，整句共用长度限制。"""
        if self.closed.is_set() or self.phase != 'listening':
            return
        now, stamp = time.monotonic(), stamp_ns(msg)
        if stamp and stamp < self.opened_at_ns:
            return
        state, pcm = msg.vad_state, bytes(msg.pcm)
        if self.buffer is not None and self.merge_until is not None:
            if now >= self.merge_until:
                self.finish_utterance()
                if self.phase != 'listening':
                    return
            elif state != 1:
                return
        if not msg.event_id or state not in (1, 2, 3) or len(pcm) % 2:
            self.buffer = None
            return
        if state == 1:
            if now >= self.deadline:
                # 合并等待可能跨过截止点，只有窗口内已收齐的有效语音能带上后半句。
                if self.buffer is None or self.merge_until is None or drop_reason(self.buffer):
                    self.buffer = None
                    return
            if self.buffer is None or self.merge_until is None:
                self.buffer, self.started_at, self.segments = bytearray(), now, 0
            if self.direction:
                # 复用原厂首帧携带的预录时长，不跨过本轮播报结束，也不另存音频。
                start = stamp or self.robot.node.get_clock().now().nanoseconds
                self.segment_start = max(self.opened_at_ns / 1e9, start / 1e9 - len(pcm) / 32000)
                self.segment_offset = len(self.buffer)
                self.previous_end = self.last_packet_at if self.segments else None
            self.event_id, self.last_packet_at = msg.event_id, now
            self.merge_until = None
            self.segments += 1
        if self.buffer is None:
            return
        if (msg.event_id != self.event_id or now - self.last_packet_at > 3
                or now - self.started_at > 18 or len(self.buffer) + len(pcm) > 32000 * 15):
            self.buffer = None
            return
        self.buffer.extend(pcm)
        self.last_packet_at = now
        if state == 3:
            if self.direction:
                end = stamp or self.robot.node.get_clock().now().nanoseconds
                if not self.direction.accept(self.segment_start, end / 1e9):
                    # 只丢掉偏离方向的这一段，前一段仍按原先的合并期限提交。
                    if self.previous_end is None:
                        self.buffer = None
                        return
                    del self.buffer[self.segment_offset:]
                    self.segments -= 1
                    self.last_packet_at = self.previous_end
            self.merge_until = self.last_packet_at + MERGE_SECONDS

    def check_health(self):
        """由主线程处理唤醒、断帧和静默超时，并定期确认原厂接口仍在线。"""
        if self.closed.is_set() or self.phase == 'exclusive':
            return
        if self.error:
            raise self.error
        if self.phase == 'waking':
            self.check_wake_reply()
        now = time.monotonic()
        if self.buffer is not None:
            if self.merge_until is not None:
                if now >= self.merge_until:
                    self.finish_utterance()
            elif now - self.last_packet_at > 3 or now - self.started_at > 18:
                self.buffer = None
        if self.phase == 'listening' and self.buffer is None and now >= self.deadline:
            self.wait_for_listening(self.generation)
            self.emit('timeout')
        if now - self.last_health_check >= 5:
            self.last_health_check = now
            if not self.client.service_is_ready() or any(
                    self.robot.node.count_publishers(topic) == 0 for topic in (KWS, VAD)):
                self.phase, self.buffer = 'muted', None
                self.error = AudioError('原厂门控、唤醒或语音分段接口已离线。')
                raise self.error

    def close(self):
        """停止订阅，已接管或结果未知时请求恢复全开，最终销毁客户端。"""
        if self.closed.is_set():
            return
        try:
            self.closed.set()
            self.buffer = None
            try:
                self.set_vad(False)
            finally:
                for subscription in self.subscriptions:
                    self.robot.node.destroy_subscription(subscription)
                self.subscriptions.clear()
                if self.direction:
                    self.direction.close()
        finally:
            if self.client is not None:
                try:
                    if self.owned:
                        self.set_mask(self.request.MASK_ALL)
                finally:
                    self.robot.node.destroy_client(self.client)
