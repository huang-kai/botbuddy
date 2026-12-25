"""用合成麦克风时差和原厂事件时序验证定向收音，不打开设备或读取录音。"""
import math
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

try:
    import numpy as np
except ImportError:
    np = None

from botbuddy.integrations.primebot.voice_direction import WakeDirection


def heading(angle):
    """给六个模拟麦克风产生与入射方向对应的相对时差。"""
    return tuple(math.cos(math.radians(angle - mic)) / math.sqrt(3) for mic in range(0, 360, 60))


class WakeDirectionTests(unittest.TestCase):
    """只根据真正的唤醒片段选人，方向不明确时不能沿用上次唤醒的方向。"""

    def setUp(self):
        """建立不连接音频设备的方向判定器。"""
        self.gate = WakeDirection()

    def speech(self, start, angle, frames=14):
        """每 40 毫秒提供一帧方向估计，不依赖固定的机器人朝向。"""
        for i in range(frames):
            self.gate.samples.append((start + i * .04, heading(angle)))

    def test_rewake_selects_new_source_without_first_sentence_calibration(self):
        """在接话期内换方向，前一位说话者不能继续发令。"""
        self.speech(10, 27)
        self.gate.follow(10.7, 235, 1)
        self.speech(12, 207)
        self.assertFalse(self.gate.accept(12, 12.7))
        self.speech(14, 32)
        self.assertTrue(self.gate.accept(14, 14.7))
        self.speech(16, 207)
        self.gate.follow(16.65, 55, 1)
        self.speech(18, 27)
        self.assertFalse(self.gate.accept(18, 18.6))
        self.speech(20, 199)
        self.assertTrue(self.gate.accept(20, 20.6))

    def test_unknown_or_stale_measurements_never_lock_old_bearing(self):
        """忽略失效方向、半平面歧义、缺失的时差和不稳定的多人方向。"""
        self.speech(10, 358)
        self.gate.follow(10.65, 359, 1)
        self.speech(11, 4)
        self.assertTrue(self.gate.accept(11, 11.6))
        self.speech(12, 170, 6)
        self.speech(12.24, 2, 6)
        self.assertTrue(self.gate.accept(12, 12.6))
        self.assertTrue(self.gate.accept(13, 13.6))
        for i, mode in enumerate((0, 2, 1)):
            self.gate.follow(16 + i * 3, 0, mode)
            self.speech(17 + i * 3, 175)
            self.assertTrue(self.gate.accept(17 + i * 3, 17.6 + i * 3))

    @unittest.skipIf(np is None, '阵列计算仅在有 NumPy 的音频板或开发环境运行')
    def test_synthetic_array_rejects_opposite_and_ignores_reference_channels(self):
        """随机改变麦序和波形，回采通道加入强干扰，验证方向比对不依赖绝对北向。"""
        from botbuddy.integrations.primebot.direction_process import delays
        rng = np.random.default_rng(911)
        for i in range(12):
            data = rng.normal(size=(1920, 8)) * 25
            data[:, :2] *= 200
            signal = rng.normal(size=1920) * 1200
            for column, offset in enumerate((3, -4, -1, 4, -3, 1), 2):
                data[:, column] += np.roll(signal, offset if i < 8 else -offset)
            vector = delays(data.astype('<i2').tobytes())
            self.assertIsNotNone(vector)
            self.gate.samples.append((100 + i * .04, vector))
            if i == 3:
                self.gate.follow(100.15, 98, 1)
        self.assertTrue(self.gate.accept(100.16, 100.31))
        self.assertFalse(self.gate.accept(100.32, 100.5))
        self.assertIsNone(delays(bytes(1920 * 16)))
        self.assertIsNone(delays(rng.normal(0, 300, (1920, 8)).astype('<i2').tobytes()))

    @unittest.skipIf(np is None, '需要 NumPy 运行模拟音频板进程')
    def test_direction_worker_sends_only_measurements_and_exits_on_close(self):
        """以合成音源代替系统采集，让实际子进程通过管道输出时差并在关闭后退出。"""
        from botbuddy.integrations.primebot.direction_process import SOURCE
        import sys
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = root / 'pactl'
            sources.write_text(f'#!/bin/sh\necho "1 {SOURCE} PipeWire s16le 8ch 48000Hz RUNNING"\n')
            capture = root / 'parec'
            capture.write_text(f'#!{sys.executable}\n' + """
import numpy as np, sys, time
signal = np.random.default_rng(11).normal(size=1920) * 1250
frame = np.column_stack([np.roll(signal, d) for d in (0, 0, 3, -4, 1, 4, -3, -1)])
for i in range(50):
    sys.stdout.buffer.write(frame.astype('<i2').tobytes())
    sys.stdout.buffer.flush()
    time.sleep(.04)
""")
            sources.chmod(0o700)
            capture.chmod(0o700)
            with patch.dict(os.environ, PRIMEBOT_AUDIO_HOST='local', PATH=directory + ':' + os.environ['PATH']):
                self.gate.start(root)
                proc = self.gate.process
                try:
                    limit = time.monotonic() + 8
                    while len(self.gate.samples) < 4 and time.monotonic() < limit and proc.poll() is None:
                        time.sleep(.02)
                    self.assertGreaterEqual(len(self.gate.samples), 4)
                    self.assertEqual(len(self.gate.samples[0][1]), 6)
                finally:
                    self.gate.close()
                self.assertEqual(proc.returncode, 0)
                self.assertFalse(self.gate.samples)
