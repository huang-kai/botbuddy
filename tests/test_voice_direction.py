"""用合成麦克风时差和原厂事件时序验证定向收音，不打开设备或读取录音。"""
import math
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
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

    def speech(self, start, angle, frames=14, quality=.7):
        """每 40 毫秒提供一帧方向估计，不依赖固定的机器人朝向。"""
        for i in range(frames):
            self.gate.samples.append((start + i * .04, heading(angle), quality))

    def test_only_unstable_wake_can_use_dominant_group(self):
        """唤醒的 11 帧中有 9 帧同向，提问遇到同类混合声源时仍应放行。"""
        self.speech(10, 345, 9)
        self.speech(10.36, 105, 2)
        with self.assertLogs(level='INFO') as logs:
            self.gate.follow(10.5, 345, 1)
        self.assertIn('locked=True frames=11 source=cluster', logs.output[-1])
        self.speech(11, 105, 9)
        self.assertFalse(self.gate.accept(11, 11.35))
        self.speech(11.36, 345, 2)
        self.assertTrue(self.gate.accept(11, 11.5))

    def test_allow_sway_and_right_angles_but_reject_opposite_side(self):
        """理想阵列中，唤醒者向左右移动到侧方仍可讲话，明显来自背面时拦截。"""
        self.speech(10, 350)
        self.gate.follow(10.6, 350, 1)
        for i, delta in enumerate((0, -60, 60, -90, 90, -91, 91, -92, 92, -120, 120, 180)):
            start = 11 + i
            with self.subTest(delta=delta):
                self.speech(start, 350 + delta)
                self.assertEqual(self.gate.accept(start, start + .6), abs(delta) <= 91)

    def test_same_position_evidence_distinguishes_fallback_from_a_match(self):
        """原地提问时区分同向、高分但帧数不足、方向分散这三种放行原因。"""
        self.speech(10, 5)
        self.gate.follow(10.6, 5, 1)
        self.speech(11, 5, 6)
        self.speech(12, 5, 2)
        self.speech(13, 5, 4)
        self.speech(13.2, 185, 4)
        with self.assertLogs(level='INFO') as logs:
            for t in (11, 12, 13):
                self.assertTrue(self.gate.accept(t, t + .5))
        self.assertIn('accepted similarity=1.0000 frames=6 consistency=1.0000', logs.output[0])
        self.assertIn('fallback reason=unstable_voice frames=2', logs.output[1])
        self.assertIn('fallback reason=unstable_voice frames=8 consistency=0.0000', logs.output[2])

    def test_stable_wake_uses_all_frames_even_with_unequal_quality(self):
        """稳定唤醒按普通均值计算，质量分仅用于不稳定唤醒的补选。"""
        self.speech(10, 0, 4, .3)
        self.speech(10.16, 60, 4, 1.)
        with self.assertLogs(level='INFO') as logs:
            self.gate.follow(10.4, 30, 1)
        self.assertIn('source=mean', logs.output[-1])
        for value, expected in zip(self.gate.target, heading(30)):
            self.assertAlmostEqual(value, expected)

    def test_wake_group_requires_four_frames_and_sixty_percent_of_squared_quality(self):
        """少数高质量帧可成为主方向，但需满足帧数、权重门槛，并清除旧目标。"""
        self.speech(10, 0, 4, .8)
        self.speech(10.16, 180, 6, .5)
        self.gate.follow(10.5, 0, 1)
        self.speech(11, 180, 4)
        self.assertFalse(self.gate.accept(11, 11.2))
        for n, m, q, locked in [(6, 4, 1., True), (5, 4, 1., False), (3, 5, .3, False)]:
            with self.subTest(n=n, m=m, q=q):
                self.speech(12, 0, n, 1.)
                self.speech(12.3, 180, m, q)
                self.gate.follow(12.6, 0, 1)
                self.assertEqual(self.gate.target is not None, locked)
                self.assertFalse(self.gate.samples)

    def test_worker_protocol_rejects_incomplete_or_invalid_quality(self):
        """错误帧不能参与加权，后续合法测量仍可使用。"""
        row = '10 1 0 0 0 0 0'
        lines = [row + suffix for suffix in ('', ' nan', ' inf', ' 1.1', ' 0.2', ' .75')]
        self.gate.read(SimpleNamespace(stdout=lines, stdin=SimpleNamespace(closed=True)))
        self.assertEqual(list(self.gate.samples), [(10, [1, 0, 0, 0, 0, 0], .75)])

    def test_dominant_group_must_itself_be_stable(self):
        """两侧声音都靠近中间帧，但合在一起过于分散，不能用中间帧强行锁定。"""
        self.speech(10, 0, 1)
        self.speech(10.04, 36, 4)
        self.speech(10.20, -36, 4)
        self.gate.follow(10.4, 0, 1)
        self.assertIsNone(self.gate.target)

    @unittest.skipIf(np is None, '需要 NumPy 生成模拟阵列帧')
    def test_noise_dominated_signal_with_plausible_delays_is_not_used(self):
        """时差几何可行且绝对峰值约 0.031，但归一化质量仅约 0.16，不能用于测向。"""
        from botbuddy.integrations.primebot.direction_process import delays, SAMPLES
        rng = np.random.default_rng(7)
        base = rng.normal(0, 750, SAMPLES)
        mics = np.array([np.roll(base, i) for i in (6, 3, -3, -6, -3, 3)])
        mics += rng.normal(0, 1600, mics.shape)
        frame = np.column_stack((np.zeros((SAMPLES, 2)), mics.T))
        self.assertIsNone(delays(frame.astype('<i2').tobytes()))

    @unittest.skipIf(np is None, '需要 NumPy 生成模拟阵列帧')
    def test_coherent_narrow_speech_is_kept_but_a_single_tone_is_not(self):
        """复现固定门槛漏掉 400～1200 Hz 一致信号的情形，保留窄带干扰保护。"""
        from botbuddy.integrations.primebot.direction_process import delays, SAMPLES
        rng = np.random.default_rng(20261227)
        spectrum = np.fft.rfft(rng.standard_normal(SAMPLES))
        spectrum[:16] = spectrum[49:] = 0
        for tone in (False, True):
            if tone:
                spectrum[17:] = 0
            signal = np.fft.irfft(spectrum)
            signal *= 1000 / np.sqrt(np.mean(signal ** 2))
            offsets = (6, 3, -3, -6, -3, 3)
            data = np.column_stack([np.roll(signal, i) for i in (0, 0, *offsets)])
            result = delays(np.rint(data).astype('<i2').tobytes())
            if tone:
                self.assertIsNone(result)
            else:
                self.assertIsNotNone(result)
                vector, quality = result
                self.assertGreater(quality, .95)
                self.assertGreater(vector @ np.array(offsets) / np.linalg.norm(offsets), .99)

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

    @unittest.skipIf(np is None, '阵列计算仅在有 NumPy 的运控板或开发环境运行')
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
            result = delays(data.astype('<i2').tobytes())
            self.assertIsNotNone(result)
            self.gate.samples.append((100 + i * .04, *result))
            if i == 3:
                self.gate.follow(100.15, 98, 1)
        self.assertTrue(self.gate.accept(100.16, 100.31))
        self.assertFalse(self.gate.accept(100.32, 100.5))
        self.assertIsNone(delays(bytes(1920 * 16)))
        self.assertIsNone(delays(rng.normal(0, 300, (1920, 8)).astype('<i2').tobytes()))

    @unittest.skipIf(np is None, '需要 NumPy 运行模拟运控板进程')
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
            with patch.dict(os.environ, PATH=directory + ':' + os.environ['PATH']):
                self.gate.start()
                proc = self.gate.process
                try:
                    limit = time.monotonic() + 8
                    while len(self.gate.samples) < 4 and time.monotonic() < limit and proc.poll() is None:
                        time.sleep(.02)
                    self.assertGreaterEqual(len(self.gate.samples), 4)
                    self.assertEqual(len(self.gate.samples[0][1]), 6)
                    self.assertTrue(.3 <= self.gate.samples[0][2] <= 1.)
                finally:
                    self.gate.close()
                self.assertEqual(proc.returncode, 0)
                self.assertFalse(self.gate.samples)
