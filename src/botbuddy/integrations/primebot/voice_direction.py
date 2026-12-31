"""用最近一次唤醒词的阵列时差筛选原厂 VAD。这里只接收方向数据，不接收阵列音频。"""
import logging
import math
import os
from collections import deque
from pathlib import Path
import subprocess
import sys
import threading

logger = logging.getLogger(__name__)
MIN_FRAMES = 4
# 理想阵列中侧向时差向量正交，带噪模拟的最低分约 -0.016，给边界估计留少量余量。
MIN_SIMILARITY = -.02


def similarity(left, right):
    """比较两个时差单位向量，不把结果当作机器人坐标系的方位角。"""
    return sum(a * b for a, b in zip(left, right))


def mean_direction(samples):
    """返回方向与一致性，帧数不足或向量均值过短时只提供诊断值。"""
    if not samples:
        return None, 0.
    total = [0.] * 6
    for vector, weight in samples:
        for i, value in enumerate(vector):
            total[i] += value * weight
    length = math.hypot(*total)
    consistency = length / sum(weight for _, weight in samples)
    if len(samples) < MIN_FRAMES or consistency < .85:
        return None, consistency
    return [value / length for value in total], consistency


def dominant_wake(samples):
    """只对不稳定的唤醒词补选主方向，最多约 24 帧，不在整句提问上做两两比较。"""
    weighted = [(vector, quality ** 2) for vector, quality in samples]
    best, support = [], 0.
    for center, _ in weighted:
        group = [(v, w) for v, w in weighted if similarity(center, v) >= .80]
        score = sum(w for _, w in group)
        if score > support:
            best, support = group, score
    if support < .60 * sum(w for _, w in weighted):
        return None
    return mean_direction(best)[0]


class WakeDirection:
    """按唤醒事件选择方向。没有足够证据时保留原厂收音。"""

    def __init__(self):
        """仅保留时间、方向和质量分，覆盖最长 18 秒的单句和唤醒词。"""
        self.samples = deque(maxlen=500)
        self.target = self.process = None

    def start(self):
        """在运控板启动独立测向进程，待机时复用，限制矩阵计算线程数。"""
        if self.process:
            if self.process.poll() is None:
                return
            self.close()
        try:
            script = Path(__file__).with_name('direction_process.py')
            self.process = subprocess.Popen(
                [sys.executable, '-B', '-u', str(script)], env=dict(os.environ, OPENBLAS_NUM_THREADS='1'),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            logger.warning('VOICE_DIRECTION unavailable，继续普通收音')
            return
        self.reader = threading.Thread(target=self.read, args=(self.process,), daemon=True)
        self.reader.start()

    def read(self, proc):
        """校验子进程传来的时间、六维时差和质量分，丢弃不完整或异常的帧。"""
        for line in proc.stdout:
            if line.strip() == 'ready':
                logger.info('VOICE_DIRECTION ready')
                continue
            try:
                at, *vector, quality = map(float, line.split())
                if (math.isfinite(at) and len(vector) == 6 and .99 < math.hypot(*vector) < 1.01
                        and .30 <= quality <= 1):
                    self.samples.append((at, vector, quality))
            except ValueError:
                continue
        if not proc.stdin.closed:
            logger.warning('VOICE_DIRECTION unavailable，继续普通收音')

    def close(self):
        """通过控制管道结束本机测向采集，保留原厂 Agent。"""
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
        self.target = None
        self.samples.clear()

    def window(self, start, end):
        """截取同一时间窗的测向快照，避免读取期间新帧改变判断。"""
        return [(v, q) for t, v, q in tuple(self.samples) if start <= t <= end]

    def follow(self, at, doa, mode):
        """每次唤醒重新锁定，先等权判断，仅在方向分散时按质量补选。"""
        self.target = None
        samples, source = [], 'none'
        if mode == 1 and 0 <= doa < 360:
            samples = self.window(at - .95, at)
            self.target, _ = mean_direction([(v, 1.) for v, _ in samples])
            if self.target is not None:
                source = 'mean'
            elif len(samples) >= MIN_FRAMES:
                self.target = dominant_wake(samples)
                if self.target is not None:
                    source = 'cluster'
        self.samples.clear()
        logger.info('VOICE_DIRECTION wake_deg=%s mode=%s locked=%s frames=%d source=%s',
                    doa, mode, self.target is not None, len(samples), source)

    def accept(self, start, end):
        """仅在两次测量都稳定且时差分布明显不同时拒绝该段，不把相似度当作方位角。"""
        if self.target is None:
            logger.info('VOICE_DIRECTION fallback reason=no_target')
            return True
        samples = self.window(start, end)
        voice, consistency = mean_direction([(v, 1.) for v, _ in samples])
        if voice is None:
            logger.info('VOICE_DIRECTION fallback reason=unstable_voice frames=%d consistency=%.4f',
                        len(samples), consistency)
            return True
        # 判定和日志使用相同精度，便于在设备上复核边界样本。
        score = round(similarity(self.target, voice), 4)
        accepted = score >= MIN_SIMILARITY
        logger.info('VOICE_DIRECTION %s similarity=%.4f frames=%d consistency=%.4f',
                    'accepted' if accepted else 'ignored', score, len(samples), consistency)
        return accepted
