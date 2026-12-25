"""普通话可选槽位只生成已注册的候选任务，确认和执行继续由宿主负责。"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from botbuddy.config.storage import write_config
from botbuddy.core.grounding import confirmation_for
from botbuddy.core.planner import plan_audio
from botbuddy.skills.registry import Registry
from test_agent_loop import tool


class VoiceSlotTests(unittest.TestCase):
    """用临时技能验证普通话意图从加载、追问到提交及确认的边界。"""
    def setUp(self):
        """建立只允许规划的测试灯控，模拟两个房间里的同名壁灯。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = patch.dict(os.environ, BOTBUDDY_HOME=str(root / 'home'))
        env.start()
        self.addCleanup(env.stop)
        self.skill = root / 'lamps'
        self.skill.mkdir()
        (self.skill / 'SKILL.md').write_text('---\nname: lamps\ndescription: 灯控\n---\n仅供选中的灯控读取。')
        (self.skill / 'main.py').write_text('raise AssertionError("不能访问设备")')
        cli = {'configure': ['main.py'], 'context': ['main.py', 'context'],
               'actions': {'switch': {'command': ['main.py', 'switch'],
                           'parameters': {'power': {'type': 'boolean'}, 'room': {'type': 'string'},
                                          'scope': {'type': 'string', 'enum': ['room', 'home', 'device']},
                                          'device': {'type': 'string'}}, 'resources': ['lights']}}}
        write_config(self.skill / 'cfg/pkg.yaml', {'botbuddy': {'version': 1, 'cli': cli}})
        self.spec = dict(description='一次开关灯', slots=dict(power='开关', scope='范围', room='房间', device='灯名'),
                         ask='要控制哪盏灯？', constraints=[
                             dict(when={'scope': 'room'}, require_nonempty=['room'], require_empty=['device'],
                                  unique={'rooms': 'room'}),
                             dict(when={'scope': 'device'}, require_nonempty=['device'],
                                  unique={'devices': {'name': 'device', 'room': 'room'}}, ask='哪个房间的灯？'),
                             dict(when={'scope': 'home', 'power': False}, require_empty=['room', 'device'],
                                  confirm='关闭全屋灯')])
        self.slots = self.skill / 'cfg/slots.yaml'
        write_config(self.slots, dict(version=1, intents={'switch': self.spec}))
        self.registry = Registry(root)
        self.addCleanup(self.registry.close)
        self.registry.planning_context = Mock(return_value={'lamps': dict(
            status='success', rooms=['客厅', '厨房'], devices=[dict(name='壁灯', room='客厅'), dict(name='壁灯', room='厨房')])})
        self.pcm = bytes(12800)
        self.config = dict(language='zh', dialect='普通话')
        self.args = dict(power=False, scope='room', device='', room='厨房')
        self.action = 'intent__lamps__switch'

    def audio(self, *messages, config=None, **kwargs):
        """按顺序回放模型响应，并保留首轮公布的工具清单用于断言。"""
        with patch('botbuddy.core.planner.chat', side_effect=messages) as cloud:
            result = plan_audio(self.pcm, self.registry, config or self.config, **kwargs)
            self.tools = [t['function'] for t in cloud.call_args_list[0].args[1]]
            return result

    def test_one_request_yields_existing_action_and_no_private_context_in_tools(self):
        """首轮复用已注册动作，工具声明不携带家庭清单或命令模板。"""
        snapshots = {}
        proposal = self.audio(tool(self.action, self.args, 'intent1'), skill_context=snapshots)
        self.assertEqual(proposal['tasks'], [dict(id='1', skill='lamps', action='switch', args=self.args, after=[])])
        self.assertEqual(proposal.state.calls, 1)
        advertised = next(t for t in self.tools if t['name'] == self.action)
        self.assertEqual(advertised['parameters']['properties']['power']['type'], 'boolean')
        self.assertNotIn('main.py', str(self.tools))
        self.assertNotIn('客厅', str(self.tools))
        self.assertEqual(snapshots['lamps']['rooms'], ['客厅', '厨房'])

    def test_missing_unknown_ambiguous_or_conflicting_targets_ask_before_execution(self):
        """目标缺失、类型错误、冲突和重名都先追问。"""
        for args in [{}, dict(self.args, power=0), dict(self.args, room=' '), dict(self.args, room='车库'),
                     dict(self.args, scope='device', device='', room=''), dict(self.args, scope='home'),
                     dict(self.args, scope='device', room='', device='壁灯'), dict(self.args, scope='all'),
                     dict(self.args, command='unregistered'), dict(self.args, scope='home', power=True, room='')]:
            with self.subTest(args=args):
                p = self.audio(tool(self.action, args, 'intent1'))
                self.assertEqual(p['tasks'], [])
                self.assertIn('？', p['reply'])
        args = dict(self.args, scope='device', device='壁灯')
        self.assertEqual(self.audio(tool(self.action, args, 'one'))['tasks'][0]['args'], args)

    def test_direct_intent_checks_skill_without_loading_model_only_references(self):
        """一次提交仍核对技能正文和清单，不再为不存在的下一次请求准备参考资料。"""
        with (self.skill / 'SKILL.md').open('a') as stream:
            stream.write('\n[适配说明](references/buddy.md)')
        with patch.object(self.registry, 'read_file', wraps=self.registry.read_file) as read:
            proposal = self.audio(tool(self.action, self.args, 'one'))
        self.assertEqual(len(proposal['tasks']), 1)
        read.assert_called_once_with('lamps', 'SKILL.md')
        self.registry.planning_context.assert_called_once()

    def test_empty_refresh_cannot_reuse_an_earlier_successful_inventory(self):
        """同一句中主动刷新失败时也不应再用第一次读取到的清单。"""
        self.registry.planning_context.side_effect = [self.registry.planning_context.return_value, {}]
        task = dict(id='a', skill='lamps', action='switch', args=self.args, after=[])
        proposal = self.audio(tool('read_skill_file', dict(skill='lamps', path='SKILL.md'), 'r'),
                              tool('get_skill_context', dict(skill='lamps'), 'q'),
                              tool('execute_tasks', dict(tasks=[task]), 'submit'))
        self.assertFalse(proposal['tasks'])
        self.assertNotIn('lamps', proposal.state.snapshots)

    def test_overlapping_rules_never_choose_an_arbitrary_action(self):
        """两条约束同时命中时，宿主应追问并暂停。"""
        self.spec['constraints'].append({'when': {'power': False}})
        write_config(self.slots, dict(version=1, intents={'switch': self.spec}))
        p = self.audio(tool(self.action, self.args, 'one'))
        self.assertFalse(p['tasks'])
        self.assertEqual(p['reply'], self.spec['ask'])

    def test_home_question_adds_to_existing_confirmation(self):
        """全屋声明补足确认要求，不能覆盖技能自己的确认文案。"""
        self.registry.load('lamps').confirmation = Mock(return_value=None)
        p = self.audio(tool(self.action, dict(self.args, scope='home', room=''), 'h'))
        self.assertIn('关闭全屋灯', confirmation_for(p, self.registry, '', {}))
        self.registry.load('lamps').confirmation.return_value = '关闭全屋灯，技能核对'
        self.assertIn('技能核对', confirmation_for(p, self.registry, '', {}))

    def test_failed_context_clears_the_previous_room_list(self):
        """获取新清单失败后，上一轮的房间不能继续使用。"""
        snapshots = {'lamps': dict(status='success', rooms=['厨房'])}
        self.registry.planning_context.return_value = {}
        p = self.audio(tool(self.action, self.args, 'intent1'), skill_context=snapshots)
        self.assertFalse(p['tasks'])
        self.assertFalse(snapshots)

    def test_original_agent_batch_needs_all_targets_before_submission(self):
        """普通 Agent 的复合计划也必须先核对所有灯控目标。"""
        first = dict(id='a', skill='lamps', action='switch', args=self.args, after=[])
        second = dict(first, id='b', args=dict(self.args, room='车库'), after=['a'])
        read = tool('read_skill_file', dict(skill='lamps', path='SKILL.md'), 'r')
        p = self.audio(read, tool('execute_tasks', {'tasks': [first, second]}, 'two'))
        self.assertFalse(p['tasks'])
        self.assertIn('？', p['reply'])
        second['args']['room'] = '客厅'
        p = self.audio(read, tool('execute_tasks', {'tasks': [first, second]}, 'two'))
        self.assertEqual(p['tasks'], [first, second])

    def test_disabled_missing_and_bad_definitions_leave_normal_agent_available(self):
        """关闭、缺失或无效的声明只影响该技能的语音快捷入口。"""
        for settings in [None, {'enabled': False}, {'version': True}, {'version': 1, 'enabled': 'no'},
                         {'version': 1, 'intents': {'arbitrary': self.spec}},
                         {'version': 1, 'intents': {'switch': dict(self.spec, slots={'script': '命令'})}},
                         {'version': 1, 'intents': {'switch': dict(self.spec, constraints=[dict(typo='room')])}},
                         {'version': 1, 'intents': {'switch': dict(self.spec, constraints=[dict(unique={'a': 'foo'})])}}]:
            with self.subTest(settings=settings):
                if settings is None:
                    self.slots.unlink()
                else:
                    write_config(self.slots, settings)
                p = self.audio({'content': '你好。'})
                self.assertEqual(p['reply'], '你好。')
                self.assertNotIn(self.action, [t['name'] for t in self.tools])
                self.registry.planning_context.assert_not_called()

    def test_confirmation_and_other_languages_cannot_use_beta(self):
        """确认录音与其他语言不能直接提交普通话意图。"""
        for lang in ('yue', 'ar', 'bg'):
            self.audio({'content': 'Hi'}, config=dict(language=lang, dialect=lang))
            self.assertNotIn(self.action, [t['name'] for t in self.tools])
        answer = self.audio(tool('voice_control', {'words': '取消'}, 'no'), confirming=True)
        self.assertEqual(answer.control, '取消')
        self.assertEqual([t['name'] for t in self.tools], ['voice_control'])
        self.registry.planning_context.assert_not_called()

    def test_invalid_or_mixed_slot_response_cannot_create_action(self):
        """拒绝格式错误或同时包含疑问的意图响应。"""
        broken = tool(self.action, {}, 'bad')
        broken['tool_calls'][0]['function']['arguments'] = '{'
        mixed = dict(tool(self.action, self.args, 'mix'), content='你确定要关灯吗？')
        for message in (broken, mixed):
            p = self.audio(message)
            self.assertFalse(p['tasks'])
            self.assertIn('？', p['reply'])

    def test_mandarin_promise_to_turn_off_is_not_a_completed_action(self):
        """只有关灯承诺且没有工具调用时要求纠正。"""
        answer = self.audio({'content': '好的，我这就帮您关掉客厅的灯。'}, {'content': '好的，那就不关了。'})
        self.assertEqual(answer['reply'], '好的，那就不关了。')
        self.assertFalse(answer['tasks'])
        self.assertEqual(self.audio({'content': '我会关心你的感受。'})['reply'], '我会关心你的感受。')

    def test_filled_slots_with_extra_words_must_be_confirmed_and_never_spoken_as_success(self):
        """带附言的候选必须单独确认，附言不能成为执行反馈。"""
        message = dict(tool(self.action, self.args, 'one'), content='我这就关掉厨房的灯。')
        p = self.audio(message)
        self.assertEqual(p['tasks'][0]['args'], self.args)
        self.assertEqual(p['reply'], '')
        self.registry.load('lamps').describe = Mock(return_value='正在关厨房灯')
        self.assertIn('关厨房灯', confirmation_for(p, self.registry, '', {}))
        for words in ('好的，不关灯。', '你想关灯吗？', '取消本次操作。', '没有找到这盏灯。'):
            self.assertFalse(self.audio(dict(message, content=words))['tasks'])

    def test_mandarin_does_not_promise_music_search_without_a_task(self):
        """避免把未提交的搜歌请求描述为正在执行。"""
        p = self.audio({'content': '好的，我来为您搜索歌曲。'}, {'content': '请告诉我想听什么歌。'})
        self.assertEqual(p['reply'], '请告诉我想听什么歌。')

    def test_single_intent_stops_after_real_feedback_without_second_write(self):
        """单项任务得到结果后结束，不能引出第二次写入。"""
        from botbuddy.core.planner import continue_plan
        proposal = self.audio(tool(self.action, self.args, 'one'))
        with patch('botbuddy.core.planner.chat', side_effect=AssertionError('单个意图不追加任务')):
            final = continue_plan(proposal, {'1': {'status': 'success', 'message': '灯已关闭'}}, self.registry)
        self.assertEqual(final['tasks'], [])
        self.assertEqual(final.state.messages[-1]['tool_call_id'], 'one')

    def test_missing_mandatory_argument_pauses_all_actions(self):
        """整批中的一个必填槽位缺失时，其他动作一同暂停。"""
        first = dict(id='a', skill='lamps', action='switch', args=self.args, after=[])
        second = dict(first, id='b', args={'power': False}, after=['a'])
        p = self.audio(tool('read_skill_file', dict(skill='lamps', path='SKILL.md'), 'r'),
                       tool('execute_tasks', {'tasks': [first, second]}, 'e'))
        self.assertEqual(p['tasks'], [])
        self.assertEqual(p['reply'], self.spec['ask'])

    def test_out_of_root_config_is_ignored_and_unannounced_intent_cannot_execute(self):
        """越界声明和未公布的意图均不能成为执行入口。"""
        text = self.slots.read_text()
        self.slots.unlink()
        outside = self.skill.parent / 'outside.yaml'
        outside.write_text(text)
        self.slots.symlink_to(outside)
        self.audio({'content': '你好。'})
        self.assertNotIn(self.action, [t['name'] for t in self.tools])
        with self.assertRaisesRegex(ValueError, '未知平台工具'):
            self.audio(tool(self.action, self.args, 'intent1'))
        self.registry.planning_context.assert_not_called()

    def test_full_home_is_blocked_when_its_inventory_cannot_be_read(self):
        """清单不可用时，全屋操作也不能通过。"""
        self.registry.planning_context.return_value = {'lamps': {'status': 'failed'}}
        p = self.audio(tool(self.action, dict(self.args, scope='home', room=''), 'h'))
        self.assertFalse(p['tasks'])
        self.assertIn('清单', p['reply'])

    def test_followup_target_needs_separate_confirmation_never_history_consent(self):
        """补充目标后仍要确认，不接受历史对话授权。"""
        history = [{'role': 'user', 'content': '（上一轮语音）'},
                   {'role': 'assistant', 'content': '您要关哪个房间的灯？'}]
        proposal = self.audio(tool(self.action, self.args, 'next'), history=history)
        self.registry.load('lamps').describe = Mock(return_value='正在关闭厨房灯')
        self.assertIn('关闭厨房灯', confirmation_for(proposal, self.registry, '', {}))
        self.assertEqual(self.audio(tool('voice_control', {'words': '取消'}, 'stop'),
                                    history=history, confirming=True).control, '取消')

    def test_previous_window_question_does_not_enable_slot_completion(self):
        """跨唤醒保留回答供问答，禁止沿用上一窗口的操作，误提案仍要确认。"""
        history = [{'role': 'user', 'content': '（上一轮语音）'},
                   {'role': 'assistant', 'content': '您要关哪个房间的灯？'}]
        for active in (True, False):
            with self.subTest(active=active):
                proposal = self.audio(tool(self.action, self.args, 'new'), history=history, allow_followup=active)
                messages = proposal.state.messages
                self.assertEqual(messages[1:3], history)
                self.assertEqual('当前是追问后的回答' in messages[0]['content'], active)
                self.assertTrue(proposal.require_confirmation)

    def test_target_before_unsubmitted_promise_needs_correction(self):
        """即使承诺前带有目标名，也要检查是否真的提交了任务。"""
        history = [{'role': 'user', 'content': '（上一轮语音）'},
                   {'role': 'assistant', 'content': '您想关哪里的灯呢？'}]
        p = self.audio({'content': '好的，餐厅的灯这就给您关掉。'},
                       {'content': '请再说一下要控制哪盏灯？'}, history=history)
        self.assertEqual(p['reply'], '请再说一下要控制哪盏灯？')
        self.assertFalse(p['tasks'])
