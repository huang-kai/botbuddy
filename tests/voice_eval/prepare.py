"""用 macOS 内置音色生成可重复的测试输入。只写到命令行给定的样本目录。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import wave

VOICES = {'yue': 'Sinji', 'ar': 'Majed', 'bg': 'Daria'}
CASES = json.loads(Path(__file__).with_name('cases.json').read_text(encoding='utf-8'))


def read_pcm(path):
    """核对采样格式和时长，拒绝空白或不符合门控输入的样本。"""
    with wave.open(str(path)) as audio:
        if audio.getparams()[:3] != (1, 2, 16000):
            raise ValueError(f'音频格式不符 {path}')
        pcm = audio.readframes(audio.getnframes())
        if not 6400 <= len(pcm) <= 480000 or not any(pcm):
            raise ValueError(f'无有效采样或时长超出 0.2–15 秒 {path}')
        return pcm


def prepare(directory):
    """按固定语料生成各语言的合成样本，转换成与原厂 VAD 一致的采样格式。"""
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        raw = str(Path(tmp) / 'sample.aiff')
        for index, (lang, voice) in enumerate(VOICES.items()):
            for identifier, _, *examples in CASES:
                path = directory / f'{lang}-{identifier}.wav'
                subprocess.run(['say', '-v', voice, '-o', raw, examples[index]], check=True)
                subprocess.run(['ffmpeg', '-nostdin', '-y', '-v', 'error', '-i', raw,
                                '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', path], check=True)
                print(path.name, round(len(read_pcm(path)) / 32000, 3))


if __name__ == '__main__':
    prepare(Path(sys.argv[1]))
