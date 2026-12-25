"""通过北京地域百炼合成 WAV，独立导出保留合成服务的原始采样率。"""
import argparse
import http.client
import json
import os
from pathlib import Path
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request

from .protocols import tts_protocol, tts_request
from botbuddy.core.timing import measure
from botbuddy.providers.errors import TtsError, TtsNetworkError, is_network_error
from botbuddy.voice.audio_format import MAX_BYTES, validate_wav


# 独立合成也支持输出 24 kHz 的模型，语音缓存和播放器仍只接受 16 kHz。
SYNTHESIS_RATES = (16000, 24000)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """限制合成结果的下载地址。"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """拒绝重定向，避免绕过结果域名检查。"""
        raise TtsError('TTS 请求发生重定向，未继续访问。')


def audio_url(url):
    """核对北京地域结果地址，并强制经 HTTPS 下载。"""
    if not isinstance(url, str):
        raise TtsError('TTS 未返回音频地址。')
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme not in {'http', 'https'} or parts.username or parts.password
            or parts.hostname != 'dashscope-result-bj.oss-cn-beijing.aliyuncs.com'
            or parts.port not in {None, 80, 443}):
        raise TtsError('TTS 音频地址不属于已核对的北京结果域名。')
    return urllib.parse.urlunsplit(parts._replace(scheme='https', netloc=parts.hostname))


def normalize_wav(data):
    # 只修复已观测到的流式 WAV 长度占位头；普通截断文件仍必须校验失败。
    """仅修复已知流式占位长度，再校验实际音频格式。"""
    if (len(data) >= 44 and data[:4] == b'RIFF' and data[8:16] == b'WAVEfmt '
            and data[36:40] == b'data'
            and struct.unpack_from('<I', data, 4)[0] == 0x7fffffbf
            and struct.unpack_from('<I', data, 40)[0] == 0x7fffff9b):
        if len(data) > MAX_BYTES or (len(data) - 44) % 2:
            raise TtsError('TTS 流式 WAV 数据长度异常。')
        header = bytearray(data[:44])
        struct.pack_into('<I', header, 4, len(data) - 8)
        struct.pack_into('<I', header, 40, len(data) - 44)
        data = bytes(header) + data[44:]
    validate_wav(data, rates=SYNTHESIS_RATES)
    return data


def synthesize_wav(text, config=None):
    """根据模型协议请求合成，校验返回的原始 WAV。"""
    if not isinstance(text, str) or not text.strip() or len(text) > 100:
        raise TtsError('首版提示语须为 1 至 100 字。')
    if config is None:
        from botbuddy.config.models import load_model
        config = load_model('tts')
    if config.get('role') != 'tts':
        raise TtsError('请提供选定 TTS 模型的配置。')
    if tts_protocol(config['model']) == 'qwen-ws':
        from . import realtime
        try:
            return normalize_wav(realtime.synthesize(config['api_host'], config['api_key'], config['model'],
                                                     config['voice'], text))
        except realtime.RealtimeNetworkError as error:
            raise TtsNetworkError(str(error)) from None
        except realtime.RealtimeError as error:
            raise TtsError(str(error)) from None
    _, body = tts_request(config['model'], config['voice'], text, config.get('language_hint', 'zh'))
    request = urllib.request.Request(config['endpoint'], data=json.dumps(body).encode(), method='POST',
        headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + config['api_key']})
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with measure('TTS云端请求'):
            with opener.open(request, timeout=30) as response:
                raw = response.read(128 * 1024 + 1)
        if len(raw) > 128 * 1024:
            raise TtsError('TTS 响应超过预期大小。')
        result = json.loads(raw)
        if result.get('code') or result.get('status_code', 200) != 200:
            raise TtsError('TTS 返回失败，请核对模型权限和百炼调用状态。')
        if result['output'].get('finish_reason') != 'stop':
            raise TtsError('TTS 合成尚未完成，未下载或缓存音频。')
        url = audio_url(result['output']['audio']['url'])
        # 下载合成音频时不附带百炼密钥，防止凭据发送到另一个服务。
        with measure('TTS结果下载'):
            with opener.open(urllib.request.Request(url), timeout=30) as response:
                data = response.read(MAX_BYTES + 1)
        return normalize_wav(data)
    except urllib.error.HTTPError as error:
        raise TtsError(f'TTS HTTP {error.code}；请核对北京地域密钥、模型权限和配额。') from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
        if is_network_error(error):
            raise TtsNetworkError('TTS 网络连接失败或超时。') from None
        raise TtsError('TTS 请求失败，请核对服务连接配置。') from None
    except (KeyError, TypeError, ValueError):
        raise TtsError('TTS 返回结构不符合预期。') from None


def main():
    """运行独立合成命令，把结果保存到指定文件。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--text', default='点歌台启动，你想听什么歌？')
    parser.add_argument('--output', type=Path, required=True, help='只保存提示语，不播放或启停 Agent')
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise TtsError('输出文件已存在，未覆盖。')
        data = synthesize_wav(args.text)
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(data)
        print(f'TTS 合成成功：{validate_wav(data, rates=SYNTHESIS_RATES):.2f} 秒；未播放。')
        return 0
    except KeyboardInterrupt:
        print('已取消。', file=sys.stderr)
        return 130
    except Exception as error:
        print(str(error) if isinstance(error, TtsError) else 'TTS 失败：' + type(error).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
