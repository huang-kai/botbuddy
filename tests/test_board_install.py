"""本板安装和向导身份提示；全部使用本地夹具，不连接机器人。"""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from botbuddy.cli import onboarding
from botbuddy.config.storage import SetupError
from botbuddy.integrations.primebot import device
from botbuddy.tools import install

ROOT = Path(__file__).resolve().parents[1]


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
                            patch.object(device, 'INFO_ROOT', Path(temp)), \
                            patch('socket.create_connection', side_effect=AssertionError('不能探测其他板卡')), \
                            patch.object(install, 'install', return_value=launcher) as local, \
                            patch.object(subprocess, 'call', return_value=0) as wizard, \
                            redirect_stdout(io.StringIO()):
                        self.assertEqual(install.main(), 0)
                    local.assert_called_once_with(home)
                    wizard.assert_called_once_with([str(launcher), 'onboard'])

    def test_invalid_robot_identity_is_not_treated_as_development_machine(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(device, 'INFO_ROOT', Path(temp)):
            with self.assertRaises(RuntimeError):
                device.local_identity()
            for name, value in dict(series='Q1', sku='test', soc_index='1').items():
                (Path(temp) / name).write_text(value)
            self.assertEqual(device.local_identity().soc_index, '1')
            (Path(temp) / 'soc_index').write_text('2')
            with self.assertRaises(RuntimeError):
                device.local_identity()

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
                'from botbuddy.tools import install; from botbuddy.integrations.primebot import device; assert "yaml" not in sys.modules')
        result = subprocess.run([sys.executable, '-S', '-c', code, str(ROOT / 'src')], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class RobotOnboardingTests(unittest.TestCase):
    def test_onboarding_reports_local_board_without_contacting_peer(self):
        """向导只报告所在板，提醒大脑板用户去运控板启动。"""
        for soc, expected in (('0', '本机'), ('1', '运控板.*botbuddy start')):
            with self.subTest(soc=soc), tempfile.TemporaryDirectory() as temp:
                root, ui = Path(temp), Mock()
                for name, value in dict(series='T1', sku='test', soc_index=soc).items():
                    (root / name).write_text(value)
                with patch.object(device, 'INFO_ROOT', root), \
                        patch.dict(os.environ, HOME=temp), \
                        patch('subprocess.Popen', side_effect=AssertionError('向导不能连接其他板')):
                    onboarding.configure_robot(ui)
                self.assertRegex(' '.join(call.args[0] for call in ui.info.call_args_list), expected)
                self.assertFalse((root / '.ssh').exists())

    def test_invalid_identity_stops_before_model_and_skill_configuration(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(device, 'INFO_ROOT', Path(temp)), \
                patch.object(onboarding, 'configure_voice_models') as models, \
                patch.object(onboarding, 'bundled_skills') as skills:
            with self.assertRaises(SetupError):
                onboarding.onboard(Mock())
        models.assert_not_called()
        skills.assert_not_called()


if __name__ == '__main__':
    unittest.main()
