"""在隔离目录验证 BotBuddy 安装、技能环境和离线恢复。"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from botbuddy.paths import data_directory, environment
from botbuddy.config.storage import SetupError, write_config
from botbuddy.skills.metadata import load_skill_metadata
from botbuddy.skills.runtime import skill_environment
from botbuddy.tools import install, update

ROOT = Path(__file__).resolve().parents[1]


class InstallContractTests(unittest.TestCase):
    """检查框架对安装目录、命令入口和用户配置的约定。"""

    def setUp(self):
        """用临时主目录隔离安装、配置和环境变量。"""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        env = patch.dict(os.environ, {'HOME': str(self.root), 'PATH': os.environ['PATH']}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_home_selection_is_read_only(self):
        """默认目录和显式覆盖都不在读取路径时创建文件。"""
        self.assertEqual(data_directory(), self.root / '.botbuddy')
        self.assertFalse(data_directory().exists())
        with patch.dict(os.environ, BOTBUDDY_HOME='~/robot'):
            self.assertEqual(data_directory(), self.root / 'robot')
            self.assertFalse(data_directory().exists())

    def test_environment_uses_botbuddy_variables_and_defaults(self):
        """运行目录和日志目录支持独立覆盖。"""
        for key in ('HOME', 'RUNTIME', 'LOG_DIR'):
            self.assertEqual(environment(key, 'default'), 'default')
            with patch.dict(os.environ, {'BOTBUDDY_' + key: 'selected'}):
                self.assertEqual(environment(key), 'selected')

    def test_python_entry_point_reports_installed_version(self):
        """核对 Python 入口和框架版本一致。"""
        result = subprocess.run([sys.executable, '-m', 'botbuddy', '--version'],
                                env=dict(os.environ, PYTHONPATH=str(ROOT / 'src')), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        from botbuddy import __version__
        self.assertIn('BotBuddy ' + __version__, result.stdout)

    def test_skill_contract_uses_one_namespace(self):
        """验证技能声明及子进程获得的三个应用路径。"""
        skill = self.root / 'hello'
        (skill / 'cfg').mkdir(parents=True)
        (skill / 'SKILL.md').write_text('---\nname: hello\ndescription: test\n---\n')
        package = skill / 'cfg/pkg.yaml'
        package.write_text('other:\n  mode: exclusive\n')
        self.assertEqual(load_skill_metadata(skill)['mode'], 'task')
        package.write_text('botbuddy:\n  mode: exclusive\n')
        self.assertEqual(load_skill_metadata(skill)['mode'], 'exclusive')
        env = skill_environment(skill, 'hello')
        home = self.root / '.botbuddy'
        self.assertEqual({k: v for k, v in env.items() if k not in os.environ and k != 'PYTHONPATH'}, {
            'BOTBUDDY_HOME': str(home),
            'BOTBUDDY_SKILL_DATA': str(home / 'data/hello'),
            'BOTBUDDY_SKILL_CONFIG': str(home / 'cfg/skills/hello/config.yaml'),
        })

    def test_upgrade_preserves_data_and_updates_only_its_own_shell_block(self):
        """升级时保留原有数据和用户的 shell 设置。"""
        home = self.root / '.botbuddy'
        (home / 'src/botbuddy').mkdir(parents=True)
        (home / 'src/botbuddy/__init__.py').write_text("__version__ = '1.0.0'\n")
        (home / 'main.py').write_text('# installed app\n')
        self.assertEqual(update.installed_version(home), '1.0.0')
        private = {'cfg/config.yaml': {'logging': {'directory': str(self.root / 'logs')}},
                   'cfg/providers.yaml': {'token': 'test-only'},
                   'cfg/skills/hello/config.yaml': {'keep': True}}
        for name, value in private.items():
            write_config(home / name, value)
        for name in ('data/hello/login.json', 'runtime/history.json', 'cfg/skills.yaml'):
            path = home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}\n')
            path.chmod(0o600)
        preserved = {p: p.read_bytes() for folder in ('cfg', 'data', 'runtime')
                     for p in (home / folder).rglob('*') if p.is_file()}
        (self.root / '.bashrc').write_text('export KEEP=yes\n# >>> BotBuddy PATH >>>\nold-path\n# <<< BotBuddy PATH <<<\n')
        with patch.object(install, 'prepare_logs'), patch.object(install, 'prepare_dependencies'):
            launcher = install.install(data_directory())
        self.assertEqual(launcher, home / 'bin/botbuddy')
        self.assertEqual({p.name for p in (home / 'bin').iterdir()}, {'botbuddy', 'env.sh'})
        for path, content in preserved.items():
            self.assertEqual(path.read_bytes(), content, str(path))
        result = subprocess.run([str(launcher), '--version'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        from botbuddy import __version__
        self.assertIn('BotBuddy ' + __version__, result.stdout)
        shell = (self.root / '.bashrc').read_text()
        self.assertIn('export KEEP=yes', shell)
        self.assertNotIn('old-path', shell)
        self.assertEqual(shell.count('# >>> BotBuddy PATH >>>'), 1)

    def test_flat_legacy_provider_config_is_not_shadowed_by_new_defaults(self):
        """防止新默认值遮蔽旧版模型连接配置。"""
        home = self.root / '.botbuddy'
        write_config(home / 'config.yaml', {'voice': {'speech_cache_entries': 7}})
        write_config(home / 'providers.yaml', {'qianwen': {'api_key': 'test-only-old-key'}})
        previous = (home / 'providers.yaml').read_bytes()
        with patch.object(install, 'prepare_logs'), patch.object(install, 'prepare_dependencies'), \
                patch.object(install, 'configure_shell'):
            install.install(home)
        self.assertEqual((home / 'cfg/providers.yaml').read_bytes(), previous)
        self.assertEqual((home / 'cfg/providers.yaml').stat().st_mode & 0o777, 0o600)

    def test_launcher_can_recover_without_importing_source(self):
        """即使项目源码暂不可用，也能通过命令行恢复中断的升级。"""
        home = self.root / 'app'
        self.assertEqual(install.stage_launcher(home, home), ['bin/botbuddy', 'bin/env.sh'])
        journal = home / '.update/transaction.json'
        journal.parent.mkdir()
        journal.write_text('{}')
        (journal.parent / 'runner.py').write_text('print("RECOVERED")\n')
        launcher = home / 'bin/botbuddy'
        blocked = subprocess.run([str(launcher), 'start'], capture_output=True, text=True)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn('update --recover', blocked.stderr)
        recovered = subprocess.run([str(launcher), 'update', '--recover'], capture_output=True, text=True)
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertIn('RECOVERED', recovered.stdout)

    def test_release_requires_matching_project_and_filename_for_all_versions(self):
        """每个版本都要求下载仓库、版本和文件名一致。"""
        from botbuddy.config.compatibility import validate_release, release_url
        for version, repository, filename, valid in (
                ('1.2.1', 'botbuddy', 'botbuddy-1.2.1.rpk', True),
                ('1.3.0', 'botbuddy', 'botbuddy-1.3.0.rpk', True),
                ('1.2.1', 'unexpected', 'botbuddy-1.2.1.rpk', False),
                ('1.2.1', 'botbuddy', 'unrelated-1.2.1.rpk', False),
                ('1.3.0', 'unexpected', 'botbuddy-1.3.0.rpk', False)):
            manifest = {'schema_version': 1, 'version': version, 'skills': {},
                        'framework': {'filename': filename, 'sha256': '0' * 64,
                                      'url': 'https://github.com/huang-kai/' + repository
                                             + '/releases/download/v' + version + '/' + filename}}
            with self.subTest(version=version, repository=repository):
                if valid:
                    self.assertEqual(validate_release(manifest), manifest)
                else:
                    with self.assertRaises(SetupError):
                        validate_release(manifest)
        self.assertEqual(release_url('1.3.0', 'release.json'),
                         'https://github.com/huang-kai/botbuddy/releases/download/v1.3.0/release.json')

    def test_ssh_config_keeps_peer_hosts_and_only_one_managed_entry(self):
        """重复配置只替换自己的段落，不影响其他 Host。"""
        from botbuddy.integrations.primebot.ssh_setup import configure_host, managed_key
        directory = self.root / '.ssh'
        directory.mkdir()
        path = directory / 'config'
        path.write_text('Host example\n')
        host = 'run@10.1.1.100'
        key = managed_key(host)
        self.assertEqual(key.parent, directory / 'botbuddy')
        configure_host(host, key)
        configure_host(host, key)
        self.assertEqual(path.read_text().count(str(key)), 1)
        self.assertIn('Host example', path.read_text())


if __name__ == '__main__':
    unittest.main()
