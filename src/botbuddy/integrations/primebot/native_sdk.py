"""为本机独立启动入口加载原厂标准 SDK。"""
import importlib.util
import os
from pathlib import Path
import shlex
import sys

PREFIX = Path('/robot/software/interface/aimdk_msgs')


def environment_script():
    """定位随包安装的本机环境脚本。"""
    for parent in Path(__file__).resolve().parents:
        script = parent / 'scripts/robot_env.sh'
        if script.is_file():
            return script
    raise RuntimeError('缺少随包标准 SDK 环境脚本。')


def bootstrap():
    """校验消息包来源，必要时先载入 SDK 再重启本进程。"""
    if not Path('/robot/data/info/series').is_file():
        return
    if os.environ.get('PRIMEBOT_STANDARD_SDK') == str(PREFIX):
        spec = importlib.util.find_spec('aimdk_msgs')
        if spec and spec.origin and Path(spec.origin).resolve().is_relative_to(PREFIX.resolve()):
            return
        raise SystemExit('aimdk_msgs 来源与机载标准 SDK 不符，拒绝启动。')
    # 动态链接器在进程启动时读取 LD_LIBRARY_PATH；不能只改当前 Python 的 sys.path。
    command = 'source ' + shlex.quote(str(environment_script())) + ' || exit $?; exec ' + shlex.join([sys.executable, *sys.argv])
    os.execv('/bin/bash', ['bash', '-c', command])
