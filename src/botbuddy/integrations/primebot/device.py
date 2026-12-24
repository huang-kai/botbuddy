"""规范身份识别与语音服务主机选择；SoC 仅决定传输，不限制功能。"""
from dataclasses import dataclass
import os
from pathlib import Path
import re

from botbuddy.config.storage import SetupError


@dataclass(frozen=True)
class Device:
    """记录机型、产品型号和当前板号，供启动检查和音频路由使用。"""
    series: str
    sku: str
    soc_index: str


def detect_device(root=Path('/robot/data/info')):
    """按机载身份文件识别 T1 或 Q1，缺失或不匹配时停止启动。"""
    try:
        values = {name: (root / name).read_text().strip() for name in ('series', 'sku', 'soc_index')}
    except OSError:
        raise SetupError('无法读取机器人规范身份，请在目标机器的 ROS 运行环境启动。') from None
    if values['series'] not in ('T1', 'Q1') or values['soc_index'] not in ('0', '1') or not values['sku']:
        raise SetupError('不支持的机器人型号或控制器身份，未默认使用 T1。')
    return Device(**values)


def audio_host():
    """优先读取显式音频主机，否则按板号选择本机或运控板。"""
    value = os.environ.get('PRIMEBOT_AUDIO_HOST')
    if value is None:
        value = 'local' if detect_device().soc_index == '0' else 'run@10.1.1.100'
    if value != 'local' and not re.fullmatch(r'[A-Za-z0-9_.-]+@[A-Za-z0-9][A-Za-z0-9.-]*', value):
        raise SetupError('PRIMEBOT_AUDIO_HOST 须为 local 或 user@host。')
    return value


def host_command(runtime, command, *, ros=False):
    """为本机或跨板音频任务生成命令参数，按需加载标准 SDK 环境。"""
    if ros:
        from .native_sdk import shell_environment
        command = shell_environment() + 'if [ "$?" -ne 0 ]; then exit 1; fi; ' + command
    if audio_host() == 'local':
        return ['bash', '-c', command]
    from .robot_audio import ssh_options
    return ['ssh', '-T', *ssh_options(runtime), audio_host(), command]
