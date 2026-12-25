"""在运控板播放本地提示音，按本次 trace 确认播放和停止。"""
import logging
import time
import uuid
from pathlib import Path

from botbuddy.integrations.primebot.robot_audio import AudioError
from botbuddy.providers.errors import TtsError
from botbuddy.voice.audio_format import MAX_BYTES, validate_wav

logger = logging.getLogger(__name__)


class PlaybackFailure(AudioError):
    """原厂返回异常终态，已确认的提前结束还需核对是否有新唤醒。"""


def matched_publishers(subscription):
    """检查订阅匹配，防止短提示开始时错过第一条状态。"""
    method = getattr(subscription, 'get_publisher_count', None)
    if callable(method):
        return method()
    # Humble handle.pointer 指向 rcl_subscription_t，须在句柄保护期间查询。
    import ctypes
    try:
        library = ctypes.CDLL('librcl.so')
        count_publishers = library.rcl_subscription_get_publisher_count
        count_publishers.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
        count_publishers.restype = ctypes.c_int32
        count = ctypes.c_size_t()
        with subscription.handle:
            code = count_publishers(subscription.handle.pointer, ctypes.byref(count))
        if code != 0:
            raise AudioError('无法确认原厂媒体状态订阅匹配。')
        return count.value
    except (AttributeError, OSError):
        raise AudioError('当前 ROS 环境不能确认媒体状态订阅匹配，未提交播放。') from None


def status_value(enum, names, default=None):
    """兼容不同固件对同一播放状态的命名。"""
    return next((value for name in names if type(value := getattr(enum, name, None)) is int), default)


class NativeMedia:
    """复用本机媒体客户端和反馈订阅，串行管理当前播报。"""
    def __init__(self, robot):
        """建立播放、停止客户端并读取本机的状态枚举。"""
        from aimdk_msgs.msg import TtsStatus
        from aimdk_msgs.srv import PlayMediaFile, StopTtsTraceId
        self.robot = robot
        self.play_type, self.stop_type = PlayMediaFile, StopTtsTraceId
        self.play_client = robot.node.create_client(PlayMediaFile, '/aimdk_5Fmsgs/srv/PlayMediaFile')
        self.stop_client = robot.node.create_client(StopTtsTraceId, '/aimdk_5Fmsgs/srv/StopTtsTraceId')
        self.subscription = robot.node.create_subscription(TtsStatus, '/interaction/tts_status', self.on_status, robot.qos)
        self.trace_id = ''
        self.events = []
        self.submitted = False
        self.stop_failed = False
        enum = type(TtsStatus().tts_status)
        self.playing_status = status_value(enum, ('TTS_STATUS_TYPE_PLAYING', 'PLAYING'), 2)
        self.end_status = status_value(enum, ('TTS_STATUE_TYPE_END', 'TTS_STATUS_TYPE_END', 'END'), 3)
        self.confirmed_terminal = {self.end_status}
        stop = status_value(enum, ('TTS_STATUS_TYPE_STOP', 'STOP', 'STOPPED'))
        if stop is not None:
            self.confirmed_terminal.add(stop)
        self.failure_statuses = {status_value(enum, ('TTS_STATUS_TYPE_ERROR', 'ERROR'), 5),
                                 status_value(enum, ('TTS_STATUS_TYPE_NOT_INQUE', 'NOT_INQUE'), 7)}

    def wait_ready(self):
        """启动时共用一个发现期限，确认实际要用的两个客户端和状态订阅同时可用。"""
        deadline = time.monotonic() + 15
        while True:
            missing = []
            if not self.play_client.service_is_ready():
                missing.append('播放服务')
            if not self.stop_client.service_is_ready():
                missing.append('停止播放服务')
            if matched_publishers(self.subscription) < 1:
                missing.append('媒体状态订阅')
            if not missing:
                return
            if time.monotonic() >= deadline:
                raise AudioError('机器人音频接口未就绪：' + '、'.join(missing) + '。未设置语音门控。')
            self.robot.spin()

    def wait_feedback(self, cancellable=True):
        """等待原厂发布端匹配，超时不发播放请求。"""
        deadline = time.monotonic() + 6
        while matched_publishers(self.subscription) < 1:
            self.robot.spin(cancellable=cancellable)
            if time.monotonic() >= deadline:
                raise AudioError('原厂媒体状态订阅尚未匹配，未提交请求。')

    def on_status(self, message):
        """只接收本次播报的状态及到达时间。"""
        if message.trace_id == self.trace_id:
            self.events.append((time.monotonic(), int(message.tts_status.value)))
            self.events = self.events[-32:]

    def call(self, client, request, cancellable=True):
        """限时等待媒体服务，结果未知时不重复请求。"""
        deadline = time.monotonic() + 12
        while not client.service_is_ready():
            self.robot.spin(cancellable=cancellable)
            if time.monotonic() >= deadline:
                raise AudioError('原厂媒体服务未就绪。')
        request.header.header.stamp = self.robot.node.get_clock().now().to_msg()
        future = client.call_async(request)
        while not future.done():
            self.robot.spin(cancellable=cancellable)
            if time.monotonic() >= deadline:
                raise AudioError('原厂媒体请求超时，未重复提交。')
        result = future.result()
        if result is None or result.header.header.code != 0:
            raise AudioError('原厂媒体请求失败。')
        return result

    def start(self, path, duration):
        """提交已校验的本机 WAV，保留 trace 供异常退出时清理。"""
        if self.submitted:
            raise AudioError('本任务仍有未结束的音频。')
        if not 0 < duration <= 60 or not Path(path).is_absolute() or Path(path).suffix != '.wav':
            raise AudioError('原厂媒体路径或时长无效。')
        self.wait_feedback()
        self.trace_id = 'botbuddy_' + uuid.uuid4().hex
        self.stop_failed = False
        self.events.clear()
        self.duration, self.requested_at = duration, time.monotonic()
        request = self.play_type.Request()
        media = request.media_file_req
        media.file_name, media.sample_rate = str(path), 16000
        media.priority_level.value = 1
        media.domain, media.trace_id = 'botbuddy', self.trace_id
        media.is_interrupted = False
        self.submitted = True  # 即使 RPC 超时，也只能按本 trace 清理。
        result = self.call(self.play_client, request)
        if not result.tts_resp.is_success:
            self.submitted = False
            raise AudioError('原厂播放器未接受本次音频。')
        logger.info('MEDIA_ACCEPTED trace_id=%s', self.trace_id)

    @property
    def started(self):
        """取得本次播报的第一条播放中反馈。"""
        return next((at for at, state in self.events if state == self.playing_status), None)

    def poll(self, now=None):
        """结合开始、结束和实播时长确认自然结束。"""
        now = time.monotonic() if now is None else now
        terminal = next(((at, state) for at, state in self.events
                         if state in self.confirmed_terminal | self.failure_statuses), None)
        if terminal:
            at, state = terminal
            if state in self.confirmed_terminal:
                self.submitted = False
            if state != self.end_status or self.started is None or at - self.started < self.duration - max(1, self.duration * .03):
                raise PlaybackFailure('原厂音频提前停止或播放失败。')
            logger.info('MEDIA_FINISHED trace_id=%s start_wait=%.3fs played=%.3fs',
                        self.trace_id, self.started - self.requested_at, at - self.started)
            return True
        if self.started is None and now - self.requested_at > 12:
            raise AudioError('原厂音频开始未确认。')
        if now - self.requested_at > self.duration + 20:
            raise AudioError('原厂音频结束未确认。')
        return None

    def stop(self):
        """只停止本次播报，等待原厂确认后再交还扬声器。"""
        if not self.submitted:
            return
        if any(state in self.confirmed_terminal for _, state in self.events):
            self.submitted = False
            return
        if self.stop_failed:
            raise AudioError('本次原厂音频停止未确认，未重复提交。')
        request = self.stop_type.Request()
        request.trace_id = self.trace_id
        try:
            self.wait_feedback(cancellable=False)
            if any(state in self.confirmed_terminal for _, state in self.events):
                self.submitted = False
                return
            self.call(self.stop_client, request, cancellable=False)
            deadline = time.monotonic() + 5
            while not any(state in self.confirmed_terminal for _, state in self.events):
                self.robot.spin(cancellable=False)
                if time.monotonic() >= deadline:
                    raise AudioError('本次原厂音频停止未确认。')
        except BaseException:
            self.stop_failed = True
            raise
        self.submitted = False

    def play(self, path, on_finished=None, *, on_started=None):
        """首次收到播放中反馈才准备下一段，只有自然结束才通知会话接话。"""
        try:
            if not isinstance(path, Path) or path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
                raise AudioError('提示音路径无效或文件过大。')
            duration = validate_wav(path.read_bytes())
        except (OSError, TtsError) as error:
            raise AudioError('无法读取本地提示音：' + str(error)) from None
        try:
            self.start(path.absolute(), duration)
            while True:
                self.robot.spin()
                if self.poll():
                    if on_finished is not None:
                        on_finished()
                    return
                if on_started is not None and self.started is not None:
                    on_started()
                    on_started = None
        except AudioError as error:
            if isinstance(error, PlaybackFailure):
                # 两个执行器的通知可能乱序。仅在已确认停止时补查唤醒，错误和超时仍直接上报。
                if not self.submitted:
                    for _ in range(3):
                        self.robot.spin()
                logger.error('MEDIA_FAILURE trace_id=%s states=%s expected=%.3f elapsed=%s',
                             self.trace_id, [s for _, s in self.events], self.duration,
                             None if self.started is None else round(self.events[-1][0] - self.started, 3))
            # 停止确认也可能超时，先留下本次播放的原始错误，供对照原厂日志。
            if self.submitted:
                logger.error('MEDIA_PLAYBACK_ERROR trace_id=%s %s', self.trace_id, error)
            raise
        finally:
            self.stop()

    def close(self):
        """先停止当前播报，再释放客户端和状态订阅。"""
        try:
            self.stop()
        finally:
            self.robot.node.destroy_subscription(self.subscription)
            self.robot.node.destroy_client(self.play_client)
            self.robot.node.destroy_client(self.stop_client)
