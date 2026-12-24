"""T1 / Q1 原厂门控。ROS 回调只记事件，切换档位由主循环执行。"""
import logging
import queue
import threading
import time

from .robot_audio import AudioError, AudioRequestRejected, check_cancel

logger = logging.getLogger(__name__)
CUTOFF = '/aima/agent/speech/cutoff'
KWS = '/aima/agent/kws_result'
VAD = '/aima/agent/vad_result'


def cutoff_types():
    """核对机载门控档位、分段常量和消息字段，类型不匹配时不写设备。"""
    try:
        from aimdk_msgs.msg import KwsResult, VadResult
        from aimdk_msgs.srv import SetVoiceCutoff
        request = SetVoiceCutoff.Request()
        header = SetVoiceCutoff.Response().header
        header.header.code, header.status.value
        if (request.MASK_KWS, request.MASK_VAD, request.MASK_ALL) != (3, 7, 63):
            raise AttributeError()
        if (VadResult.BOS, VadResult.CONTINUE, VadResult.EOS) != (1, 2, 3):
            raise AttributeError()
        for message, fields in ((KwsResult(), ('event_id', 'keyword')),
                                (VadResult(), ('event_id', 'vad_state', 'pcm'))):
            stamp_ns(message)
            for field in fields:
                getattr(message, field)
        request.mask, request.rules = request.MASK_KWS, []
    except (ImportError, AttributeError, TypeError, AssertionError):
        raise AudioError('机载 SDK 缺少兼容的 SetVoiceCutoff、KwsResult 或 VadResult，未接管语音。') from None
    return SetVoiceCutoff, KwsResult, VadResult


def stamp_ns(msg):
    """把原厂事件时间戳换成纳秒，供收音窗口过滤延迟消息。"""
    stamp = msg.header.stamp
    return stamp.sec * 1_000_000_000 + stamp.nanosec


class CutoffVoiceInput:
    """管理唤醒、收音、暂停和独占交接，按会话编号隔离旧事件。"""
    def __init__(self, runtime, robot):
        """先以静音状态创建有界事件队列，此时尚未接管原厂门控。"""
        self.runtime, self.robot = runtime, robot
        self.events = queue.Queue(maxsize=16)
        self.closed = threading.Event()
        self.generation = 0
        self.error = self.buffer = None
        self.subscriptions = []
        self.phase = 'muted'
        self.deadline = self.last_health_check = 0
        self.client = self.mask = self.wake = self.last_wake = None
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
        """使旧事件失效，独占应用交还资源时强制重写唤醒档位。"""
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
            self.set_mask(self.request.MASK_KWS, force=True)
        return self.generation

    def suspend_interaction(self, generation):
        """移交独占交互前清空本轮残留，暂停宿主对语音事件的处理。"""
        if self.current(generation):
            self.reset_interaction(generation)
            self.phase = 'exclusive'
        return self.generation

    def start(self):
        """检查遗留恢复记录和服务可用性，订阅唤醒与分段后进入等待状态。"""
        for name in ('agent_mode.json', 'agent_one_turn.json', 'agent_voice_probe.json',
                     'agent_sdk_dependency_probe.json'):
            if (self.runtime / name).exists():
                raise AudioError(f'存在未完成的原厂模式恢复记录 {name}，请先用原工具恢复。')
        from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
        service, kws, vad = cutoff_types()
        self.request = service.Request
        self.client = self.robot.node.create_client(service, CUTOFF)
        qos = QoSProfile(depth=10, reliability=ReliabilityPolicy.BEST_EFFORT, durability=DurabilityPolicy.VOLATILE)
        for kind, topic, callback in ((kws, KWS, self.on_wake), (vad, VAD, self.on_audio)):
            self.subscriptions.append(self.robot.node.create_subscription(kind, topic, callback, qos))
        deadline = time.monotonic() + 15
        while not self.client.service_is_ready() or any(
                self.robot.node.count_publishers(topic) == 0 for topic in (KWS, VAD)):
            if time.monotonic() >= deadline:
                raise AudioError('语音门控服务或唤醒、VAD 话题未就绪，未接管语音。')
            self.robot.spin()
        check_cancel()
        self.wait_for_listening(self.generation)

    def set_mask(self, mask, *, force=False):
        """用空规则写全局档位，区分明确拒绝与结果未知，保留退出时的恢复责任。"""
        if self.mask == mask and not force:
            return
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
        """关闭分句，清除计时和半句音频，等待新的原厂唤醒事件。"""
        if self.current(generation) and self.phase not in ('waiting', 'exclusive'):
            self.phase = 'muted'
            self.wake = self.buffer = None
            self.deadline, self.spoken_at = 0, None
            self.set_mask(self.request.MASK_KWS)
            self.opened_at_ns = self.robot.node.get_clock().now().nanoseconds
            self.phase = 'waiting'

    def idle(self, generation):
        """处理或播音前暂停 VAD，保留原会话的接话期限。"""
        if self.current(generation) and self.phase != 'exclusive':
            self.phase, self.buffer = 'muted', None
            self.set_mask(self.request.MASK_KWS)

    def window_expired(self):
        """以最近一句的结束时间或本次唤醒时间判断是否仍可接话。"""
        deadline = self.spoken_at + 30 if self.spoken_at is not None else self.deadline
        return time.monotonic() >= deadline

    def listen(self, generation, *, reset_deadline=True):
        """仅在有效窗口内开启分句，噪声不延长原期限。"""
        if self.error:
            raise self.error
        if not self.current(generation) or self.phase in ('waiting', 'exclusive'):
            return
        if reset_deadline and self.spoken_at is not None:
            self.deadline = self.spoken_at + 30
        self.spoken_at = None
        if time.monotonic() >= self.deadline:
            self.wait_for_listening(generation)
            self.emit('timeout')
            return
        self.opened_at_ns = self.robot.node.get_clock().now().nanoseconds
        self.phase = 'listening'
        self.set_mask(self.request.MASK_VAD)

    def on_wake(self, msg):
        """缓存等待期间收到的新唤醒事件，忽略重复和过期消息。"""
        if self.phase == 'waiting' and not self.closed.is_set() and self.wake is None:
            stamp = stamp_ns(msg)
            if (msg.keyword.strip() and msg.event_id and msg.event_id != self.last_wake
                    and (not stamp or stamp >= self.opened_at_ns)):
                self.wake = msg.event_id

    def on_audio(self, msg):
        """按事件编号拼接首帧到尾帧的 PCM，丢弃断流、过长和过短的语句。"""
        if self.closed.is_set() or self.phase != 'listening':
            return
        now, stamp = time.monotonic(), stamp_ns(msg)
        if stamp and stamp < self.opened_at_ns:
            return
        state, pcm = msg.vad_state, bytes(msg.pcm)
        if not msg.event_id or state not in (1, 2, 3) or len(pcm) % 2:
            self.buffer = None
            return
        if state == 1:
            self.buffer = None
            if now >= self.deadline:
                return
            self.event_id, self.started_at, self.last_packet_at = msg.event_id, now, now
            self.buffer = bytearray()
        if self.buffer is None:
            return
        if (msg.event_id != self.event_id or now - self.last_packet_at > 3
                or now - self.started_at > 18 or len(self.buffer) + len(pcm) > 32000 * 15):
            self.buffer = None
            return
        self.buffer.extend(pcm)
        self.last_packet_at = now
        if state == 3:
            audio, self.buffer = self.buffer, None
            if len(audio) >= 6400:
                self.spoken_at = now
                self.phase = 'muted'
                self.emit('utterance', bytes(audio))

    def check_health(self):
        """由主线程处理唤醒、断帧和静默超时，并定期确认原厂接口仍在线。"""
        if self.closed.is_set() or self.phase == 'exclusive':
            return
        if self.error:
            raise self.error
        if self.wake is not None:
            self.last_wake, self.wake = self.wake, None
            self.phase = 'muted'
            self.deadline = time.monotonic() + 30
            self.emit('native_listening')
            self.listen(self.generation)
        now = time.monotonic()
        if self.buffer is not None and (now - self.last_packet_at > 3 or now - self.started_at > 18):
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
            for subscription in self.subscriptions:
                self.robot.node.destroy_subscription(subscription)
            self.subscriptions.clear()
        finally:
            if self.client is not None:
                try:
                    if self.owned:
                        self.set_mask(self.request.MASK_ALL)
                finally:
                    self.robot.node.destroy_client(self.client)
