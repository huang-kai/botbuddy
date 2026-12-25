"""串行播放一条回复，当前段开播后只预合成下一段。主线程独占 ROS 和缓存写入。"""
from concurrent.futures import Future
import logging
import threading
import time

from botbuddy.core.timing import measure
from botbuddy.voice.phrasing import speech_parts

logger = logging.getLogger(__name__)


class SpeechInterrupted(Exception):
    """新的原厂唤醒接管对话，沿播放器的正常清理路径停止旧音频。"""


class SpeechPlayback:
    """在会话内限制为一个后台合成任务，打断时不等待已经发出的网络请求。"""

    def __init__(self, cache, microphone, pump):
        """保存语音缓存、唤醒事件来源和主线程的非阻塞事件处理函数。"""
        self.cache, self.microphone, self.pump = cache, microphone, pump
        self.worker = None

    def checkpoint(self):
        """播放和等下一段时继续处理唤醒。预检阶段还没有正在播的回答。"""
        self.pump()
        generation = self.microphone.playback_generation
        if generation is not None and not self.microphone.current(generation):
            raise SpeechInterrupted()

    def prefetch(self, text):
        """后台只读缓存或合成 WAV。旧请求尚未返回时，本段按需准备，避免堆积。"""
        if self.worker is not None and self.worker.is_alive():
            return None
        future = Future()

        def fetch():
            """保留本次结果或错误，只有主线程仍需播放这一段时才取用。"""
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(self.cache.fetch(text))
                except BaseException as error:
                    future.set_exception(error)

        self.worker = threading.Thread(target=fetch, name='botbuddy-tts', daemon=True)
        self.worker.start()
        return future

    def play(self, output, text, on_finished=None):
        """按顺序提交当前回答的各段，打断时废弃余段和完成回调，不清空已播完的历史。"""
        parts = speech_parts(text)
        pending = None
        self.microphone.playback_generation = self.microphone.generation

        def started():
            """收到本段播放中反馈后再申请下一段，末段无需预取。"""
            nonlocal pending
            self.checkpoint()
            pending = self.prefetch(parts[index])
            if pending is not None:
                logger.info('TTS_PREFETCH part=%d/%d', index + 1, len(parts))

        def finished():
            """在末段开放接话前，再核对和结束反馈同时到达的唤醒事件。"""
            self.checkpoint()
            if on_finished is not None:
                on_finished()

        try:
            for index, part in enumerate(parts, 1):
                self.checkpoint()
                if pending is None:
                    path = self.cache.prepare(part)
                else:
                    start = time.monotonic()
                    while self.worker.is_alive():
                        self.worker.join(timeout=.025)
                        self.checkpoint()
                    logger.info('TTS_PREFETCH_WAIT part=%d/%d wait=%.3fs',
                                index, len(parts), time.monotonic() - start)
                    path = self.cache.store(*pending.result())
                    pending = None
                self.checkpoint()
                last = index == len(parts)
                with measure('本机提示音播放'):
                    output.play(path, on_started=None if last else started,
                                on_finished=finished if last else None)
            return True
        except SpeechInterrupted:
            logger.info('VOICE_PLAYBACK_INTERRUPTED part=%d/%d reason=kws', index, len(parts))
            return False
        finally:
            if pending is not None:
                pending.cancel()
            self.microphone.playback_generation = None
