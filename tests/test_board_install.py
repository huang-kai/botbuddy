"""本板安装和按需配置跨板语音连接；全部使用本地夹具，不连接机器人。"""
from contextlib import nullcontext, redirect_stdout
import io
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from botbuddy.cli import onboarding
from botbuddy.config.storage import SetupError
from botbuddy.integrations.primebot import ssh_setup
from botbuddy.integrations.primebot.robot_audio import ssh_options
from botbuddy.tools import install

ROOT = Path(__file__).resolve().parents[1]
MOTION_HOST = 'run@10.1.1.100'


class BoardTests(unittest.TestCase):
    def test_first_install_always_uses_current_board_without_network_probe(self):
        """四种机型与板号组合都只安装到本机并运行本地向导。"""
        for series in ('T1', 'Q1'):
            for soc in ('0', '1'):
                with self.subTest(series=series, soc=soc), tempfile.TemporaryDirectory() as temp:
                    home = Path(temp) / 'buddy'
                    launcher = home / 'bin/botbuddy'
                    for name, value in dict(series=series, sku='test', soc_index=soc).items():
                        (Path(temp) / name).write_text(value)
                    with patch.object(sys, 'argv', ['install.py', '--home', str(home)]), \
                            patch.object(ssh_setup, 'INFO_ROOT', Path(temp)), \
                            patch('socket.create_connection', side_effect=AssertionError('不能探测其他板卡')), \
                            patch.object(install, 'install', return_value=launcher) as local, \
                            patch.object(subprocess, 'call', return_value=0) as wizard, \
                            redirect_stdout(io.StringIO()):
                        self.assertEqual(install.main(), 0)
                    local.assert_called_once_with(home)
                    wizard.assert_called_once_with([str(launcher), 'onboard'])

    def test_invalid_robot_identity_is_not_treated_as_development_machine(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ssh_setup, 'INFO_ROOT', Path(temp)):
            with self.assertRaises(RuntimeError):
                ssh_setup.local_identity()
            for name, value in dict(series='Q1', sku='test', soc_index='1').items():
                (Path(temp) / name).write_text(value)
            self.assertEqual(ssh_setup.local_identity()['soc_index'], '1')
            (Path(temp) / 'soc_index').write_text('2')
            with self.assertRaises(RuntimeError):
                ssh_setup.local_identity()

    def test_install_without_env_result_does_not_load_an_old_launcher(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            old = home / '.botbuddy/bin'
            old.mkdir(parents=True)
            (old / 'env.sh').write_text('export OLD_MOTION_BOARD_ENV=1\n')
            fake = home / 'python'
            fake.write_text('#!/bin/sh\nexit 0\n')
            fake.chmod(0o700)
            env = dict(os.environ, HOME=temp, BOTBUDDY_HOME=str(old.parent), ASSISTANT_PYTHON=str(fake))
            env.pop('OLD_MOTION_BOARD_ENV', None)
            result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c',
                                     'source "$1/scripts/install.sh" && test -z "${OLD_MOTION_BOARD_ENV:-}"',
                                     'test', str(ROOT)], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_installer_loads_before_third_party_dependencies_are_installed(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); '
                'from botbuddy.tools import install; from botbuddy.integrations.primebot import ssh_setup; assert "yaml" not in sys.modules')
        result = subprocess.run([sys.executable, '-S', '-c', code, str(ROOT / 'src')], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class SSHSetupTests(unittest.TestCase):
    def test_writable_ssh_directory_keeps_existing_permissions_and_files(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(Path, 'home', return_value=Path(temp)), \
                patch.object(ssh_setup.subprocess, 'run') as run:
            directory = Path(temp) / '.ssh'
            directory.mkdir(mode=0o755)
            keys = directory / 'authorized_keys'
            keys.write_text('existing user key\n')
            self.assertEqual(ssh_setup.prepare_ssh_directory(), directory)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o755)
            self.assertEqual(keys.read_text(), 'existing user key\n')
        run.assert_not_called()

    def test_unwritable_ssh_directory_repairs_only_directory(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(Path, 'home', return_value=Path(temp)), \
                patch('os.access', side_effect=[False, True]), \
                patch.object(ssh_setup.subprocess, 'run') as run, redirect_stdout(io.StringIO()):
            directory = Path(temp) / '.ssh'
            directory.mkdir()
            keys = directory / 'authorized_keys'
            keys.write_text('existing user key\n')
            self.assertEqual(ssh_setup.prepare_ssh_directory(), directory)
            run.assert_called_once_with(
                ['sudo', 'install', '-d', '-m', '700', '-o', str(os.getuid()),
                 '-g', str(os.getgid()), str(directory)], check=True, timeout=60)
            self.assertEqual(keys.read_text(), 'existing user key\n')

    def test_failed_ssh_permission_repair_stops_with_clear_error(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(Path, 'home', return_value=Path(temp)), \
                patch('os.access', return_value=False), \
                patch.object(ssh_setup.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'sudo')), \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, 'SSH 目录不可写'):
                ssh_setup.prepare_ssh_directory()

    def test_ssh_directory_symlink_never_gets_privileged_permission_changes(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(Path, 'home', return_value=Path(temp)), \
                patch.object(ssh_setup.subprocess, 'run') as run:
            target = Path(temp) / 'other'
            target.mkdir()
            (Path(temp) / '.ssh').symlink_to(target)
            with self.assertRaisesRegex(RuntimeError, '符号链接'):
                ssh_setup.prepare_ssh_directory()
        run.assert_not_called()

    def test_failed_master_is_checked_and_closed_without_password_capture(self):
        with patch.object(ssh_setup, 'prepare_ssh_directory'), \
                patch.object(ssh_setup.subprocess, 'run', side_effect=[
                subprocess.CompletedProcess([], 0), subprocess.CalledProcessError(255, 'ssh'),
                subprocess.CompletedProcess([], 0)]) as run:
            with self.assertRaisesRegex(RuntimeError, '运控板连接或操作失败'):
                with ssh_setup.ssh_session(MOTION_HOST, '运控板'):
                    self.fail('failed master must not be used')
        self.assertIn('StrictHostKeyChecking=accept-new', run.call_args_list[0].args[0])
        self.assertNotIn('input', run.call_args_list[0].kwargs)
        self.assertIn('check', run.call_args_list[1].args[0])
        self.assertIn('exit', run.call_args_list[2].args[0])

    def test_passwordless_probe_cannot_reuse_a_password_master(self):
        with patch.object(ssh_setup.subprocess, 'run', return_value=subprocess.CompletedProcess([], 255)) as run:
            self.assertFalse(ssh_setup.passwordless(MOTION_HOST))
        args = run.call_args.args[0]
        self.assertEqual(args[args.index('-S') + 1], 'none')
        self.assertIn('BatchMode=yes', args)
        self.assertIn('StrictHostKeyChecking=yes', args)

    def test_existing_authentication_reused_without_generating_key(self):
        with patch.object(ssh_setup, 'passwordless', return_value=True), \
                patch.object(ssh_setup, 'remote_identity') as identity, \
                patch.object(ssh_setup, 'ssh_session') as session, \
                patch.object(ssh_setup, 'configure_host') as config:
            ssh_setup.setup_voice_ssh(MOTION_HOST, {'series': 'T1'}, Mock())
        identity.assert_called_once()
        session.assert_not_called()
        config.assert_not_called()

    def test_host_config_is_idempotent_preserves_user_settings_and_scopes_key(self):
        with tempfile.TemporaryDirectory(prefix='pb config ') as temp, patch.object(Path, 'home', return_value=Path(temp)):
            directory = Path(temp) / '.ssh'
            directory.mkdir()
            target = Path(temp) / 'my-config'
            original = 'ServerAliveInterval 17\nHost example.org\n    User test-user\n'
            target.write_text(original)
            (directory / 'config').symlink_to(target)
            key = directory / 'botbuddy' / 'id_ed25519'
            ssh_setup.configure_host(MOTION_HOST, key)
            first = target.read_text()
            ssh_setup.configure_host(MOTION_HOST, key)
            self.assertEqual(target.read_text(), first)
            self.assertIn(original, first)
            self.assertTrue((directory / 'config').is_symlink())
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            for host, should_match in [('10.1.1.100', True), ('example.org', False)]:
                result = subprocess.run(['ssh', '-G', '-F', str(target), host], capture_output=True, text=True, check=True)
                self.assertEqual(str(key) in result.stdout, should_match)
                self.assertIn('serveraliveinterval 17', result.stdout)

    def test_public_key_registration_preserves_existing_entries_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / '.ssh'
            directory.mkdir()
            path = directory / 'authorized_keys'
            original = '# Existing user keys\nssh-ed25519 AAAATESTOTHER keep-user'
            path.write_text(original)
            actual_run = subprocess.run
            def run(args, **kwargs):
                command = shlex.split(args[-1])
                return actual_run([sys.executable, *command[1:]], env=dict(os.environ, HOME=temp), **kwargs)
            with patch.object(ssh_setup.subprocess, 'run', side_effect=run):
                for _ in range(2):
                    ssh_setup.authorize_key(['ssh'], MOTION_HOST, 'ssh-ed25519 AAAATESTKEY test')
            self.assertEqual(path.read_text(), original + '\nrestrict ssh-ed25519 AAAATESTKEY botbuddy\n')
            # 注释提到相同公钥不能误判为已有授权。
            path.write_text('# ssh-ed25519 AAAATESTKEY comment only\n')
            with patch.object(ssh_setup.subprocess, 'run', side_effect=run):
                ssh_setup.authorize_key(['ssh'], MOTION_HOST, 'ssh-ed25519 AAAATESTKEY')
            self.assertIn('\nrestrict ssh-ed25519 AAAATESTKEY botbuddy\n', path.read_text())

    def test_managed_key_is_reused_and_verified_without_master_before_configuration(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(Path, 'home', return_value=Path(temp)), \
                patch.object(ssh_setup, 'passwordless', side_effect=[False, True, True, False, True, True]) as probe, \
                patch.object(ssh_setup, 'ssh_session', side_effect=lambda *a: nullcontext(['ssh'])), \
                patch.object(ssh_setup, 'remote_identity'), \
                patch.object(ssh_setup, 'authorize_key') as authorize, \
                patch.object(ssh_setup, 'configure_host') as config:
            # 使用真实 ssh-keygen，但只生成临时测试密钥，不接触用户密钥。
            ssh_setup.setup_voice_ssh(MOTION_HOST, {'series': 'T1'}, Mock())
            key = Path(temp) / '.ssh/botbuddy/id_ed25519_run_10.1.1.100'
            first = key.read_bytes()
            ssh_setup.setup_voice_ssh(MOTION_HOST, {'series': 'T1'}, Mock())
            self.assertEqual(key.read_bytes(), first)
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            self.assertEqual(authorize.call_count, 2)
            self.assertEqual(config.call_count, 2)
            self.assertIn('IdentitiesOnly=yes', probe.call_args_list[1].args[1])

    def test_failed_key_verification_does_not_rewrite_ssh_config(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(Path, 'home', return_value=Path(temp)), \
                patch.object(ssh_setup, 'passwordless', side_effect=[False, False]), \
                patch.object(ssh_setup, 'ssh_session', return_value=nullcontext(['ssh'])), \
                patch.object(ssh_setup, 'remote_identity'), \
                patch.object(ssh_setup, 'authorize_key'), \
                patch.object(ssh_setup, 'configure_host') as config:
            with self.assertRaisesRegex(RuntimeError, '专用密钥验证失败'):
                ssh_setup.setup_voice_ssh(MOTION_HOST, {'series': 'Q1'}, Mock())
            self.assertTrue(list((Path(temp) / '.ssh/botbuddy').glob('id_ed25519_*')))
        config.assert_not_called()

    def test_runtime_uses_default_host_records_but_preserves_legacy_records(self):
        with tempfile.TemporaryDirectory() as temp:
            runtime = Path(temp)
            self.assertFalse(any('UserKnownHostsFile' in value for value in ssh_options(runtime)))
            (runtime / 'known_hosts').write_text('legacy record')
            self.assertIn('UserKnownHostsFile=' + str(runtime / 'known_hosts'), ssh_options(runtime))


class RobotOnboardingTests(unittest.TestCase):
    def test_single_board_skips_ssh_and_defers_gate_check_to_start(self):
        ui = Mock()
        with patch.object(ssh_setup, 'local_identity', return_value={'series': 'Q1', 'soc_index': '0'}), \
                patch('botbuddy.integrations.primebot.device.audio_host', return_value='local'), \
                patch.object(ssh_setup, 'setup_voice_ssh') as setup:
            onboarding.configure_robot(ui)
        setup.assert_not_called()
        self.assertIn('语音门控', ui.info.call_args.args[0])

    def test_connection_failure_stops_before_model_and_skill_configuration(self):
        with patch.object(onboarding, 'configure_robot', side_effect=SetupError('运控板连接失败')), \
                patch.object(onboarding, 'configure_voice_models') as models, \
                patch.object(onboarding, 'bundled_skills') as skills:
            with self.assertRaises(SetupError):
                onboarding.onboard(Mock())
        models.assert_not_called()
        skills.assert_not_called()

    def test_timeout_has_resume_instruction_without_dumping_command(self):
        with patch.object(ssh_setup, 'local_identity', return_value={'series': 'T1', 'soc_index': '1'}), \
                patch('botbuddy.integrations.primebot.device.audio_host', return_value=MOTION_HOST), \
                patch.object(ssh_setup, 'setup_voice_ssh',
                             side_effect=subprocess.TimeoutExpired(['ssh', 'do-not-display-command'], 20)):
            with self.assertRaises(SetupError) as error:
                onboarding.configure_robot(Mock())
        self.assertIn('botbuddy onboard', str(error.exception))
        self.assertNotIn('do-not-display-command', str(error.exception))

    def test_dual_board_configures_ssh_before_gate_notice(self):
        ui = Mock()
        with patch.object(ssh_setup, 'local_identity', return_value={'series': 'Q1', 'soc_index': '1'}), \
                patch('botbuddy.integrations.primebot.device.audio_host', return_value=MOTION_HOST), \
                patch.object(ssh_setup, 'setup_voice_ssh') as setup:
            onboarding.configure_robot(ui)
        setup.assert_called_once_with(MOTION_HOST, {'series': 'Q1', 'soc_index': '1'}, ui.info)
        self.assertIn('语音门控', ui.info.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
