"""为安装器和运行时解析 BotBuddy 的环境变量及数据目录，仅依赖标准库。"""
import os
from pathlib import Path


def environment(name, default=None):
    """读取指定的 BOTBUDDY 环境变量，未设置时使用调用方的默认值。"""
    return os.environ.get('BOTBUDDY_' + name, default)


def data_directory():
    """优先使用 BOTBUDDY_HOME，默认将应用数据放在用户主目录下。"""
    return Path(environment('HOME', '~/.botbuddy')).expanduser().resolve()
