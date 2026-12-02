"""用百炼 WebSocket 处理一段短句。机器人采集/播放仍使用原有的 WAV 接口。"""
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
    pass


class RealtimeNetworkError(RealtimeError):
    pass


def _dialog(socket, receive, session, input_event, fields, result_event, extract, limit):
    def send(kind, **data):
        socket.send(json.dumps(dict(event_id=uuid.uuid4().hex, type=kind, **data)))

    send('session.update', session=session)
    parts = []
    length = 0
    started = False
    while True:
        event = receive()
        kind = event['type']
        if kind == 'session.updated' and not started:
            started = True
            send(input_event + '.append', **fields)
            send(input_event + '.commit')
            send('session.finish')
        elif kind == result_event and started:
            item = extract(event)
            length += len(item)
            if length > limit:
                raise RealtimeError('实时语音结果超过长度限制。')
            parts.append(item)
        elif kind == 'session.finished' and started:
            return parts
        elif kind in ('error', 'conversation.item.input_audio_transcription.failed') or (
                kind == 'response.done' and event.get('response', {}).get('status', 'completed') != 'completed'):
            raise RealtimeError('百炼实时语音请求失败，请检查模型、音色或账号权限。')


def _recognition_task(socket, receive, model, pcm):
    task = uuid.uuid4().hex
    def send(action, **options):
        socket.send(json.dumps({'header': {'action': action, 'task_id': task, 'streaming': 'duplex'},
                                'payload': {'input': {}, **options}}))
    send('run-task', task_group='audio', task='asr', function='recognition', model=model,
         parameters={'format': 'pcm', 'sample_rate': 16000})
    sentences = {}
    started = False
    while True:
        event = receive()
        header = event['header']
        if header.get('task_id') != task:
            raise RealtimeError('实时识别响应任务不匹配。')
        kind = header['event']
        if kind == 'task-started' and not started:
            started = True
            for pos in range(0, len(pcm), 3200):
                socket.send(pcm[pos:pos + 3200])
            send('finish-task')
        elif kind == 'result-generated' and started:
            sentence = event['payload']['output']['sentence']
            final = sentence.get('sentence_end', sentence.get('end_time') is not None)
            if final and not sentence.get('heartbeat'):
                sentences[sentence.get('sentence_id', sentence.get('begin_time'))] = sentence['text']
        elif kind == 'task-finished' and started:
            return ''.join(sentences.values()).strip()
        elif kind == 'task-failed':
            raise RealtimeError('百炼实时识别任务失败，请检查模型和账号权限。')


def _call(host, key, model, path, operation, timeout):
    if (not re.fullmatch(r'(?:dashscope\.aliyuncs\.com|[A-Za-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com)', host)
            or not re.fullmatch(MODEL_ID, model)):
        raise RealtimeError('实时语音服务地址或模型无效。')
    deadline = time.monotonic() + timeout
    try:
        with connect('wss://' + host + path, additional_headers={'Authorization': 'Bearer ' + key},
                     open_timeout=min(timeout, 10), close_timeout=1, max_size=1024 * 1024,
                     compression=None) as socket:
            def receive():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                event = json.loads(socket.recv(timeout=remaining))
                if not isinstance(event, dict):
                    raise ValueError
                return event
            return operation(socket, receive)
    except RealtimeError:
        raise
    except InvalidStatus as error:
        raise RealtimeError(f'实时语音握手 HTTP {error.response.status_code}，请核对账号和业务空间。') from None
    except (OSError, TimeoutError, ConnectionClosed):
        raise RealtimeNetworkError('实时语音连接中断或超时。') from None
    except (InvalidHandshake, KeyError, ValueError, TypeError, AttributeError):
        raise RealtimeError('百炼实时语音响应格式异常。') from None


def recognize_pcm(host, key, model, protocol, wav_bytes, timeout=30):
    with wave.open(io.BytesIO(wav_bytes)) as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
            raise RealtimeError('实时 ASR 需要单声道 16 kHz PCM16 WAV。')
        pcm = wav.readframes(wav.getnframes())
        if len(pcm) != 2 * wav.getnframes() or not 0 < len(pcm) <= 960000:
            raise RealtimeError('实时 ASR 音频长度无效。')
    if protocol == 'inference-ws':
        return _call(host, key, model, '/api-ws/v1/inference',
                     lambda ws, read: _recognition_task(ws, read, model, pcm), timeout)
    path = '/api-ws/v1/realtime?' + urlencode({'model': model})
    session = {'input_audio_format': 'pcm', 'sample_rate': 16000, 'turn_detection': None,
               'input_audio_transcription': {'language': 'zh'}}
    parts = _call(host, key, model, path, lambda ws, read: _dialog(
        ws, read, session, 'input_audio_buffer', {'audio': base64.b64encode(pcm).decode()},
        'conversation.item.input_audio_transcription.completed', lambda e: e['transcript'], 4000), timeout)
    return ''.join(parts).strip()


def synthesize(host, key, model, voice, text, timeout=30):
    path = '/api-ws/v1/realtime?' + urlencode({'model': model})
    session = {'voice': voice, 'mode': 'commit', 'response_format': 'pcm', 'sample_rate': 24000,
               'language_type': 'Chinese'}
    parts = _call(host, key, model, path, lambda ws, read: _dialog(
        ws, read, session, 'input_text_buffer', {'text': text}, 'response.audio.delta',
        lambda e: base64.b64decode(e['delta'], validate=True), 24000 * 2 * 60), timeout)
    pcm = b''.join(parts)
    if not pcm or len(pcm) % 2:
        raise RealtimeError('实时合成没有返回完整的 PCM 音频。')
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        wav.writeframes(pcm)
    return stream.getvalue()
