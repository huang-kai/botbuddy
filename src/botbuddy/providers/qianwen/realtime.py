"""通过百炼 WebSocket 提交待播报文本，合并音频分片并生成完整的 WAV。"""
import base64
import io
import json
import re
import time
import uuid
import wave
from urllib.parse import urlencode

from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.sync.client import connect

from .protocols import MODEL_ID


class RealtimeError(ValueError):
    """实时合成会话失败或返回数据无效。"""


class RealtimeNetworkError(RealtimeError):
    """实时合成期间的网络连接中断。"""


def _dialog(socket, receive, voice, text):
    """提交一句文本，只接受会话启动后的音频，限制最长一分钟。"""
    def send(kind, **data):
        """给每个客户端事件分配独立编号。"""
        socket.send(json.dumps(dict(event_id=uuid.uuid4().hex, type=kind, **data)))

    send('session.update', session={'voice': voice, 'mode': 'commit', 'response_format': 'pcm',
                                    'sample_rate': 24000, 'language_type': 'Chinese'})
    parts = []
    length = 0
    started = False
    while True:
        event = receive()
        kind = event['type']
        if kind == 'session.updated' and not started:
            started = True
            send('input_text_buffer.append', text=text)
            send('input_text_buffer.commit')
            send('session.finish')
        elif kind == 'response.audio.delta' and started:
            item = base64.b64decode(event['delta'], validate=True)
            length += len(item)
            if length > 24000 * 2 * 60:
                raise RealtimeError('实时语音结果超过长度限制。')
            parts.append(item)
        elif kind == 'session.finished' and started:
            return parts
        elif kind == 'error' or (
                kind == 'response.done' and event.get('response', {}).get('status', 'completed') != 'completed'):
            raise RealtimeError('百炼实时语音请求失败，请检查模型、音色或账号权限。')


def _call(host, key, model, voice, text, timeout):
    """限制端点、消息大小及整轮等待时间，将传输异常转换成合成错误。"""
    if (not re.fullmatch(r'(?:dashscope\.aliyuncs\.com|[A-Za-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com)', host)
            or not re.fullmatch(MODEL_ID, model)):
        raise RealtimeError('实时语音服务地址或模型无效。')
    path = '/api-ws/v1/realtime?' + urlencode({'model': model})
    deadline = time.monotonic() + timeout
    try:
        with connect('wss://' + host + path, additional_headers={'Authorization': 'Bearer ' + key},
                     open_timeout=min(timeout, 10), close_timeout=1, max_size=1024 * 1024,
                     compression=None) as socket:
            def receive():
                """按本轮剩余时间接收并校验一个服务端事件。"""
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                event = json.loads(socket.recv(timeout=remaining))
                if not isinstance(event, dict):
                    raise ValueError
                return event
            return _dialog(socket, receive, voice, text)
    except RealtimeError:
        raise
    except InvalidStatus as error:
        raise RealtimeError(f'实时语音握手 HTTP {error.response.status_code}，请核对账号和业务空间。') from None
    except (OSError, TimeoutError, ConnectionClosed):
        raise RealtimeNetworkError('实时语音连接中断或超时。') from None
    except (InvalidHandshake, KeyError, ValueError, TypeError, AttributeError):
        raise RealtimeError('百炼实时语音响应格式异常。') from None


def synthesize(host, key, model, voice, text, timeout=30):
    """将完整的单声道 PCM16 合成结果封装为 24 kHz WAV。"""
    pcm = b''.join(_call(host, key, model, voice, text, timeout))
    if not pcm or len(pcm) % 2:
        raise RealtimeError('实时合成没有返回完整的 PCM 音频。')
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        wav.writeframes(pcm)
    return stream.getvalue()
