#!/usr/bin/env python3
"""T1、Q1 共用的 ROS 节点、音频互斥和跨板文件传输。播放及停止由 NativeMedia 管理。"""
from __future__ import annotations
import logging

import contextlib
import fcntl
import os
from pathlib import Path
import signal
import shlex
import socket
import stat
import subprocess
import tempfile
import threading
import time
import uuid

from botbuddy.config.storage import SetupError

logger = logging.getLogger(__name__)

CANCEL = threading.Event()
FRONTEND_LOCK = Path('/tmp/primebot-voice-frontend.lock')
from .device import detect_device, audio_host
SSH = {'connect_timeout': 8, 'alive_interval': 5, 'alive_count': 2, 'persist_seconds': 1800}


class AudioError(SetupError):
    """表示语音接管、音频传输或机载接口检查失败。"""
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


def ssh_options(runtime):
    """构造非交互 SSH 参数，沿用当前应用的复用连接和旧主机记录。"""
    options = ['-o', 'BatchMode=yes', '-o', f'ConnectTimeout={SSH["connect_timeout"]}', '-o', f'ServerAliveInterval={SSH["alive_interval"]}',
               '-o', f'ServerAliveCountMax={SSH["alive_count"]}', '-o', f'ControlPath={runtime}/soc0.sock']
    # 旧安装保留自己的主机记录；新向导使用标准 SSH 配置，供独立技能共用。
    if (runtime / 'known_hosts').exists():
        options += ['-o', f'UserKnownHostsFile={runtime}/known_hosts']
    return options


def connect_soc0(runtime):
    """串行建立并验证到音频主机的 SSH 连接，本地播放时跳过。"""
    detect_device()
    if audio_host() == 'local':
        return
    # 串行建连，避免两个启动进程同时清理或创建控制 socket。
    with (runtime / 'soc0-connect.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AudioError('另一个任务正在建立跨板 SSH 连接，请稍后重试。') from None
        if soc0_connected(runtime):
            return
        path = runtime / 'soc0.sock'
        try:
            previous = path.lstat()
        except FileNotFoundError:
            previous = None
        if previous is not None:
            if not stat.S_ISSOCK(previous.st_mode) or previous.st_uid != os.getuid():
                raise AudioError('跨板 SSH 控制路径被其他文件占用，未删除。')
            # check 失败不等于失效；仅删除确定拒绝连接且属于当前用户的 socket。
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(1)
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    current = path.lstat()
                    if (current.st_dev, current.st_ino) != (previous.st_dev, previous.st_ino):
                        raise AudioError('跨板 SSH 连接状态已变化，请重试。')
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    raise AudioError('无法确认跨板 SSH 控制连接状态，未删除。') from None
                else:
                    raise AudioError('跨板 SSH 控制连接仍被占用，但复用检查失败，未删除。')
        try:
            subprocess.run(['ssh', *ssh_options(runtime), '-o', 'StrictHostKeyChecking=yes',
                            '-o', 'ControlMaster=yes', '-o', f'ControlPersist={SSH["persist_seconds"]}', '-Nf', audio_host()],
                           check=True, timeout=60)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            raise AudioError('跨板 SSH 登录失败或超时，请运行 botbuddy onboard 配置运控板连接后重试。') from None
        # SSH 返回 0 也可能已禁用复用，必须确认实际控制连接可用。
        if not soc0_connected(runtime):
            raise AudioError('跨板 SSH 复用连接未建立，请检查 SSH 提示后重试。')


def soc0_connected(runtime):
    """检查当前复用连接能否响应，不主动建立新连接。"""
    if audio_host() == 'local':
        return True
    try:
        result = subprocess.run(['ssh', *ssh_options(runtime), '-O', 'check', audio_host()],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        return result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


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
                raise AudioError('已有点歌台任务运行。')
            audio = (factory or RobotAudio)(runtime)
            try:
                yield audio
            finally:
                audio.close()
    finally:
        for sig, handler in old_signals.items():
            signal.signal(sig, handler)


def run_child(args, timeout, checkpoint=None):
    """执行可取消的跨板文件操作，超时或中断时回收子进程。"""
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + timeout
            while proc.poll() is None:
                check_cancel()
                if checkpoint is not None:
                    checkpoint()
                if time.monotonic() > deadline:
                    raise AudioError('音频子任务超时。')
                time.sleep(.05)
            if proc.returncode:
                raise AudioError('跨板音频传输失败。')
            output.seek(0)
            return output.read(65536)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


class RobotAudio:
    """持有独立的 ROS 上下文和执行器，为门控及媒体播放提供事件处理。"""
    def __init__(self, runtime):
        """校验设备身份并初始化节点，具体服务客户端由使用方按需创建。"""
        detect_device()
        self.runtime = runtime
        import rclpy
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.signals import SignalHandlerOptions
        from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
        self.context = Context()
        rclpy.init(context=self.context, signal_handler_options=SignalHandlerOptions.NO)
        self.node = rclpy.create_node('qqmusic_audio_' + uuid.uuid4().hex[:8], context=self.context)
        self.executor = SingleThreadedExecutor(context=self.context)
        self.executor.add_node(self.node)
        self.qos = QoSProfile(depth=50, reliability=ReliabilityPolicy.BEST_EFFORT,
                              durability=DurabilityPolicy.VOLATILE)

    def spin(self, seconds=.05, cancellable=True):
        """处理一次 ROS 事件，清理阶段允许继续接收反馈。"""
        if cancellable:
            check_cancel()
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
        """探测当前使用的媒体播放和停止服务，以及需要的 SSH 连接。"""
        from aimdk_msgs.srv import PlayMediaFile, StopTtsTraceId
        clients = [self.node.create_client(kind, '/aimdk_5Fmsgs/srv/' + kind.__name__)
                   for kind in (PlayMediaFile, StopTtsTraceId)]
        try:
            ready = [client.wait_for_service(timeout_sec=8) for client in clients]
            return dict(play_service=ready[0], stop_service=ready[1],
                        soc0_ssh_connected=soc0_connected(self.runtime))
        finally:
            for client in clients:
                self.node.destroy_client(client)

    @contextlib.contextmanager
    def prepared_audio(self, path, checkpoint=None):
        """提供音频主机可访问的路径，退出时仅清理本次上传的临时文件。"""
        if audio_host() == 'local':
            yield Path(path).resolve()
            return
        # 非本地服务只传输本任务文件，不假设跨板共享文件系统。
        raw = run_child(['ssh', *ssh_options(self.runtime), audio_host(),
                         'mktemp -d /tmp/qiyuan-qqmusic.XXXXXXXX'], 12, checkpoint=checkpoint)
        directory = raw.decode().strip()
        import re
        if not re.fullmatch(r'/tmp/qiyuan-qqmusic\.[a-zA-Z0-9]{8}', directory):
            raise AudioError('未取得可验证的临时音频目录。')
        remote = directory + '/audio.wav'
        try:
            run_child(['scp', *ssh_options(self.runtime), str(path), f'{audio_host()}:{remote}'], 45, checkpoint=checkpoint)
            yield Path(remote)
        finally:
            # 只清理本次创建的媒体目录，不删除原厂文件或日志。
            try:
                subprocess.run(['ssh', *ssh_options(self.runtime), audio_host(),
                                'rm -f ' + shlex.quote(remote) + ' && rmdir ' + shlex.quote(directory)],
                               check=True, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                logger.warning('临时音频清理未确认，请检查本次 /tmp/qiyuan-qqmusic.* 目录。')

    def close(self):
        """按执行器、节点和上下文的顺序释放 ROS 资源。"""
        self.executor.remove_node(self.node)
        self.executor.shutdown()
        self.node.destroy_node()
        self.context.shutdown()
