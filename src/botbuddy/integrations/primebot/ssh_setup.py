"""安装用 SSH 连接与专用公钥配置；仅用标准库，密码交给 ssh 终端读取。"""
from contextlib import contextmanager
import fcntl
import json
import os
import pwd
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile

BRAIN_HOST = 'run@10.1.1.101'
MOTION_HOST = 'run@10.1.1.100'
INFO_ROOT = Path('/robot/data/info')
IDENTITY_CODE = """import json
from pathlib import Path
root = Path('/robot/data/info')
print(json.dumps({name: (root / name).read_text().strip()
                  for name in ('series', 'sku', 'soc_index')}))
"""


def local_identity():
    """读取机型和板号，非机器人环境返回空值。"""
    if not INFO_ROOT.exists():
        return None
    try:
        identity = {name: (INFO_ROOT / name).read_text().strip() for name in ('series', 'sku', 'soc_index')}
    except OSError:
        raise RuntimeError('无法读取机器人身份，安装尚未开始。') from None
    if identity['series'] not in ('T1', 'Q1') or identity['soc_index'] not in ('0', '1') or not identity['sku']:
        raise RuntimeError('不支持的机器人身份，安装尚未开始。')
    return identity


def ssh_base():
    """设置安装连接的超时和保活选项，禁用代理与端口转发。"""
    return ['ssh', '-o', 'ConnectTimeout=8', '-o', 'ServerAliveInterval=5',
            '-o', 'ServerAliveCountMax=2', '-o', 'ForwardAgent=no',
            '-o', 'ClearAllForwardings=yes']


def prepare_ssh_directory():
    """准备当前用户的 SSH 目录，拒绝沿符号链接修改权限。"""
    directory = Path.home() / '.ssh'
    if directory.is_symlink():
        raise RuntimeError('SSH 目录是符号链接，请先检查其权限；未修改链接目标。')
    directory.mkdir(exist_ok=True, mode=0o700)
    if not os.access(directory, os.W_OK):
        print('需要管理员权限准备当前用户的 SSH 目录；保留已有密钥和授权文件。', file=sys.stderr, flush=True)
        try:
            # 部分原厂镜像的 ~/.ssh 属于 root；只调整目录本身，不递归修改文件。
            subprocess.run(['sudo', 'install', '-d', '-m', '700', '-o', str(os.getuid()),
                            '-g', str(os.getgid()), str(directory)], check=True, timeout=60)
        except (subprocess.SubprocessError, OSError):
            raise RuntimeError('SSH 目录不可写，请由管理员准备：' + str(directory)) from None
        if not os.access(directory, os.W_OK):
            raise RuntimeError('SSH 目录不可写，请由管理员准备：' + str(directory))
    return directory


@contextmanager
def ssh_session(host, label, options=()):
    """在安装期间复用一次认证，退出时关闭本次建立的连接。"""
    prepare_ssh_directory()
    # 短路径适配 Unix socket 长度限制；只关闭本次安装创建的连接。
    with tempfile.TemporaryDirectory(prefix='pb-ssh-', dir='/tmp') as directory:
        base = [*ssh_base(), *options, '-S', str(Path(directory) / 'master')]
        try:
            subprocess.run([*base, '-o', 'StrictHostKeyChecking=accept-new', '-o', 'BatchMode=no',
                            '-o', 'ControlMaster=yes', '-o', 'ControlPersist=600', '-Nf', host],
                           check=True, timeout=120)
            subprocess.run([*base, '-O', 'check', host], check=True, timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            yield [*base, '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes']
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise RuntimeError(label + '连接或操作失败，请检查 SSH 提示后重新运行；不会改为在另一块板安装。') from None
        finally:
            try:
                subprocess.run([*base, '-O', 'exit', host], timeout=10,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                pass


def remote_identity(ssh, host, expected):
    """核对目标板返回的机型和板号，匹配后才允许配置。"""
    result = subprocess.run([*ssh, '-T', host, 'python3 -c ' + shlex.quote(IDENTITY_CODE)],
                            capture_output=True, text=True, check=True, timeout=20)
    try:
        identity = json.loads(result.stdout)
        if any(identity.get(name) != value for name, value in expected.items()):
            raise ValueError
    except (ValueError, AttributeError):
        raise RuntimeError('目标板身份与预期不符，未安装或配置密钥。') from None
    return identity


def passwordless(host, options=()):
    """通过独立的非交互连接检查免密登录是否生效。"""
    result = subprocess.run([*ssh_base(), '-S', 'none', '-o', 'BatchMode=yes',
                             *options, '-o', 'StrictHostKeyChecking=yes', '-T', host, 'true'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    return result.returncode == 0


def configure_host(host, key):
    """为独立技能也提供相同密钥；保留其他 Host、Match 和用户设置。"""
    address = host.split('@', 1)[1]
    directory = Path.home() / '.ssh'
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / 'config'
    if path.is_symlink():
        path = path.resolve()
    original = path.read_text() if path.exists() else ''
    start, end = '# >>> BotBuddy ' + host + ' >>>', '# <<< BotBuddy ' + host + ' <<<'
    original = re.sub(re.escape(start) + r'.*?' + re.escape(end) + r'\n?', '', original, flags=re.S)
    quoted = str(key).replace('\\', '\\\\').replace('"', '\\"')
    block = (f'{start}\nHost {address}\n    IdentityFile "{quoted}"\n'
             f'Host *\n{end}\n')
    # 放在文件开头并恢复 Host *，不会让原文件的全局选项落入专用 Host。
    content = block + original
    if not path.exists() or path.read_text() != content:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(content)
        try:
            temporary.chmod(0o600)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def add_peer_key(public, peer):
    """校验对端公钥并按连接来源限制授权范围。"""
    parts = public.split()
    if len(parts) < 2 or parts[0] != 'ssh-ed25519' or not re.fullmatch(r'[A-Za-z0-9+/]+=*', parts[1]):
        raise ValueError('跨板连接返回的 SSH 公钥无效。')
    options = 'from="' + peer.split('@')[1] + '",restrict' if peer else 'restrict'
    if peer == MOTION_HOST:
        options += ',pty'
    directory = prepare_ssh_directory()
    path = directory / 'authorized_keys'
    # 部分镜像的授权文件可读但属于 root。在已获准写入的用户目录中复制原内容。
    if path.is_symlink() or (path.exists() and not stat.S_ISREG(path.stat().st_mode)):
        raise RuntimeError('SSH 授权文件不是普通文件。')
    if path.exists() and not os.access(path, os.W_OK):
        with path.open('rb') as original:
            fcntl.flock(original, fcntl.LOCK_EX)
            if os.path.samestat(os.fstat(original.fileno()), path.stat()):
                with tempfile.NamedTemporaryFile(dir=directory, delete=False) as owned:
                    temporary = Path(owned.name)
                    try:
                        owned.write(original.read())
                        owned.flush()
                        os.fsync(owned.fileno())
                        temporary.replace(path)
                    finally:
                        temporary.unlink(missing_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+') as output:
        fcntl.flock(output, fcntl.LOCK_EX)
        original = output.read()
        for line in original.splitlines():
            if line.lstrip().startswith('#'):
                continue
            try:
                fields = shlex.split(line)
            except ValueError:
                continue
            if any(fields[i:i+2] == parts[:2] for i in (0, 1)):
                return
        if original and not original.endswith('\n'):
            output.write('\n')
        output.write(options + ' ' + ' '.join(parts[:2]) + ' botbuddy\n')
        output.flush()
        os.fsync(output.fileno())


def authorize_key(ssh, host, public):
    """通过已认证的连接把语音访问公钥写到运控板。"""
    code = Path(__file__).read_text()
    subprocess.run([*ssh, '-T', host, shlex.join(['python3', '-c', code, 'authorize-voice'])],
                   input=public, text=True, check=True, timeout=20)


def setup_voice_ssh(host, identity, info):
    """核对运控板身份，按需配置并验证语音连接。"""
    if passwordless(host):
        remote_identity([*ssh_base(), '-S', 'none', '-o', 'BatchMode=yes',
                         '-o', 'StrictHostKeyChecking=yes'], host,
                        {'series': identity['series'], 'soc_index': '0'})
        info('✓ 已验证到运控板的免密连接。')
        return
    key = managed_key(host)
    info('正在配置运控板语音连接；如有提示，请输入运控板登录密码。密码不会保存。')
    with ssh_session(host, '运控板', ['-i', str(key)] if key.exists() else []) as ssh:
        remote_identity(ssh, host, {'series': identity['series'], 'soc_index': '0'})
        authorize_key(ssh, host, public_key(key))
    verify_key(host, key)
    info('✓ 运控板语音连接已配置；日常启动无需输入密码。')


def managed_key(host):
    """为当前目标选择 BotBuddy 专用密钥目录，拒绝链接和残缺密钥对。"""
    directory = prepare_ssh_directory() / 'botbuddy'
    if directory.is_symlink():
        raise RuntimeError('专用 SSH 密钥目录不能是符号链接。')
    directory.mkdir(exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    key = directory / ('id_ed25519_' + host.replace('@', '_'))
    public_path = Path(str(key) + '.pub')
    if key.is_symlink() or public_path.is_symlink():
        raise RuntimeError('专用 SSH 密钥路径不能是符号链接。')
    if public_path.exists() and not key.exists():
        raise RuntimeError('专用 SSH 私钥缺失，已保留原公钥；请检查 ' + str(directory) + ' 后重试。')
    return key


def public_key(key):
    """按需生成专用密钥对，只返回导出的公钥。"""
    if not key.exists():
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'botbuddy',
                        '-f', str(key)], stdin=subprocess.DEVNULL, check=True, timeout=15)
    key.chmod(0o600)
    result = subprocess.run(['ssh-keygen', '-y', '-P', '', '-f', str(key)],
                            capture_output=True, text=True, check=True, timeout=15)
    return result.stdout.strip()


def verify_key(host, key, options=()):
    """先单独验证专用密钥，再验证写入 SSH 配置后的默认连接。"""
    if not passwordless(host, ['-i', str(key), '-o', 'IdentitiesOnly=yes', *options]):
        raise RuntimeError('跨板专用密钥验证失败，请检查 SSH 连接。')
    configure_host(host, key)
    if not passwordless(host):
        raise RuntimeError('跨板 SSH 配置验证失败，请检查已有 SSH 设置。')


def brain_pair_key():
    """在算力板授权运控板公钥，按需返回反向连接的公钥。"""
    incoming = sys.stdin.read().strip()
    if incoming:
        add_peer_key(incoming, MOTION_HOST)
    if passwordless(MOTION_HOST):
        return ''
    return public_key(managed_key(MOTION_HOST))


def remote_pair_step(ssh, remote, step, public=''):
    """在算力板执行配对或验证步骤并返回输出。"""
    module = str(Path(remote) / 'src/botbuddy/integrations/primebot/ssh_setup.py')
    command = shlex.join(['python3', module, step])
    result = subprocess.run([*ssh, '-T', BRAIN_HOST, command], input=public, text=True,
                            stdout=subprocess.PIPE, check=True, timeout=90)
    return result.stdout.strip()


def pair_boards(ssh, remote):
    """为 run 用户补齐缺失的板间免密连接并分别验证。"""
    if pwd.getpwuid(os.getuid()).pw_name != 'run':
        return
    forward_key = None if passwordless(BRAIN_HOST) else managed_key(BRAIN_HOST)
    reverse = remote_pair_step(ssh, remote, 'pair', public_key(forward_key) if forward_key else '')
    if forward_key:
        verify_key(BRAIN_HOST, forward_key)
    if reverse:
        add_peer_key(reverse, BRAIN_HOST)
        remote_pair_step(ssh, remote, 'verify')


if __name__ == '__main__':
    if sys.argv[1:] == ['authorize-voice']:
        add_peer_key(sys.stdin.read(), None)
        raise SystemExit(0)
    identity = local_identity()
    source = os.environ.get('SSH_CONNECTION', '').split()
    if not identity or identity['soc_index'] != '1' or source[:1] != ['10.1.1.100']:
        raise SystemExit('板间安装连接来源不匹配。')
    if sys.argv[1:] == ['pair']:
        print(brain_pair_key())
    elif sys.argv[1:] == ['verify']:
        verify_key(MOTION_HOST, managed_key(MOTION_HOST), ['-o', 'StrictHostKeyChecking=accept-new'])
    else:
        raise SystemExit(2)
