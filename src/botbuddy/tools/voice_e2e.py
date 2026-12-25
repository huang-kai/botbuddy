"""Mac 扬声器 -> T1 麦克风回归；结束时退出平台并检查门控恢复全开。"""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import threading
import time
import uuid

AUDIO = {'wake': '元仔元仔.m4a', 'command': '播放周杰伦的晴天.m4a',
         'single': '元仔，播放周杰伦的晴天.m4a', 'double': '元仔元仔，播放周杰伦的晴天.m4a'}


def require_clean_turn(lines):
    """区分正常接话与异常恢复，避免把错误后的重开窗口误判为成功。"""
    if any(line.startswith(('TURN_ERROR', 'TURN_NETWORK_ERROR', 'AUDIO_ERROR', 'DIANGETAI_ERROR')) for line in lines):
        raise RuntimeError('接话轮次发生错误，不能把恢复后的监听窗口算作通过')


class Session:
    """监督一次显式启动的真机语音回归，记录电脑播放和机器人反馈的先后顺序。"""
    def __init__(self, args):
        """复用指定的 SSH 会话启动远端进程，并新建本轮独立的事件日志。"""
        self.args = args
        self.ssh = ['ssh', '-S', args.ssh_socket, '-o', 'BatchMode=yes', args.host]
        self.remote = args.remote_dir
        self.events = []
        self.changed = threading.Condition()
        self.output = (args.output / 'events.jsonl').open('x')
        os.chmod(self.output.name, 0o600)
        command = ('source /robot/etc/basic_env >/dev/null 2>&1 && '
                   'source /robot/software/housekeeper/bin/setup.bash >/dev/null 2>&1 && '
                   'mkdir -p ' + shlex.quote(self.remote) + ' && echo $$ > ' + shlex.quote(self.remote + '/session.pid') + ' && '
                   'exec /home/run/.botbuddy/bin/botbuddy start')
        self.process = subprocess.Popen(self.ssh + ['bash -c ' + shlex.quote(command)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def record(self, kind, **fields):
        """按时间记录一条事件，通知等待反馈的测试步骤。"""
        event = dict(at=time.time(), kind=kind, **fields)
        with self.changed:
            self.events.append(event)
            self.output.write(json.dumps(event, ensure_ascii=False) + '\n')
            self.output.flush()
            self.changed.notify_all()
        return len(self.events) - 1

    def read(self):
        """读取远端标准输出，在进程退出时通知等待方。"""
        for line in self.process.stdout:
            line = line.rstrip()
            self.record('robot', line=line)
            if line.startswith(('TTS ', 'VOICE_', 'DIANGETAI_ERROR', 'TURN_ERROR', 'TURN_NETWORK_ERROR')):
                print(line, flush=True)
        self.record('closed')

    def wait(self, predicate, since, seconds):
        """从给定位置限时查找符合条件的反馈，排除上一轮日志。"""
        deadline = time.monotonic() + seconds
        with self.changed:
            cursor = since
            while True:
                while cursor < len(self.events):
                    event = self.events[cursor]
                    cursor += 1
                    if event['kind'] == 'robot' and predicate(event['line']):
                        return cursor - 1
                    if event['kind'] == 'closed':
                        raise RuntimeError('BotBuddy exited; inspect session log')
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Expected robot event not received')
                self.changed.wait(min(remaining, 1))

    def play(self, name):
        """按本轮设置的音量播放选定的本地测试录音。"""
        self.record('computer_audio_start', audio=name, gain=self.args.gain)
        subprocess.run(['/usr/bin/afplay', '-v', str(self.args.gain), str(self.args.recordings / AUDIO[name])],
                       check=True, timeout=20)
        self.record('computer_audio_end', audio=name)

    def window_after_music(self, since, seconds):
        """核对目标、执行结果及结束后的接话或等待唤醒状态。"""
        done = self.wait(lambda line: line == f'TTS 已播放 {seconds} 秒，歌曲已停止。'
                         or line.startswith(('DIANGETAI_ERROR', 'TURN_ERROR')),
                         since, seconds + 100)
        if self.events[done]['line'].startswith(('DIANGETAI_ERROR', 'TURN_ERROR')):
            raise RuntimeError('Music failed; inspect log before further audio tests')
        window = self.wait(lambda line: line.startswith(('VOICE_WINDOW_OPEN', 'VOICE_WAITING_FOR_NATIVE_LISTENING')),
                           done, 35)
        lines = [event.get('line', '') for event in self.events[since:window + 1]]
        require_clean_turn(lines)
        if 'VOICE_PROCESSING' not in lines or not any(
                line.startswith('TTS ') and '正在播放音乐' in line and '周杰伦' in line and '晴天' in line
                for line in lines):
            raise RuntimeError('未确认语音处理和点歌目标，检查技能反馈。')
        return window

    def seed(self, seconds):
        """先播放唤醒词，等本次原厂应答结束并进入接话窗口再播放指令。"""
        begin = len(self.events)
        self.record('seed_begin')
        self.play('wake')
        self.wait(lambda line: line.startswith('VOICE_WINDOW_OPEN ') and line.endswith('after KWS'), begin, 12)
        self.play('command')
        return self.window_after_music(begin, seconds)

    def stop(self):
        """只中断本次启动的进程并检查是否收到恢复全开日志。"""
        code = ('import os,signal;from pathlib import Path;'
                f'p=int(Path({self.remote + "/session.pid"!r}).read_text());'
                'a=Path(f"/proc/{p}/cmdline").read_bytes().split(bytes([0]));'
                'assert b"/home/run/.botbuddy/main.py" in a and b"start" in a;os.kill(p,signal.SIGINT)')
        try:
            if self.process.poll() is None:
                subprocess.run(self.ssh + ['python3 -c ' + shlex.quote(code)], check=True, timeout=15)
            self.process.wait(timeout=100)
            self.reader.join(timeout=2)
            restored = any(e.get('line') == 'VOICE_CUTOFF mask=63' for e in self.events)
            self.record('session_end', restore_confirmed=restored, returncode=self.process.returncode)
            print('SESSION_END', 'restore_confirmed=' + str(restored), flush=True)
            if not restored:
                raise RuntimeError('未收到门控全开成功日志，请检查原厂语音门控。')
        finally:
            self.output.close()


def main():
    """解析验收参数，组织真机回放步骤并在结束时关闭会话。"""
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, choices=(10, 60), required=True)
    parser.add_argument('--ssh-socket', required=True, help='已登录实际安装板的 SSH ControlPath')
    parser.add_argument('--host', default='run@10.1.1.100')
    parser.add_argument('--recordings', type=Path, required=True, help='含四条中文命名 M4A 的目录')
    parser.add_argument('--output', type=Path, required=True, help='新建的私有结果目录')
    parser.add_argument('--gain', type=float, default=1, help='afplay 播放增益；先检查峰值避免削波')
    parser.add_argument('--cases', nargs='+', choices=['no_wake', 'single', 'double', 'split'], default=['no_wake', 'single', 'double', 'split'])
    parser.add_argument('--repeat', type=int, default=1)
    args = parser.parse_args()
    if not 0 < args.gain <= 3 or args.repeat < 1:
        parser.error('gain 须为 (0, 3]，repeat 须为正整数')
    for name in AUDIO.values():
        if not (args.recordings / name).is_file():
            parser.error('缺少录音：' + name)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    # 每次测试独立 PID 文件，避免结束时误操作另一轮会话。
    args.remote_dir = '/home/run/.botbuddy/runtime/voice-test-' + uuid.uuid4().hex
    ssh = ['ssh', '-S', args.ssh_socket, '-o', 'BatchMode=yes', args.host]
    # 每次启动前核验真实配置，不在用例中偷偷改变时长或动作开关。
    code = ('import sys;sys.path[:0]=["/home/run/.botbuddy/src","/home/run/.botbuddy/_deps"];'
            'from botbuddy.config.storage import skill_config;c=skill_config("diangetai");'
            f'assert c["play_seconds"]=={args.seconds} and c["music_effects"] is False;'
            'print("TEST_CONFIG_VERIFIED")')
    subprocess.run(ssh + ['python3 -c ' + shlex.quote(code)], check=True, timeout=15)
    session = Session(args)
    results = []
    try:
        session.wait(lambda line: line == 'VOICE_WAITING_FOR_NATIVE_LISTENING startup', 0, 150)
        window = session.seed(args.seconds)
        for repeat in range(args.repeat):
            for case in args.cases:
                waiting = session.events[window]['line'].startswith('VOICE_WAITING_FOR_NATIVE_LISTENING')
                begin = session.record('case_begin', case=case, repeat=repeat + 1,
                                       music_seconds=args.seconds, window=session.events[window])
                print('CASE_BEGIN', case, repeat + 1, flush=True)
                time.sleep(.5)
                if case in ('no_wake', 'single', 'double'):
                    session.play({'no_wake': 'command', 'single': 'single', 'double': 'double'}[case])
                elif case == 'split':
                    session.play('wake')
                    time.sleep(3)
                    session.play('command')
                else:
                    raise ValueError(case)
                if waiting and case == 'no_wake':
                    # 超过 30 秒的任务结束后，未重新唤醒就不应再处理点歌录音。
                    try:
                        session.wait(lambda line: line in ('VOICE_PROCESSING', 'VOICE_VAD subscribed'), begin, 12)
                    except TimeoutError:
                        require_clean_turn([e.get('line', '') for e in session.events[begin:]])
                    else:
                        raise RuntimeError('等待唤醒时意外重新收音。')
                    status = 'ignored_in_standby'
                else:
                    window = session.window_after_music(begin, args.seconds)
                    status = 'passed'
                result = dict(case=case, repeat=repeat + 1, status=status)
                results.append(result)
                session.record('case_result', **result)
                print('CASE_RESULT', json.dumps(result, ensure_ascii=False), flush=True)
    finally:
        # 先请求退出并核实门控，再写入结果文件。
        try:
            session.stop()
        finally:
            (args.output / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
