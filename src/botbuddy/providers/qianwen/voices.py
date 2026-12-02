"""从阿里云官方在线文档实时读取系统音色，不内置音色 ID 列表。"""
from html.parser import HTMLParser
import http.client
import json
import time
import re
import urllib.error
import urllib.request

from botbuddy.config.storage import SetupError
from botbuddy.config.models import ReselectTts
from botbuddy.providers.http import NoRedirect

from .protocols import VOICE_ID


class VoiceDocument(HTMLParser):
    """只读取目标模型标题下表格的 voice 参数，不读取脚本、试听文案或其他模型。"""
    def __init__(self, model):
        super().__init__()
        self.model = model
        self.voices = {}
        self.active = False
        self.heading = None
        self.cell = None
        self.paragraph = None
        self.no_system = False
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        if self.hidden:
            return
        if tag in ('h1', 'h2', 'h3'):
            self.heading = []
            self.active = False
        elif tag == 'td' and self.active:
            self.cell = []
        elif tag == 'p' and self.cell is None:
            self.paragraph = []
        elif tag in ('p', 'br') and self.cell is not None:
            self.cell.append('\n')

    def handle_data(self, data):
        if self.hidden:
            return
        if self.heading is not None:
            self.heading.append(data)
        if self.cell is not None:
            self.cell.append(data)
        if self.paragraph is not None:
            self.paragraph.append(data)

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)
            return
        if self.hidden:
            return
        if tag in ('h1', 'h2', 'h3') and self.heading is not None:
            self.active = ''.join(self.heading).strip() == self.model
            self.heading = None
        elif tag == 'p' and self.paragraph is not None:
            paragraph = ''.join(self.paragraph).strip()
            self.paragraph = None
            if paragraph.startswith('以下音色支持'):
                self.active = self.model in re.findall(r'[A-Za-z0-9][A-Za-z0-9._-]*', paragraph)
            elif '不支持系统音色' in paragraph:
                names = re.findall(r'[A-Za-z0-9][A-Za-z0-9._-]*', paragraph.partition('不支持系统音色')[0])
                self.no_system |= self.model in names
        elif tag == 'td' and self.cell is not None:
            text = ''.join(self.cell)
            self.cell = None
            if not self.active or not re.search(r'voice\s*参数', text):
                return
            match = re.search(r'voice\s*参数\s*[:：]?[ \t]*([A-Za-z0-9._-]+(?: [A-Za-z0-9._-]+)*)'
                              r'(?=\s|[^\x00-\x7f]|$)', text)
            if not match or not re.fullmatch(VOICE_ID, match.group(1)):
                raise SetupError('官方音色文档格式已变化，未使用不完整列表。')
            voice = match.group(1)
            name = re.search(r'(?:音色)?名称\s*[:：]\s*(.*?)\s*(?:本地名称|voice\s*参数)', text, re.S)
            label = name.group(1).strip() if name else voice
            if not label or len(label) > 100 or not label.isprintable():
                label = voice
            self.voices.setdefault(voice, label)
        elif tag in ('p', 'br') and self.cell is not None:
            self.cell.append('\n')


def parse_voices(document, model):
    if document.lstrip().startswith('#'):
        # 官方 Markdown 使用标题和 HTML 表格，忽略代码示例及 Markdown 转义。
        document = re.sub(r'(?ms)^[ \t]*```[^\n]*\n.*?^[ \t]*```[^\n]*$', '', document)
        document = document.replace('**', '').replace(r'\_', '_').replace('`', '')
        document = re.sub(r'(?m)^(#{1,3})[ \t]+(.+)$',
                          lambda line: '<h{0}>{1}</h{0}>'.format(len(line[1]), line[2]), document)
        document = re.sub(r'(?m)^[ \t]*((?:以下音色支持[^\n]*|[^<\n]*不支持系统音色[^\n]*))$',
                          r'<p>\1</p>', document)
    parser = VoiceDocument(model)
    parser.feed(document)
    parser.close()
    if not parser.voices and not parser.no_system:
        raise SetupError('官方在线文档未找到该模型的系统音色，或页面格式已变化。')
    return parser.voices


def list_voices(model):
    # 公开文档不需要凭据；不向文档站点发送 API Key，不执行页面脚本。
    if model.startswith('cosyvoice-'):
        source = 'cosyvoice-voice-list'
    elif model.startswith('qwen-audio-'):
        source = 'qwen-audio-tts-voice-list'
    else:
        source = 'qwen-tts-voice-list'
    url = 'https://help.aliyun.com/zh/model-studio/' + source
    opener = urllib.request.build_opener(NoRedirect)
    deadline = time.monotonic() + 15
    for suffix in ('.md', ''):
        request = urllib.request.Request(url + suffix, headers={'User-Agent': 'BotBuddy'})
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            with opener.open(request, timeout=min(10, remaining)) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise SetupError('官方音色文档超过读取上限。')
            return parse_voices(raw.decode('utf-8'), model)
        except SetupError:
            if not suffix:
                raise
        except urllib.error.HTTPError as error:
            if suffix and error.code in (404, 410):
                continue
            raise SetupError(f'官方音色文档请求失败（HTTP {error.code}）。') from None
        except (OSError, ValueError, http.client.HTTPException):
            raise SetupError('无法获取官方在线音色列表，请检查网络后重试。') from None


def account_voices(model, settings):
    from . import build_config
    connection = build_config('llm', '', settings)
    opener = urllib.request.build_opener(NoRedirect)
    url = 'https://' + connection['api_host'] + '/api/v1/services/audio/tts/customization'
    headers = {'Authorization': 'Bearer ' + connection['api_key'], 'Content-Type': 'application/json'}
    found, seen = {}, set()
    deadline = time.monotonic() + 25
    try:
        for page in range(100):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            size = 10
            body = {'model': 'voice-enrollment', 'input': {'action': 'list_voice', 'page_index': page, 'page_size': size}}
            request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
            with opener.open(request, timeout=min(8, remaining)) as response:
                raw = response.read(256 * 1024 + 1)
            if len(raw) > 256 * 1024:
                raise ValueError
            records = json.loads(raw)['output']['voice_list']
            if not isinstance(records, list) or len(records) > size:
                raise ValueError
            for row in records:
                voice = row['voice_id']
                if not isinstance(voice, str) or not re.fullmatch(VOICE_ID, voice) or voice in seen:
                    raise ValueError
                seen.add(voice)
                if row['target_model'] == model and row['status'] == 'OK':
                    found[voice] = voice
            if len(records) < size:
                return found
    except urllib.error.HTTPError as error:
        raise SetupError(f'账号音色查询失败（HTTP {error.code}），请核对业务空间和音色读取权限。') from None
    except (OSError, KeyError, TypeError, ValueError, http.client.HTTPException):
        raise SetupError('账号音色列表无法完整读取，请重试。') from None
    raise SetupError('账号音色分页未完成，请重试。')


def configure_voice(ui, model, current='', settings=None):
    if not isinstance(current, str) or not re.fullmatch(VOICE_ID, current):
        current = ''
    can_list_account = settings is not None and model.startswith(('cosyvoice-', 'qwen-audio-'))
    account = False
    system_empty = False
    ui.info('正在获取可用音色…')
    while True:
        try:
            voices = account_voices(model, settings) if account else list_voices(model)
        except SetupError as error:
            ui.info(str(error))
            choices = ['重新获取', '手动填写音色 ID', '返回修改模型']
            if can_list_account and not account:
                choices.append('查看我的复刻 / 设计音色')
            selected = ui.choose('音色列表获取失败', choices)
            if selected == 0:
                continue
            if selected == 2:
                raise ReselectTts('请重新选择 TTS 模型。') from None
            if selected == 3:
                account = True
                continue
            break
        if not voices and not account and can_list_account:
            system_empty = True
            account = True
            continue
        ids = list(voices)
        labels = [name if name == voice else name + '（' + voice + '）' for voice, name in voices.items()]
        if account and not ids:
            ui.info('当前账号没有适用于该模型的就绪音色。')
        if current and current not in voices and not account:
            ui.info('上次音色未在本次列表中；如需继续使用，请手动确认其 ID 和模型兼容性。')
        if can_list_account and not account:
            labels.append('查看我的复刻 / 设计音色')
        if account and not system_empty:
            labels.append('返回系统音色')
        if system_empty and account:
            labels.append('返回选择 TTS 模型')
        selected = ui.choose('账号音色' if account else 'TTS 音色', labels + ['手动填写音色 ID（含复刻/设计音色）'],
                             default=ids.index(current) if current in ids else 0)
        if selected < len(ids):
            return ids[selected]
        if selected == len(labels):
            break
        if system_empty and account:
            raise ReselectTts('请重新选择 TTS 模型。')
        account = not account
    while True:
        voice = ui.ask('当前模型的音色 ID', current)
        if isinstance(voice, str) and re.fullmatch(VOICE_ID, voice):
            return voice
        ui.info('音色 ID 格式无效，请按服务提供的完整名称填写（最长 200 字符）。')
