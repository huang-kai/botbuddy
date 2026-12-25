"""用最近一次唤醒词的阵列时差筛选原厂 VAD。这里只接收方向数据，不接收阵列音频。"""
import logging
import math
from collections import deque
from pathlib import Path
import shlex
import subprocess
import threading

from .device import host_command

logger = logging.getLogger(__name__)


class WakeDirection:
    """按唤醒事件选择方向。没有足够证据时保留原厂收音。"""

    def __init__(self):
        """仅保留方向向量，覆盖最长 18 秒的单句和唤醒词。"""
        self.samples = deque(maxlen=500)
        self.target = self.process = None

    def start(self, runtime):
        """沿用音频板连接启动临时测向进程，回到待机时复用仍在运行的进程。"""
        if self.process:
            if self.process.poll() is None:
                return
            self.close()
        try:
            script = Path(__file__).with_name('direction_process.py').read_text()
            command = 'exec env OPENBLAS_NUM_THREADS=1 python3 -B -u -c ' + shlex.quote(script)
            self.process = subprocess.Popen(host_command(runtime, command), stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            logger.warning('VOICE_DIRECTION unavailable，继续普通收音')
            return
        self.reader = threading.Thread(target=self.read, args=(self.process,), daemon=True)
        self.reader.start()

    def read(self, proc):
        """只接受时间和六个有限的时差分量，随时排空管道，避免模型等待期间积压。"""
        for line in proc.stdout:
            if line.strip() == 'ready':
                logger.info('VOICE_DIRECTION ready')
                continue
            try:
                at, *vector = map(float, line.split())
                if len(vector) == 6 and math.isfinite(at) and .99 < math.hypot(*vector) < 1.01:
                    self.samples.append((at, vector))
            except ValueError:
                continue
        if not proc.stdin.closed:
            logger.warning('VOICE_DIRECTION unavailable，继续普通收音')

    def close(self):
        """关闭控制管道，让音频板结束自有采集；不停止原厂 Agent。"""
        if self.process:
            proc = self.process
            proc.stdin.close()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            self.reader.join(timeout=1)
            proc.stdout.close()
            self.process = None
        self.reset()

    def reset(self):
        """结束对话时清除目标和测量记录，下一次唤醒重新取样。"""
        self.target = None
        self.samples.clear()

    def bearing(self, start, end):
        """选择一致的主方向，丢弃太短、方向分散和通道不稳定的片段。"""
        samples = [v for t, v in tuple(self.samples) if start <= t <= end]
        if len(samples) < 4:
            return None
        total = [sum(axis) for axis in zip(*samples)]
        length = math.hypot(*total)
        if length < .85 * len(samples):
            return None
        return [x / length for x in total]

    def follow(self, at, doa, mode):
        """用本次唤醒词自身校准方向，未知角度或半平面时清空旧目标。"""
        self.target = None
        if mode == 1 and 0 <= doa < 360:
            self.target = self.bearing(at - .95, at)
        self.samples.clear()
        logger.info('VOICE_DIRECTION wake_deg=%s mode=%s locked=%s', doa, mode, self.target is not None)

    def accept(self, start, end):
        """仅在两次测量都稳定且时差分布明显不同时拒绝该段，不把相似度当作方位角。"""
        if self.target is None:
            return True
        voice = self.bearing(start, end)
        if voice is None:
            return True
        similarity = sum(a * b for a, b in zip(self.target, voice))
        if similarity < .7:
            logger.info('VOICE_DIRECTION ignored similarity=%.2f', similarity)
            return False
        return True
