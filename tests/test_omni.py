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
    def test_cantonese_action_promises_still_require_a_real_tool(self):
        from botbuddy.core.planner import claims_action
        for text in ('我已經幫你開咗燈。', '已經播放緊喇。', '我而家幫你閂燈。', '我帮你熄咗盏灯。'):
            self.assertTrue(claims_action(text), text)
        for text in ('你想開邊盞燈？', '我可以幫你熄燈。', '要唔要我依家幫你開燈？', '已经开始介绍。'):
            self.assertFalse(claims_action(text), text)

    def test_single_chat_request_carries_pcm16_wav_and_function_tools(self):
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
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from botbuddy.core.engine import Context, execute
        from botbuddy.core.planner import plan_audio, continue_plan
        from botbuddy.providers.qianwen import voice_models
        from botbuddy.skills.registry import Registry
        def tool(identifier, name, args):
            return {'tool_calls': [{'type': 'function', 'id': identifier, 'function': {
                'name': name, 'arguments': json.dumps(args)}}]}
        def response(message):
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
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from botbuddy.core.planner import plan_audio
        from botbuddy.providers.qianwen import voice_models
        from botbuddy.skills.registry import Registry
        config, _ = voice_models({'api_key': 'fixture', 'api_host': 'dashscope.aliyuncs.com'}, 'yue')
        def control(words):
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
