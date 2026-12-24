"""同一批 WAV 交错比较两份 BotBuddy 源码。仅显式 --live 付费，不运行技能或独立分类器。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import perf_counter
from unittest.mock import patch
import urllib.error

from evaluate import CASES, VOICES, EvaluationRegistry, plan_audio, read_config, read_pcm, score, voice_models
from botbuddy.providers.qianwen import llm


def measure(args, source, lang, case):
    """核对运行版本，记录一条语音规划中的请求次数、连接和工具耗时。"""
    if not Path(llm.__file__).resolve().is_relative_to(source.resolve()):
        raise RuntimeError('实际加载的 BotBuddy 版本与指定路径不符')
    config, _ = voice_models(read_config(args.live)['qianwen'], lang)
    pcm = read_pcm(args.samples / f'{lang}-{case}.wav')
    requests = []
    connect = http.client.HTTPSConnection.connect
    request = llm.request_message

    def timed_connect(connection):
        """独立统计建立 HTTPS 连接所用的时间。"""
        start = perf_counter()
        try:
            return connect(connection)
        finally:
            requests[-1]['connect_ms'] = round((perf_counter() - start) * 1000, 2)

    def timed_request(*a, **kw):
        """记录每一次模型请求的耗时以及返回的工具类型。"""
        start = perf_counter()
        entry = {}
        requests.append(entry)
        try:
            reply = request(*a, **kw)
            calls = reply.get('tool_calls')
            entry['tool'] = calls[0]['function']['name'] if calls else 'reply'
            return reply
        finally:
            entry['ms'] = round((perf_counter() - start) * 1000, 2)

    row = dict(lang=lang, case=case, sha256=hashlib.sha256(pcm).hexdigest(), model=config['model'],
               utc=datetime.now(timezone.utc).isoformat(), requests=requests, tasks=[], control='', reply='')
    with TemporaryDirectory() as home, patch.dict(os.environ, BOTBUDDY_HOME=home):
        registry = EvaluationRegistry(args.skills, lang)
        try:
            with patch.object(http.client.HTTPSConnection, 'connect', timed_connect), \
                    patch.object(llm, 'request_message', timed_request):
                start = perf_counter()
                try:
                    plan = plan_audio(pcm, registry, config, confirming=case in ('confirm', 'cancel', 'deny'))
                    row.update(plan, control=plan.control)
                except urllib.error.HTTPError as error:
                    row['http_error'] = error.code
                except ValueError as error:
                    row['plan_error'] = str(error)[:120]
                row['plan_ms'] = round((perf_counter() - start) * 1000, 2)
        finally:
            registry.close()
    scores = score(lang, case, row)
    if 'plan_error' in row or 'http_error' in row:
        scores = dict.fromkeys(scores, False)
    row.update(scores, calls=len(requests), connections=sum('connect_ms' in r for r in requests))
    encoded = json.dumps(row, ensure_ascii=False)
    if config['api_key'] in encoded:
        raise RuntimeError('拒绝保存包含密钥的结果')
    print(encoded)


def compare(args, sources):
    """在两个源码版本上使用相同的语音样本并配对保存结果。"""
    original = {(r['lang'], r['case']): r['sha256'] for r in map(
        json.loads, Path(__file__).with_name('2026-12-23.jsonl').read_text().splitlines())}
    jobs = [(lang, case) for lang in VOICES for case, *_ in CASES]
    for lang, case in jobs:
        pcm = read_pcm(args.samples / f'{lang}-{case}.wav')
        if hashlib.sha256(pcm).hexdigest() != original[lang, case]:
            raise ValueError('样本与原评测不一致')
    random.Random(20261224).shuffle(jobs)
    stop, lock = Event(), Lock()

    def pair(job):
        """按安排的先后次序测量同一条音频，减少顺序带来的偏差。"""
        i, (lang, case) = job
        for version in (list(sources) if i % 2 == 0 else reversed(sources)):
            if stop.is_set():
                return
            # 每次独立导入指定版本。进程启动、注册表创建和录音读盘都在计时范围外。
            env = dict(os.environ, PYTHONPATH=str(sources[version].resolve()))
            try:
                result = subprocess.run([sys.executable, '-B', *sys.argv, '--one', version, lang, case],
                                        env=env, check=True, text=True, stdout=subprocess.PIPE)
                row = dict(json.loads(result.stdout), version=version)
            except Exception:
                stop.set()
                raise
            if 'http_error' in row:
                stop.set()
            with lock:
                print(json.dumps(row, ensure_ascii=False), file=output, flush=True)
                print(i, version, lang, case, row['plan_ms'], row['calls'], row['connections'],
                      row.get('http_error') or row.get('plan_error') or '', flush=True)

    with args.output.open('x', encoding='utf-8') as output, ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(pair, enumerate(jobs)))
    if stop.is_set():
        raise SystemExit('服务异常，已停止新请求')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('samples', type=Path)
    parser.add_argument('skills', type=Path)
    parser.add_argument('--live', type=Path, required=True)
    parser.add_argument('--baseline-src', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--one', nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    sources = {'before': args.baseline_src, 'after': Path(__file__).resolve().parents[2] / 'src'}
    if args.one:
        version, lang, case = args.one
        measure(args, sources[version], lang, case)
    else:
        compare(args, sources)
