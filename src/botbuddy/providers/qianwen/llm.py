"""千问文本、WAV 与工具调用协议。"""
import base64
import http.client
import json
import urllib.error
import urllib.request
from botbuddy.providers.errors import ProviderNetworkError, is_network_error
from botbuddy.providers.http import open_model_request
from botbuddy.voice.audio_format import wav_16k

OMNI_MODEL = 'qwen3.8-omni-flash'


def audio_message(pcm):
    """把原厂 PCM 封装为内联 WAV 消息，模型直接接收声音。"""
    data = base64.b64encode(wav_16k(pcm)).decode('ascii')
    return {'role': 'user', 'content': [{'type': 'input_audio', 'input_audio': {
        'data': 'data:audio/wav;base64,' + data, 'format': 'wav'}}]}


def request_message(messages, config, tools=None):
    """按模型和工具模式提交请求，拒绝超大、截断或未结束的响应。"""
    body = {'model': config['model'], 'messages': messages, 'stream': False,
            'temperature': 0, 'max_tokens': 2000}
    if config['model'] == OMNI_MODEL:
        body['reasoning_effort'] = 'none'
    else:
        body['enable_thinking'] = False
    if tools is None:
        body['response_format'] = {'type': 'json_object'}
    elif tools:
        body.update(tools=tools, parallel_tool_calls=False)
    request = urllib.request.Request(config['endpoint'], method='POST',
        data=json.dumps(body).encode(), headers={'Content-Type': 'application/json',
        'Authorization': 'Bearer ' + config['api_key']})
    try:
        with open_model_request(request) as response:
            raw = response.read(65537)
            if len(raw) <= 65536 and isinstance(response, http.client.HTTPResponse) and response.length:
                raise http.client.IncompleteRead(raw, response.length)
    except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
        if is_network_error(error):
            raise ProviderNetworkError('LLM 网络连接失败或超时。') from None
        raise
    if len(raw) > 65536:
        raise ValueError('计划响应过大')
    choice = json.loads(raw)['choices'][0]
    if choice['finish_reason'] not in ('stop', 'tool_calls'):
        raise ValueError('计划响应不完整')
    message = choice['message']
    result = {'role': 'assistant', 'content': message.get('content') or ''}
    if message.get('tool_calls'):
        result['tool_calls'] = message['tool_calls']
    return result


def complete(messages, config):
    """读取只含 JSON 的模型答复，拒绝额外工具调用。"""
    message = request_message(messages, config)
    if message.get('tool_calls'):
        raise ValueError('模型连接检查不应请求工具调用。')
    return json.loads(message['content'])


def chat(messages, tools, config):
    """保留工具调用的编号和参数，交给规划器判断下一步。"""
    return request_message(messages, config, tools)
