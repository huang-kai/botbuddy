#!/usr/bin/env python3
"""T1、Q1 共用的本地 ROS 节点、音频互斥和服务预检。播放及停止由 NativeMedia 管理。"""
from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path
import signal
import stat
import threading
import time
import uuid

from botbuddy.config.storage import SetupError

CANCEL = threading.Event()
FRONTEND_LOCK = Path('/tmp/primebot-voice-frontend.lock')


class AudioError(SetupError):
    """表示语音接管、播报或机载接口检查失败。"""
    pass


class AudioRequestRejected(AudioError):
    """服务明确拒绝了请求，区别于超时后结果未知。"""


def check_cancel():
    """把会话收到的退出信号转成可清理的中断。"""
    if CANCEL.is_set():
        raise AudioError('连接关闭或收到退出信号。')


def successful(response):
    """同时检查机载服务的返回码和业务状态。"""
    return response.header.code == 0 and response.status.value == 1


@contextlib.contextmanager
def frontend_lock():
    """与独立语音应用共用本机前端锁；锁文件长期保留，避免换 inode 绕过互斥。"""
    try:
        descriptor = os.open(FRONTEND_LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise AudioError('原厂语音前端锁不可用或不安全。') from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise AudioError('原厂语音前端锁须为当前用户的私有普通文件。')
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AudioError('另一个语音应用正在使用原厂前端，请先结束该应用。') from None
        yield
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def audio_session(runtime, factory=None):
    """在音频锁内管理机器人节点和退出信号，结束时恢复原信号处理器。"""
    CANCEL.clear()
    old_signals = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    for sig in old_signals:
        signal.signal(sig, lambda *_: CANCEL.set())
    try:
        with frontend_lock(), (runtime / 'audio.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AudioError('已有语音任务运行。')
            audio = (factory or RobotAudio)()
            try:
                yield audio
            finally:
                audio.close()
    finally:
        for sig, handler in old_signals.items():
            signal.signal(sig, handler)


class RobotAudio:
    """持有独立的 ROS 上下文和执行器，为门控及媒体播放提供事件处理。"""
    def __init__(self, checkpoint=None):
        """门控节点独立处理事件，播报节点在等待时兼顾主会话。"""
        self.checkpoint = checkpoint
        import rclpy
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.signals import SignalHandlerOptions
        from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
        self.context = Context()
        rclpy.init(context=self.context, signal_handler_options=SignalHandlerOptions.NO)
        self.node = rclpy.create_node('botbuddy_audio_' + uuid.uuid4().hex[:8], context=self.context)
        self.executor = SingleThreadedExecutor(context=self.context)
        self.executor.add_node(self.node)
        self.qos = QoSProfile(depth=50, reliability=ReliabilityPolicy.BEST_EFFORT,
                              durability=DurabilityPolicy.VOLATILE)

    def spin(self, seconds=.05, cancellable=True):
        """处理一次 ROS 事件，清理阶段允许继续接收反馈。"""
        if cancellable:
            check_cancel()
            if self.checkpoint is not None:
                self.checkpoint()
        self.executor.spin_once(timeout_sec=seconds)

    def call(self, client, request, timeout=5, cancellable=True):
        """限时等待服务与应答，区分明确拒绝和结果未知，超时不重发。"""
        deadline = time.monotonic() + timeout
        while not client.service_is_ready():
            self.spin(cancellable=cancellable)
            if time.monotonic() > deadline:
                raise AudioError('音频服务不可用。')
        future = client.call_async(request)
        while not future.done():
            self.spin(cancellable=cancellable)
            if time.monotonic() > deadline:
                raise AudioError('音频请求超时，执行结果未知；未重发。')
        result = future.result()
        header = getattr(result, 'response', getattr(result, 'header', None))
        if header is None:
            raise AudioError('音频服务未返回有效响应头，执行结果未知。')
        if not successful(header):
            if header.status.value == 2:  # CommonState.FAILURE
                raise AudioRequestRejected('音频服务返回失败状态。')
            raise AudioError('音频服务未确认成功，执行结果未知。')
        return result

    def check(self):
        """确认本机播放和停止服务均已就绪。"""
        from aimdk_msgs.srv import PlayMediaFile, StopTtsTraceId
        clients = [self.node.create_client(kind, '/aimdk_5Fmsgs/srv/' + kind.__name__)
                   for kind in (PlayMediaFile, StopTtsTraceId)]
        try:
            ready = [client.wait_for_service(timeout_sec=8) for client in clients]
            return dict(play_service=ready[0], stop_service=ready[1])
        finally:
            for client in clients:
                self.node.destroy_client(client)

    def close(self):
        """按执行器、节点和上下文的顺序释放 ROS 资源。"""
        self.executor.remove_node(self.node)
        self.executor.shutdown()
        self.node.destroy_node()
        self.context.shutdown()
