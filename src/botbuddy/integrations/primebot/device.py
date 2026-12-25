"""安装器和语音入口共用的机载身份读取。安装前只依赖 Python 标准库。"""
from dataclasses import dataclass
from pathlib import Path

INFO_ROOT = Path('/robot/data/info')


@dataclass(frozen=True)
class Device:
    """记录机型、产品型号及当前板号。"""
    series: str
    sku: str
    soc_index: str


def local_identity(root=None):
    """开发机没有身份目录时允许离线安装，机载身份不完整时停止。"""
    root = INFO_ROOT if root is None else root
    if not root.exists():
        return None
    try:
        values = {name: (root / name).read_text().strip() for name in ('series', 'sku', 'soc_index')}
    except OSError:
        raise RuntimeError('无法读取机器人规范身份。') from None
    if values['series'] not in ('T1', 'Q1') or values['soc_index'] not in ('0', '1') or not values['sku']:
        raise RuntimeError('不支持的机器人型号或控制器身份。')
    return Device(**values)


def detect_device(root=None):
    """语音会话必须能确认本机身份，缺失时给出可直接显示的错误。"""
    from botbuddy.config.storage import SetupError
    try:
        device = local_identity(root)
    except RuntimeError as error:
        raise SetupError(str(error)) from None
    if device is None:
        raise SetupError('无法读取机器人规范身份，请在运控板运行 botbuddy start。')
    return device
