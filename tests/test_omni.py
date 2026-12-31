"""验证实际发送的百炼 HTTP 请求，不需要密钥或设备。"""
import base64
import io
import json
import unittest
import wave
from unittest.mock import patch

from botbuddy.providers.qianwen import build_config
from botbuddy.providers.qianwen.llm import audio_message, chat


class OmniTests(unittest.TestCase):
    """用模拟 HTTP 应答验证 Omni 语音、文字和工具之间的消息约定。"""
    def test_plain_reply_omits_tools_and_json_mode(self):
        """纯口头回复不发送工具或强制 JSON 格式。"""
        config = build_config('llm', 'qwen3.8-omni-flash',
                              {'api_key': 'fixture', 'api_host': 'dashscope.aliyuncs.com'})
        with patch('urllib.request.build_opener') as opener:
            http = opener.return_value.open
            http.return_value = io.BytesIO(b'{"choices":[{"finish_reason":"stop","message":{"content":"OK"}}]}')
            self.assertEqual(chat([{'role': 'user', 'content': 'test'}], [], config)['content'], 'OK')
        body = json.loads(http.call_args.args[0].data)
        self.assertTrue({'response_format', 'tools', 'parallel_tool_calls'}.isdisjoint(body))

    def test_audio_exposes_required_arguments_without_host_command_templates(self):
        """模型只能看到必需的参数信息，不能获得宿主命令模板。"""
        from botbuddy.core.planner import plan_audio
        from test_voice import VoiceRegistry
        registry = VoiceRegistry()
        action = registry.skills['yeelight']['actions']['set_power']
        action['confirmation'] = ['preview', '{request_text}']
        call = {'type': 'function', 'id': 'read', 'function': {'name': 'read_skill_file',
                'arguments': json.dumps(dict(skill='yeelight', path='SKILL.md'))}}
        with patch('botbuddy.core.planner.chat', side_effect=[{'tool_calls': [call]}, {'content': '?'}]) as chat:
            plan_audio(b'ab' * 4000, registry, {'dialect': '粤语'})
        self.assertIn('actions', chat.call_args.args[0][0]['content'])
        self.assertIn('必填', chat.call_args.args[0][0]['content'])
        result = json.loads(chat.call_args.args[0][-1]['content'])['actions']['set_power']
        self.assertNotIn('confirmation', result)
        self.assertEqual(result['required'], ['power', 'scope', 'room', 'device'])
        self.assertIn('confirmation', action)

    def test_lang_guides_audio_and_keeps_control_protocol(self):
        """语言只影响理解和输出，会话控制选项保持不变。"""
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from botbuddy.core.planner import plan_audio
        from botbuddy.providers.qianwen import voice_models
        from botbuddy.skills.registry import Registry
        with TemporaryDirectory() as root, patch('urllib.request.build_opener') as opener:
            registry = Registry(Path(root))
            self.addCleanup(registry.close)
            http = opener.return_value.open
            for lang, name, confirm in [('yue', '粤语', '確認'), ('ar', '阿拉伯语', 'أؤكد'),
                                         ('bg', '保加利亚语', 'Потвърждавам')]:
                config, _ = voice_models({'api_key': 'fixture', 'api_host': 'dashscope.aliyuncs.com'}, lang)
                http.return_value = io.BytesIO(b'{"choices":[{"finish_reason":"stop","message":{"content":"?"}}]}')
                plan_audio(b'ab' * 4000, registry, config)
                body = json.loads(http.call_args.args[0].data)
                system, audio = body['messages']
                self.assertIn('优先按' + name, system['content'])
                self.assertIn('混说', system['content'])
                self.assertIn('否定', system['content'])
                self.assertIn('自然的' + name, system['content'])
                self.assertNotIn('没听清就简短追问', system['content'])
                self.assertIn('背景人声', system['content'])
                self.assertIn('回声', system['content'])
                self.assertNotIn('read_skill_file', system['content'])
                self.assertNotIn('execute_tasks', system['content'])
                self.assertEqual([t['function']['name'] for t in body['tools']], ['voice_control'])
                self.assertEqual(audio['content'][0]['type'], 'input_audio')
                words = body['tools'][-1]['function']['parameters']['properties']['words']['enum']
                self.assertNotIn('确认', words)
                self.assertIn('无有效语音', words)
                self.assertNotIn('未听清', words)
                http.return_value = io.BytesIO(b'{"choices":[{"finish_reason":"stop","message":{"content":"OK"}}]}')
                with self.assertRaises(ValueError):
                    plan_audio(b'ab' * 4000, registry, config, confirming=True)
                pending = json.loads(http.call_args.args[0].data)
                self.assertEqual([t['function']['name'] for t in pending['tools']], ['voice_control'])
                choices = pending['tools'][0]['function']['parameters']['properties']['words']['enum']
                self.assertTrue({'无有效语音', '确认', '取消'} <= set(choices))
                self.assertNotIn('未听清', choices)
                self.assertIn(confirm, pending['messages'][0]['content'])
                self.assertNotIn('可发现技能', pending['messages'][0]['content'])
            self.assertEqual(http.call_count, 6)

    def test_unclear_audio_does_not_submit_or_confirm_a_task(self):
        """普通收音和待确认都只交还控制结果，不能因历史或工具附言而播报、执行。"""
        from botbuddy.core.planner import plan_audio
        from test_voice import VoiceRegistry
        history = [{'role': 'assistant', 'content': '要打开餐桌灯吗？'}]
        for confirming in (False, True):
            call = {'type': 'function', 'id': 'ctl', 'function': {
                'name': 'voice_control', 'arguments': json.dumps({'words': '无有效语音'})}}
            with self.subTest(confirming=confirming), patch(
                    'botbuddy.core.planner.chat', return_value={'tool_calls': [call], 'content': '请再说一次。'}) as chat:
                result = plan_audio(b'ab' * 4000, VoiceRegistry(), {'dialect': '普通话', 'language': 'zh'},
                                    history, confirming=confirming)
                self.assertEqual(result.control, '无有效语音')
                self.assertEqual(result, {'reply': '', 'tasks': []})
                chat.assert_called_once()
                messages, tools, _ = chat.call_args.args
                self.assertIn('听不清', tools[-1]['function']['description'])
                self.assertIn('听不清', messages[0]['content'])
                self.assertEqual(messages[1:-1], [] if confirming else history)
    def test_quiet_audio_preserves_clear_answers_and_missing_argument_questions(self):
        """轻声仍可直接回答或追问缺少的参数，谈论听力的普通回复也原样保留。"""
        from botbuddy.core.planner import plan_audio
        from test_voice import QUIET_PCM, VoiceRegistry
        for reply in ('十七。', '要关哪个房间的灯？', '“未听清”指没有听清楚声音。'):
            with patch('botbuddy.core.planner.chat', return_value={'content': reply}) as chat:
                result = plan_audio(QUIET_PCM, VoiceRegistry(), {'dialect': '普通话'})
                self.assertEqual(result, {'reply': reply, 'tasks': []})
                self.assertFalse(result.control)
                chat.assert_called_once()

    def test_cantonese_action_promises_still_require_a_real_tool(self):
        """粤语口头承诺也必须有对应的任务提交。"""
        from botbuddy.core.planner import claims_action
        for text in ('我已經幫你開咗燈。', '已經播放緊喇。', '我而家幫你閂燈。', '我帮你熄咗盏灯。',
                     '我幫你搵 Adele 嘅歌嚟播。', '我幫你播首歌。'):
            self.assertTrue(claims_action(text), text)
        for text in ('你想開邊盞燈？', '我可以幫你熄燈。', '要唔要我依家幫你開燈？', '已经开始介绍。'):
            self.assertFalse(claims_action(text), text)

    def test_missing_skill_keeps_language_and_history_without_old_tool_instructions(self):
        """回传失败原因时保留原问题、上下文和交互语言，取消要求调用技能的指令。"""
        from botbuddy.core.planner import plan_audio
        from test_voice import VoiceRegistry
        history = [{'role': 'assistant', 'content': 'どの都市ですか？'}]
        call = {'type': 'function', 'id': 'ctx', 'function': {
            'name': 'get_skill_context', 'arguments': json.dumps({'skill': 'weather'})}}
        with patch('botbuddy.core.planner.chat', side_effect=[
                {'tool_calls': [call]}, {'content': '今の天気は確認できません。'}]) as chat:
            result = plan_audio(b'ab' * 4000, VoiceRegistry(), {'dialect': '日语', 'language': 'ja'}, history)
        self.assertEqual(result, {'reply': '今の天気は確認できません。', 'tasks': []})
        messages, tools, _ = chat.call_args.args
        self.assertEqual(tools, [])
        self.assertIn('日语', messages[0]['content'])
        self.assertNotIn('execute_tasks', messages[0]['content'])
        self.assertNotIn('没听清就简短追问', messages[0]['content'])
        self.assertEqual(messages[1], history[0])
        self.assertEqual(messages[2], chat.call_args_list[0].args[0][2])
        self.assertEqual(messages[-1]['tool_call_id'], 'ctx')

    def test_new_request_during_confirmation_cannot_approve_the_old_plan(self):
        """确认期间提出新要求时不能放行上一项操作。"""
        from botbuddy.core.planner import plan_audio
        from test_voice import VoiceRegistry
        call = {'type': 'function', 'id': 'ctl', 'function': {'name': 'voice_control',
                'arguments': json.dumps({'words': '新请求'})}}
        with patch('botbuddy.core.planner.chat', side_effect=[{'tool_calls': [call]}, {'content': '好'}]) as chat:
            proposal = plan_audio(b'ab' * 4000, VoiceRegistry(), {'dialect': '普通话'}, confirming=True)
        self.assertFalse(proposal.control)
        self.assertFalse(proposal['tasks'])
        first, second = chat.call_args_list
        self.assertEqual(first.args[0][-1], second.args[0][-1])
        self.assertNotIn('确认', second.args[1][-1]['function']['parameters']['properties']['words']['enum'])
        call['function']['name'] = 'read_skill_file'
        with patch('botbuddy.core.planner.chat', return_value={'tool_calls': [call]}):
            with self.assertRaisesRegex(ValueError, '确认阶段'):
                plan_audio(b'ab' * 4000, VoiceRegistry(), {'dialect': '普通话'}, confirming=True)

    def test_single_chat_request_carries_pcm16_wav_and_function_tools(self):
        """解开实际请求中的 WAV，验证原始样本和工具同时送达。"""
        config = build_config('llm', 'qwen3.8-omni-flash',
                              {'api_key': 'fixture', 'api_host': 'dashscope.aliyuncs.com'})
        pcm = b'\x12\x34' * 4800
        tools = [{'type': 'function', 'function': {'name': 'read_skill_file'}}]
        response = {'choices': [{'finish_reason': 'stop', 'message': {'content': '你好'}}]}
        with patch('urllib.request.build_opener') as opener:
            http = opener.return_value.open
            http.return_value = io.BytesIO(json.dumps(response).encode())
            self.assertEqual(chat([audio_message(pcm)], tools, config)['content'], '你好')
        self.assertEqual(http.call_count, 1)
        request = http.call_args.args[0]
        self.assertTrue(request.full_url.endswith('/compatible-mode/v1/chat/completions'))
        body = json.loads(request.data)
        self.assertEqual(body['model'], 'qwen3.8-omni-flash')
        self.assertEqual(body['tools'], tools)
        self.assertEqual(body['reasoning_effort'], 'none')
        audio = body['messages'][0]['content'][0]['input_audio']
        self.assertEqual(audio['format'], 'wav')
        prefix, data = audio['data'].split(',', 1)
        self.assertEqual(prefix, 'data:audio/wav;base64')
        with wave.open(io.BytesIO(base64.b64decode(data)), 'rb') as wav:
            self.assertEqual(wav.getparams()[:3], (1, 2, 16000))
            self.assertEqual(wav.readframes(4800), pcm)

    def test_voice_decision_reads_same_skill_and_returns_results_to_same_call(self):
        """执行结果按原技能调用编号回传，避免串到其他工具。"""
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from botbuddy.core.engine import Context, execute
        from botbuddy.core.planner import plan_audio, continue_plan
        from botbuddy.providers.qianwen import voice_models
        from botbuddy.skills.registry import Registry
        def tool(identifier, name, args):
            """组装带唯一调用编号的模拟工具请求。"""
            return {'tool_calls': [{'type': 'function', 'id': identifier, 'function': {
                'name': name, 'arguments': json.dumps(args)}}]}
        def response(message):
            """包装成模型正常结束的 HTTP 响应。"""
            reason = 'tool_calls' if 'tool_calls' in message else 'stop'
            return io.BytesIO(json.dumps({'choices': [{'finish_reason': reason, 'message': message}]}).encode())
        config, _ = voice_models({'api_key': 'fixture', 'api_host': 'dashscope.aliyuncs.com'}, 'yue')
        task = dict(id='a', skill='hello', action='script', args={'path': 'hello.py', 'arguments': []}, after=[])
        with TemporaryDirectory() as temp, patch.dict('os.environ', BOTBUDDY_HOME=temp), \
                patch('urllib.request.build_opener') as opener:
            root = Path(temp) / 'hello'
            root.mkdir()
            (root / 'SKILL.md').write_text('---\nname: hello\ndescription: 问候\n---\n测试技能正文')
            (root / 'hello.py').write_text('print("hi")')
            registry = Registry(Path(temp))
            self.addCleanup(registry.close)
            http = opener.return_value.open
            http.side_effect = [
                response(tool('read', 'read_skill_file', dict(skill='hello', path='SKILL.md'))),
                response(tool('run', 'execute_tasks', {'tasks': [task]})),
                response({'content': '搞掂喇。'}),
            ]
            context = Context(runtime=Path(temp), simulate=True)
            proposal = plan_audio(b'ab' * 4000, registry, config, context=context)
            self.assertEqual(proposal['tasks'], [task])
            results = execute(proposal, registry, context, announce=lambda message: None)
            self.assertEqual(results['a']['status'], 'success')
            result = continue_plan(proposal, results, registry)
            self.assertEqual(result['reply'], '搞掂喇。')
            first, second, third = [json.loads(c.args[0].data)['messages'] for c in http.call_args_list]
            self.assertEqual(first[-1]['content'][0]['type'], 'input_audio')
            self.assertIn('粤语', first[0]['content'])
            self.assertNotIn('测试技能正文', first[0]['content'])
            self.assertIn('测试技能正文', second[-1]['content'])
            self.assertEqual(third[-1]['tool_call_id'], 'run')
            self.assertEqual(json.loads(third[-1]['content']), results)

    def test_control_can_only_confirm_a_pending_plan_on_a_fresh_audio_turn(self):
        """只有本轮独立录音才能给待确认计划授权。"""
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from botbuddy.core.planner import plan_audio
        from botbuddy.providers.qianwen import voice_models
        from botbuddy.skills.registry import Registry
        config, _ = voice_models({'api_key': 'fixture', 'api_host': 'dashscope.aliyuncs.com'}, 'yue')
        def control(words):
            """模拟模型返回指定的会话控制指令。"""
            message = {'tool_calls': [{'type': 'function', 'id': 'ctl', 'function': {
                'name': 'voice_control', 'arguments': json.dumps({'words': words})}}]}
            return io.BytesIO(json.dumps({'choices': [{'finish_reason': 'tool_calls', 'message': message}]}).encode())
        with TemporaryDirectory() as root, patch('urllib.request.build_opener') as opener:
            registry = Registry(Path(root))
            self.addCleanup(registry.close)
            http = opener.return_value.open
            http.side_effect = [control('确认'), control('确认或取消'), control('确认'), control('取消'), control('退出助手')]
            with self.assertRaises(ValueError):
                plan_audio(b'ab' * 4000, registry, config)
            with self.assertRaises(ValueError):
                plan_audio(b'ab' * 4000, registry, config, confirming=True)
            for words in ('确认', '取消', '退出助手'):
                choice = plan_audio(b'ab' * 4000, registry, config, confirming=True)
                self.assertEqual(choice.control, words)
                self.assertEqual(choice['tasks'], [])
            self.assertEqual(http.call_count, 5)
