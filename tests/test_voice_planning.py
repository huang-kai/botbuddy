"""语音规划只读选中的技能，同一句话内复用连接。"""
import http.client
import io
import json
import unittest
import urllib.error
from unittest.mock import Mock, patch

from botbuddy.config.storage import SetupError
from botbuddy.core.engine import CleanupUnconfirmed
from botbuddy.core.planner import plan, plan_audio
from botbuddy.providers.errors import ProviderNetworkError
from botbuddy.providers.qianwen import voice_models
from test_agent_loop import tool
from test_voice import VoiceRegistry


def read_skill():
    """构造读取测试技能正文的工具调用。"""
    return tool('read_skill_file', {'skill': 'yeelight', 'path': 'SKILL.md'}, 'read')


class VoicePlanningTests(unittest.TestCase):
    """验证语音规划中的按需读取、清单时效和异常处理。"""
    def setUp(self):
        """准备可读技能、模拟上下文和本轮音频。"""
        self.registry = VoiceRegistry()
        self.config = {'dialect': '普通话'}
        self.registry.skills['yeelight']['adapter'] = {'context': ['main.py', 'context']}
        self.registry.read_file = Mock(side_effect=lambda name, path: (
            dict(instructions='[宿主调用](references/buddy.md)', actions=self.registry.skills[name]['actions'])
            if path == 'SKILL.md' else dict(content='真实房间优先')))
        self.registry.planning_context = Mock(return_value={'yeelight': {'rooms': ['厨房']}})

    def test_selected_skill_supplies_reference_and_fresh_context_before_submission(self):
        """选中的技能一次返回公开参考和本次只读清单。"""
        task = dict(id='a', skill='yeelight', action='set_power', after=[],
                    args=dict(scope='room', power=True, room='厨房', device=''))
        snapshots = {'yeelight': {'rooms': ['旧房间']}}
        replies = [read_skill(), tool('execute_tasks', {'tasks': [task]}, 'run')]
        with patch('botbuddy.core.planner.chat', side_effect=replies) as chat:
            result = plan_audio(b'ab' * 4000, self.registry, self.config, skill_context=snapshots)
        self.assertEqual(result['tasks'], [task])
        self.assertEqual(result.state.calls, 2)
        self.assertEqual([m.args for m in self.registry.read_file.call_args_list],
                         [('yeelight', 'SKILL.md'), ('yeelight', 'references/buddy.md')])
        self.registry.planning_context.assert_called_once_with(result.state.context, 'yeelight')
        messages = chat.call_args.args[0]
        self.assertNotIn('真实房间优先', messages[0]['content'])
        body = json.loads(messages[3]['content'])
        self.assertEqual(body['references/buddy.md'], '真实房间优先')
        self.assertEqual(body['context'], {'rooms': ['厨房']})
        self.assertEqual(snapshots, {'yeelight': body['context']})
        self.registry.load('yeelight').run.assert_not_called()

    def test_no_automatic_query_for_text_or_confirmation_or_undeclared_context(self):
        """文本、确认和未声明上下文的技能不自动查清单。"""
        with patch('botbuddy.core.planner.chat', side_effect=[
                read_skill(), {'content': '?'}, tool('voice_control', {'words': '取消'}, 'cancel'),
                read_skill(), {'content': '?'}]):
            plan('开厨房灯', self.registry)
            plan_audio(b'ab' * 4000, self.registry, self.config, confirming=True)
            del self.registry.skills['yeelight']['adapter']
            plan_audio(b'ab' * 4000, self.registry, self.config)
        self.registry.planning_context.assert_not_called()
        self.assertEqual(self.registry.read_file.call_count, 3)

    def test_each_turn_gets_its_own_context_and_explicit_refresh_still_works(self):
        """每句使用新的上下文，也允许模型主动刷新。"""
        self.registry.read_file.side_effect = None
        self.registry.read_file.return_value = dict(instructions='[其他](references/other.md)', actions={})
        self.registry.planning_context.side_effect = [
            {'yeelight': {'rooms': [room]}} for room in ('厨房', '客厅', '阳台')]
        snapshots = {}
        refresh = tool('get_skill_context', {'skill': 'yeelight'}, 'refresh')
        with patch('botbuddy.core.planner.chat', side_effect=[
                read_skill(), {'content': '?'}, read_skill(), refresh, {'content': '?'}]):
            first = plan_audio(b'ab' * 4000, self.registry, self.config, skill_context=snapshots)
            second = plan_audio(b'ab' * 4000, self.registry, self.config, skill_context=snapshots)
        self.assertEqual(self.registry.read_file.call_count, 2)
        self.assertEqual(json.loads(first.state.messages[3]['content'])['context']['rooms'], ['厨房'])
        self.assertEqual(json.loads(second.state.messages[3]['content'])['context']['rooms'], ['客厅'])
        self.assertEqual(snapshots['yeelight']['rooms'], ['阳台'])

    def test_duplicate_read_does_not_repeat_query_or_use_previous_turn_on_empty_result(self):
        """重复读取不重复查清单，空结果不沿用前一句的数据。"""
        self.registry.planning_context.return_value = {}
        snapshots = {'yeelight': {'rooms': ['旧房间']}}
        again = tool('read_skill_file', {'skill': 'yeelight', 'path': 'SKILL.md'}, 'again')
        with patch('botbuddy.core.planner.chat', side_effect=[read_skill(), again, {'content': '?'}]):
            result = plan_audio(b'ab' * 4000, self.registry, self.config, skill_context=snapshots)
        self.registry.planning_context.assert_called_once()
        self.assertEqual(snapshots, {})
        self.assertNotIn('旧房间', str(result.state.messages))

    def test_missing_optional_file_does_not_bypass_context_failure_or_cleanup(self):
        """缺少参考文件不应吞掉上下文或资源清理错误。"""
        doc = dict(instructions='[说明](references/buddy.md)', actions={})
        self.registry.read_file.side_effect = [doc, SetupError('文件缺失'), doc, SetupError('文件缺失')]
        self.registry.planning_context.side_effect = [{'yeelight': {'status': 'unavailable'}}, CleanupUnconfirmed()]
        with patch('botbuddy.core.planner.chat', side_effect=[read_skill(), {'content': '?'}, read_skill()]):
            first = plan_audio(b'ab' * 4000, self.registry, self.config)
            self.assertEqual(first.state.snapshots['yeelight']['status'], 'unavailable')
            with self.assertRaises(CleanupUnconfirmed):
                plan_audio(b'ab' * 4000, self.registry, self.config)


class PlanningConnectionTests(unittest.TestCase):
    """用模拟连接核对一次语音规划内的请求复用及关闭。"""
    def setUp(self):
        """隔离网络，记录连接过程供后续断言。"""
        self.config, _ = voice_models({'api_key': 'fixture', 'api_host': 'dashscope.aliyuncs.com'}, 'yue')
        self.registry = VoiceRegistry()
        self.sockets = []
        self.responses = []

        def connect(connection):
            """给每次连接提供独立的模拟套接字。"""
            connection.sock = Mock()
            connection.sock.makefile.side_effect = lambda *args: self.responses.pop(0)
            self.sockets.append(connection.sock)

        for p in (patch('urllib.request.getproxies', return_value={}),
                  patch.object(http.client.HTTPSConnection, 'connect', connect)):
            p.start()
            self.addCleanup(p.stop)

    def response(self, message, extra=b'', status=b'200 OK'):
        """构造带指定状态和长度的模拟 HTTP 响应。"""
        finish = 'tool_calls' if 'tool_calls' in message else 'stop'
        data = json.dumps({'choices': [dict(message=message, finish_reason=finish)]}).encode()
        self.responses.append(io.BytesIO(b'HTTP/1.1 ' + status + b'\r\n' + extra +
                                        b'Content-Length: %d\r\n\r\n' % len(data) + data))

    def audio(self):
        """触发一次使用模拟响应的语音规划。"""
        return plan_audio(b'ab' * 4000, self.registry, self.config)

    def test_same_socket_only_for_one_utterance(self):
        """同一句内可以复用连接，新的一句使用新连接。"""
        for _ in range(2):
            self.response(read_skill())
            self.response({'content': '?'})
            self.assertEqual(self.audio()['reply'], '?')
            self.sockets[-1].close.assert_called_once()
        self.assertEqual(len(self.sockets), 2)

    def test_peer_close_establishes_new_connection(self):
        """服务端关闭连接时下一轮重新连接。"""
        self.response(read_skill(), b'Connection: close\r\n')
        self.response({'content': 'OK'})
        self.assertEqual(self.audio()['reply'], 'OK')
        self.assertEqual(len(self.sockets), 2)

    def test_truncated_and_oversized_responses_close_the_socket(self):
        """截断或过大的响应不能留下可复用连接。"""
        self.responses.append(io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: 40\r\n\r\n{}'))
        with self.assertRaises(ProviderNetworkError):
            self.audio()
        self.sockets[0].close.assert_called()
        self.response({'content': 'x' * 65537})
        with self.assertRaisesRegex(ValueError, '过大'):
            self.audio()
        self.sockets[1].close.assert_called()

    def test_https_proxy_stays_with_standard_handler(self):
        """HTTPS 代理请求继续使用标准处理器。"""
        with patch('urllib.request.getproxies', return_value={'https': 'http://proxy.invalid:8080'}), \
                patch('urllib.request.proxy_bypass', return_value=False), \
                patch('urllib.request.HTTPSHandler.https_open', side_effect=TimeoutError) as proxy:
            with self.assertRaises(ProviderNetworkError):
                self.audio()
        self.assertEqual(proxy.call_args.args[0].host, 'proxy.invalid:8080')
        self.assertFalse(self.sockets)

    def test_no_replay_on_failure_and_never_follow_redirects(self):
        """传输失败不重发请求，也不跟随重定向。"""
        self.response(read_skill())
        self.responses.append(io.BytesIO())
        with self.assertRaises(ProviderNetworkError):
            self.audio()
        self.assertEqual(len(self.sockets), 1)
        self.sockets[0].close.assert_called()
        self.response({}, b'Location: https://example.invalid/\r\n', b'302 Found')
        with self.assertRaisesRegex(ValueError, '重定向'):
            self.audio()
        self.response({}, status=b'403 Forbidden')
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.audio()
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(len(self.sockets), 3)
