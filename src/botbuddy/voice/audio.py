"""串行播放宿主的本地 WAV，独立处理原厂播放反馈和会话清理。"""
import threading

from botbuddy.integrations.primebot.native_media import NativeMedia
from botbuddy.integrations.primebot.robot_audio import AudioError, RobotAudio, check_cancel


class AudioOutput:
    """同一会话复用播放节点，避免短提示开始时订阅仍未就绪。"""

    def __init__(self, checkpoint):
        """保存会话检查函数，等启动预检时创建播放节点。"""
        self.checkpoint = checkpoint
        self.lock = threading.Lock()
        self.owner = None
        self.robot = self.media = None
        self.closed = False

    def prepare(self, host):
        """在开放收音和 SDK 服务前建立播放通道，预检过程不发声。"""
        with self.lock:
            check_cancel()
            if self.closed:
                raise AudioError('音频会话已经关闭。')
            if self.robot is None:
                self.robot = RobotAudio(self.checkpoint, context=host.context)
                self.media = NativeMedia(self.robot)
            self.media.wait_ready()

    def play(self, path, *, on_started=None, on_finished=None):
        """串行播放提示音，直到反馈确认且本轮清理结束才释放锁。"""
        if self.owner == threading.get_ident():
            raise AudioError('音频回调不能重复进入播放接口。')
        while not self.lock.acquire(timeout=.05):
            check_cancel()
            self.checkpoint()
        self.owner = threading.get_ident()
        try:
            check_cancel()
            self.checkpoint()
            if self.closed:
                raise AudioError('音频会话已经关闭。')
            if self.media is None:
                raise AudioError('播放通道尚未初始化。')
            self.media.play(path, on_started=on_started, on_finished=on_finished)
        finally:
            self.owner = None
            self.lock.release()

    def ensure_idle(self):
        """恢复监听前只读核验，未确认结束的自有播放不能被忽略。"""
        from botbuddy.core.engine import CleanupUnconfirmed
        if not self.lock.acquire(blocking=False):
            raise CleanupUnconfirmed('宿主播报仍在运行，未恢复监听。')
        try:
            if self.closed or self.media is not None and self.media.submitted:
                raise CleanupUnconfirmed('宿主音频释放未确认，未恢复监听。')
        finally:
            self.lock.release()

    def close(self):
        """等待任务线程退出后关闭播放节点，清理不能被取消信号跳过。"""
        with self.lock:
            self.closed = True
            try:
                if self.media is not None:
                    self.media.close()
            finally:
                self.media = None
                if self.robot is not None:
                    self.robot.close()
                    self.robot = None
