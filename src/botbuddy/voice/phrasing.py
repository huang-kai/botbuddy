"""按自然停顿切分宿主播报文本，每段符合本地 TTS 的长度限制。"""
import re

MAX_CHARS = 100
# 先匹配数值、时间和英文词，再把紧随的标点算进同一个词，避免单独播一个句号。
TOKENS = re.compile(
    r'(?P<word>\s+|(?=然后|但是|因为|所以|如果|或者|另外|同时|不过))'
    r'|(?:\d+(?:[.,:]\d+)*(?:[ \t]?(?:[a-zA-Z]+|°[CF]|℃|%|公里|千米|厘米|毫米|米|'
    r'千克|公斤|千瓦时|摄氏度|分钟|小时))?'
    r"|[a-zA-Z][a-zA-Z0-9]*(?:[.'-][a-zA-Z0-9]+)*|.)"
    r'(?:(?P<sentence>[。！？.!?؟…\n]+[”’」』）)\]】"\']*)|(?P<clause>[，、；：,;:،؛]+))?'
)


def _cut(text):
    """同级取靠后的停顿，连续标点和句末引号随前一句播出。"""
    ends = {}
    fallback = MAX_CHARS
    for match in TOKENS.finditer(text):
        if match.start() >= MAX_CHARS:
            break
        if match.end() > MAX_CHARS:
            # 当前词跨过上限时整词移到下一段。单个词本身过长才硬切。
            if match.start():
                fallback = match.start()
            elif match.lastgroup:
                fallback -= 1  # 超长单词末尾的标点至少跟一个字符。
            break
        if match.lastgroup:
            ends[match.lastgroup] = match.end()
    return ends.get('sentence') or ends.get('clause') or ends.get('word') or fallback


def speech_parts(text):
    """短句尽量合并，超过上限时优先在最近的句末停顿。"""
    parts = []
    text = text.strip()
    while len(text) > MAX_CHARS:
        cut = _cut(text)
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return parts
