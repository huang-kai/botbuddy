"""离线复核同一轮的全部样本，缺失、重复或校验失败都不能提高准确率。"""
import json
from pathlib import Path
from statistics import median
import sys

from evaluate import CASES, VOICES, score


def summarize(path):
    """核对样本全集，重新评分并分语言汇总准确率和耗时中位数。"""
    rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
    expected = {(lang, name): intent for lang in VOICES for name, intent, *_ in CASES}
    if len(rows) != len(expected) or {(r['lang'], r['case']) for r in rows} != set(expected):
        raise ValueError('录音清单不一致，检查缺失、重复或未知的样本。')
    for row in rows:
        lang, name = row['lang'], row['case']
        row['intent_ok'] = row.get('intent') == expected[lang, name]
        if 'plan_error' in row:
            row.update(tasks=[], control='', reply='')
        result = score(lang, name, row)
        for field, value in result.items():
            row[field] = value and 'plan_error' not in row
    print('语言    意图    Skill动作    含参数    否定或澄清    会话控制    动作规划中位秒数')
    for lang in [*VOICES, 'all']:
        group = [row for row in rows if row['lang'] == lang or lang == 'all']
        values = []
        for field in ('intent_ok', 'skill_ok', 'args_ok', 'no_trigger', 'control_ok'):
            cases = [row for row in group if field in row]
            values.append(f'{sum(row[field] for row in cases)}/{len(cases)}')
        latency = median(row['plan_seconds'] for row in group if 'skill_ok' in row)
        print(lang, *values, f'{latency:.2f}', sep='\t')


if __name__ == '__main__':
    summarize(Path(sys.argv[1]))
