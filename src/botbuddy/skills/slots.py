"""普通话语音 Beta。只为已注册的普通动作补充槽位说明和校验条件。"""
import logging
import re
from dataclasses import dataclass

from botbuddy.config.storage import read_config
from botbuddy.skills.metadata import MAX_DOCUMENT, resolve_skill_file

logger = logging.getLogger(__name__)


def intent_name(skill, action):
    """首轮工具和普通任务共用同一标识，确保两种提交都能找到原动作的约束。"""
    return f'intent__{skill}__{action}'


@dataclass
class Intent:
    """把技能已有动作适配为模型工具，校验通过后仍交给宿主调度。"""
    skill: str
    action: str
    tool: dict
    ask: str
    constraints: list

    def missing(self, args):
        """识别缺少的必填参数，保留 false 和有默认值的可选字段。"""
        return not isinstance(args, dict) or any(k not in args for k in self.tool['function']['parameters']['required'])

    def task(self, args):
        """将一次意图调用还原为只有一个节点、没有依赖的普通任务。"""
        return dict(id='1', skill=self.skill, action=self.action, args=args, after=[])

    def check(self, args, snapshot):
        """返回追问和额外的确认描述。没有唯一适用规则时不放行。"""
        rules = [r for r in self.constraints if all(args[k] == v for k, v in r.get('when', {}).items())]
        if len(rules) != 1:
            return self.ask, ''
        rule = rules[0]
        ask = rule.get('ask', self.ask)
        if (any(not args[k].strip() for k in rule.get('require_nonempty', []))
                or any(args[k] for k in rule.get('require_empty', []))):
            return ask, ''
        if any(r.get('unique') for r in self.constraints) and (
                not isinstance(snapshot, dict) or snapshot.get('status') != 'success'):
            return '暂时查不到目标清单，请稍后再试。', ''
        for source, match in rule.get('unique', {}).items():
            if not isinstance(snapshot.get(source), list):
                return '暂时查不到目标清单，请稍后再试。', ''
            items = snapshot[source]
            if isinstance(match, str):
                count = items.count(args[match]) if args[match].strip() else 0
            else:
                filters = {key: args[k] for key, k in match.items() if args[k]}
                if not filters:
                    return ask, ''
                count = sum(1 for item in items if isinstance(item, dict)
                            and all(item.get(key) == value for key, value in filters.items()))
            if count != 1:
                return ask, ''
        return '', rule.get('confirm', '')


def _text(value):
    """限制发送给模型的槽位说明和本地提示语长度，拒绝纯空白。"""
    return isinstance(value, str) and 0 < len(value.strip()) <= 200


def _validate_rule(rule, fields):
    """按已注册的参数和类型核对条件、目标字段和追问模板。"""
    if (not isinstance(rule, dict) or set(rule) - {'when', 'require_nonempty', 'require_empty',
                                                  'unique', 'ask', 'confirm'}
            or any(not _text(rule[k]) for k in ('ask', 'confirm') if k in rule)):
        raise ValueError()
    for key, value in rule.get('when', {}).items():
        field = fields[key]
        if (type(value) is not {'string': str, 'boolean': bool, 'integer': int}[field['type']]
                or 'enum' in field and value not in field['enum']):
            raise ValueError()
    for key in ('require_nonempty', 'require_empty'):
        names = rule.get(key, [])
        if not isinstance(names, list) or any(fields[k]['type'] != 'string' for k in names):
            raise ValueError()
    for match in rule.get('unique', {}).values():
        names = [match] if isinstance(match, str) else match.values()
        if not names or any(fields[k]['type'] != 'string' for k in names):
            raise ValueError()


def _intent(name, skill, action, spec):
    """只从已注册的普通动作复制参数契约，槽位文件仅补充语义和约束。"""
    definition = skill['actions'][action]
    fields = definition['parameters']
    label = intent_name(name, action)
    if (not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', label) or action == 'script'
            or definition.get('interaction') == 'exclusive' or set(spec['slots']) != set(fields)):
        raise ValueError()
    if (set(spec) != {'description', 'slots', 'ask', 'constraints'}
            or not all(_text(s) for s in [spec['description'], spec['ask'], *spec['slots'].values()])
            or not isinstance(spec['constraints'], list) or not spec['constraints']):
        raise ValueError()
    for rule in spec['constraints']:
        _validate_rule(rule, fields)
        if rule.get('unique') and not skill.get('adapter', {}).get('context'):
            raise ValueError()
    properties = {}
    for field, rule in fields.items():
        properties[field] = {k: rule[k] for k in ('type', 'enum', 'default') if k in rule}
        properties[field]['description'] = spec['slots'][field]
    function = dict(name=label, description=spec['description'],
                    parameters=dict(type='object', properties=properties, additionalProperties=False,
                                    required=[k for k in fields if 'default' not in fields[k]]))
    return Intent(name, action, dict(type='function', function=function), spec['ask'], spec['constraints'])


def voice_intents(registry):
    """逐个读取启用技能的独立声明，配置无效只让对应技能退回普通规划。"""
    result = {}
    for name, skill in registry.skills.items():
        root = skill.get('root')
        try:
            if not root or not (root / 'cfg/slots.yaml').is_file():
                continue
            path = resolve_skill_file(root, 'cfg/slots.yaml')
            if path.stat().st_size > MAX_DOCUMENT:
                raise ValueError()
            config = read_config(path, private=False)
            if config.get('enabled', True) is False:
                continue
            if (set(config) - {'version', 'enabled', 'intents'}
                    or type(config['version']) is not int or config['version'] != 1
                    or config.get('enabled', True) is not True):
                raise ValueError()
            intents = [_intent(name, skill, k, v) for k, v in config['intents'].items()]
            result.update({intent_name(i.skill, i.action): i for i in intents})
        except (KeyError, TypeError, ValueError, AttributeError, OSError, RecursionError):
            logger.warning('技能 %s 的 cfg/slots.yaml 无效，本轮使用普通 Agent。', name)
    return result
