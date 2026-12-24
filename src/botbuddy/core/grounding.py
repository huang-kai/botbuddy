"""把技能预览和槽位要求合并为一次整批确认，避免只确认或执行其中一部分。"""


def confirmation_for(plan, registry, text, snapshot, *, dialect=None):
    """先询问各技能的预览接口，有任一项需要确认就说清整批操作和对象。"""
    questions = []
    for task in plan['tasks']:
        guard = getattr(registry.load(task['skill']), 'confirmation', None) if task['action'] != 'script' else None
        question = guard(task['action'], task['args'], text, snapshot.get(task['skill'], {})) if guard else None
        if question is not None and not isinstance(question, str):
            raise ValueError('技能确认内容须为文本或空值。')
        questions.append(question or getattr(plan, 'slot_confirmations', {}).get(task['id']))
    if not any(questions) and not getattr(plan, 'require_confirmation', False):
        return None
    # 多技能整轮等待，不提前播放音乐或执行其他副作用。
    descriptions = []
    for task, question in zip(plan['tasks'], questions):
        description = question or registry.load(task['skill']).describe(task['action'], task['args'])
        description = description.strip().removeprefix('请确认').lstrip('：: ').removeprefix('正在')
        descriptions.append(description.rstrip('。！？!? '))
    if dialect == 'yue':
        return '系咪要' + '，同埋'.join(descriptions) + '？请讲“确认”或者“取消”。'
    return '请确认：' + '，并且'.join(descriptions) + '？请说“确认”或“取消”。'
