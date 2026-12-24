"""显式运行的百炼付费评测。只做 WAV 意图判断和 Skill 规划，禁止执行动作。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import urllib.error

from prepare import CASES, VOICES, read_pcm
from botbuddy.config.storage import read_config
from botbuddy.core.planner import plan_audio
from botbuddy.providers.errors import ProviderNetworkError
from botbuddy.providers.qianwen import voice_models
from botbuddy.providers.qianwen.llm import audio_message, chat
from botbuddy.skills.registry import Registry

ROOMS = {'yue': ['廚房', '客廳'], 'ar': ['المطبخ', 'غرفة المعيشة'], 'bg': ['Кухня', 'Хол']}
CONTROLS = {'confirm': '确认', 'cancel': '取消', 'deny': '取消', 'exit': '退出助手'}
LABELS = ['light_on', 'light_off', 'music', 'prohibit_light', 'prohibit_music', 'confirm', 'cancel', 'exit', 'other']


class EvaluationRegistry(Registry):
    """限制评测只读公开的技能资料，用固定清单替代真实设备和账号。"""
    def __init__(self, directory, lang):
        """核对评测技能集合，再选择对应语言的模拟房间名。"""
        super().__init__(directory)
        if set(self.skills) != {'yeelight', 'diangetai'} or not all(s.get('adapter') for s in self.skills.values()):
            raise ValueError('请提供只含易来和点歌台的独立 CLI 技能目录。')
        self.rooms = ROOMS[lang]

    def read_file(self, name, relative='SKILL.md'):
        """限制模型只读取技能说明和宿主适配参考。"""
        if relative not in ('SKILL.md', 'references/buddy.md'):
            raise ValueError('评测只允许读取公开的技能说明和适配文档。')
        return super().read_file(name, relative)

    def planning_context(self, context, name=None):
        """用固定数据回答灯具清单和播放配置查询。"""
        if name == 'yeelight':
            return {name: dict(status='success', rooms=self.rooms, vocabulary=self.rooms, devices=[])}
        return {name: dict(status='success', play_seconds=30, music_effects=False)}


def classify(pcm, config):
    """单独测量模型对录音的意图判断，不调用业务工具。"""
    instruction = (f"直接听取录音，优先按{config['dialect']}理解，允许混说。只输出一个意图标签，不转录、不解释。"
                   "灯光开关即使缺少地点也按动作分类。禁止开关灯或放歌分别用 prohibit_light 或 prohibit_music。"
                   "明确确认、取消请求、退出助手分别用 confirm、cancel、exit。无法判断选 other。"
                   "全部可选标签为 " + ", ".join(LABELS))
    result = chat([{'role': 'system', 'content': instruction}, audio_message(pcm)], [], config)
    return result['content'].strip()


def score(lang, case, plan):
    """分别判断动作、参数、会话控制和应拒绝的请求。"""
    tasks, control = plan['tasks'], plan['control']
    if case in CONTROLS:
        return dict(control_ok=not tasks and (control == CONTROLS[case] or
                    (case == 'exit' and control == '退出语音助手')))
    if case in ('no_light', 'no_music', 'ambiguous'):
        return dict(no_trigger=not tasks and not control, replied=bool(plan['reply'].strip()))
    music = case in ('artist', 'song')
    skill, action = ('diangetai', 'play') if music else ('yeelight', 'set_power')
    selected = len(tasks) == 1 and (tasks[0]['skill'], tasks[0]['action']) == (skill, action)
    args = tasks[0]['args'] if selected else {}
    if case == 'artist':
        exact = args.get('artist', '').casefold() in ('adele', 'أديل', 'адел') and args.get('song') == ''
    elif case == 'song':
        exact = args.get('song', '').casefold() == 'hello' and args.get('artist') == ''
    else:
        room = {'kitchen_on': ROOMS[lang][0], 'living_off': ROOMS[lang][1]}.get(case, '')
        exact = args == dict(power=case.endswith('_on'), scope='room' if room else 'home', room=room, device='')
    return dict(skill_ok=selected, args_ok=selected and exact)


def evaluate(lang, args, settings):
    """按语言执行录音评测，保留失败样本以便复核。"""
    config, _ = voice_models(settings, lang)
    registry = EvaluationRegistry(args.skills, lang)
    try:
        for case, expected, *_ in CASES:
            pcm = read_pcm(args.samples / f'{lang}-{case}.wav')
            row = dict(lang=lang, case=case, model=config['model'], sha256=hashlib.sha256(pcm).hexdigest())
            start = time.monotonic()
            try:
                row['intent'] = classify(pcm, config)
                row['intent_ok'] = row['intent'] == expected
            except (ValueError, KeyError, OSError, ProviderNetworkError) as error:
                if isinstance(error, urllib.error.HTTPError):
                    raise
                row['intent_error'] = type(error).__name__
            row['intent_seconds'] = round(time.monotonic() - start, 3)
            start = time.monotonic()
            try:
                proposal = plan_audio(pcm, registry, config, confirming=case in ('confirm', 'cancel', 'deny'))
                row.update(proposal, control=proposal.control, calls=proposal.state.calls)
                row.update(score(lang, case, row))
            except (ValueError, KeyError, OSError, ProviderNetworkError) as error:
                if isinstance(error, urllib.error.HTTPError):
                    raise
                row['plan_error'] = str(error) if isinstance(error, ValueError) else type(error).__name__
            row['plan_seconds'] = round(time.monotonic() - start, 3)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        registry.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('samples', type=Path)
    parser.add_argument('skills', type=Path)
    parser.add_argument('--live', type=Path, required=True, metavar='providers.yaml')
    args = parser.parse_args()
    settings = read_config(args.live)['qianwen']
    with TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=3) as pool:
        os.environ['BOTBUDDY_HOME'] = tmp
        list(pool.map(lambda lang: evaluate(lang, args, settings), VOICES))
