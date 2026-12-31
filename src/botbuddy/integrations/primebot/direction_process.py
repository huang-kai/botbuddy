"""在运控板就地测量内置阵列的到达时差。每次只处理 40 毫秒，标准输出不含音频。"""
import os
import select
import subprocess
import sys
import time

import numpy as np

SOURCE = 'alsa_input.platform-aw89403_sound.pro-input-0'
SAMPLES = 1920
WINDOW = np.hanning(SAMPLES)
LEFT, RIGHT = np.triu_indices(6, 1)
# 48 kHz 下 ±18 个采样点约为 ±13 厘米声程。预先算好这 37 个时差的逆变换系数。
PHASE = (2 / SAMPLES) * np.exp((2j * np.pi / SAMPLES) * np.outer(np.arange(12, 201), np.arange(-18, 19)))


def delays(frame):
    """对 6 个麦的 15 对通道做 GCC-PHAT，返回时差单位向量和本帧的方向质量分。"""
    # 机载 SDK 原始 8 通道的前两路是扬声器回采，不使用引擎内部重排后的通道编号。
    mics = np.frombuffer(frame, dtype='<i2').reshape(SAMPLES, 8)[:, 2:].T
    if not mics.any():
        return None
    spectrum = np.fft.rfft(mics * WINDOW)
    # 频率分辨率为 25 Hz。仅在 300～5000 Hz 内找峰，降低直流、低频振动和弱频点的影响。
    band = spectrum[:, 12:201]
    cross = band[LEFT] * band[RIGHT].conj()
    level = np.abs(cross)
    peak = level.max(axis=1, keepdims=True)
    weighted = cross / np.maximum(level, np.maximum(peak * .01, 1))
    # 只计算阵列范围内的互相关，省下对 15 对通道逐一做完整逆变换的开销。
    nearby = (weighted @ PHASE).real
    peaks = nearby.max(axis=1)
    # 先排除频点过少的干扰。再按每对麦本帧可达到的峰值归一化，避免误删窄带人声。
    if np.median(peaks) < .015:
        return None
    ceiling = (2 / SAMPLES) * np.abs(weighted).sum(axis=1)
    quality = np.median(peaks / np.maximum(ceiling, 1e-6))
    if quality < .30:
        return None
    lag = nearby.argmax(axis=1) - 18
    offsets = (np.bincount(LEFT, lag, minlength=6) - np.bincount(RIGHT, lag, minlength=6)) / 6
    scale = np.linalg.norm(offsets)
    if scale < 2 or np.median(np.abs(offsets[LEFT] - offsets[RIGHT] - lag)) > 1:
        return None
    return offsets / scale, quality


def main():
    """只读内置 8 通道源，父进程关闭管道时立即释放自己的采集进程。"""
    sources = subprocess.check_output(['pactl', 'list', 'short', 'sources'], text=True, timeout=3)
    if not any(row.split()[1:6] == [SOURCE, 'PipeWire', 's16le', '8ch', '48000Hz']
               for row in sources.splitlines()):
        raise SystemExit('unsupported array')
    command = ['parec', '--raw', '--device=' + SOURCE, '--format=s16le', '--channels=8',
               '--channel-map=' + ','.join('aux' + str(i) for i in range(8)),
               '--rate=48000', '--latency-msec=40', '--no-remix', '--no-remap']
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as capture:
        try:
            frame = bytearray()
            ready = False
            while True:
                readable = select.select([sys.stdin, capture.stdout], [], [], 3)[0]
                if sys.stdin in readable or not readable:
                    break
                chunk = os.read(capture.stdout.fileno(), SAMPLES * 16 - len(frame))
                if not chunk:
                    break
                frame.extend(chunk)
                if len(frame) < SAMPLES * 16:
                    continue
                at = time.time()
                result = delays(frame)
                frame.clear()
                if not ready:
                    print('ready', flush=True)
                    ready = True
                if result is not None:
                    vector, quality = result
                    print(f'{at:.4f}', *(f'{v:.4f}' for v in vector), f'{quality:.6f}', flush=True)
        finally:
            capture.terminate()
            try:
                capture.wait(timeout=1)
            except subprocess.TimeoutExpired:
                capture.kill()


if __name__ == '__main__':
    main()
