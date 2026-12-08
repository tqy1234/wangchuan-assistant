"""Execute the real CMD launchers on Windows without starting the application."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools'))

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAUNCHERS = ('start-windows.cmd', 'start-collector-windows.cmd')
PROBE = '''import json, sys
print('WANGCHUAN_START_PROBE=' + json.dumps({
    'version': list(sys.version_info[:2]), 'args': sys.argv[1:], 'executable': sys.executable}))
'''


@unittest.skipUnless(os.name == 'nt', 'Requires real Windows cmd.exe')
class WindowsLauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='wangchuan launcher tests ')
        cls.base = Path(cls.temporary.name)
        cls.interpreter = cls.base/'interpreter with spaces'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(cls.interpreter)],
                       check=True, capture_output=True, timeout=60)
        cls.system32 = str(Path(os.environ['SystemRoot'])/'System32')
        cls.cmd = str(Path(cls.system32)/'cmd.exe')

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def project(self, name):
        folder = self.base/name
        folder.mkdir()
        for entry in LAUNCHERS:
            shutil.copyfile(ROOT/entry, folder/entry)
        for entry in ('start.py', 'start_collector.py'):
            (folder/entry).write_text(PROBE, encoding='utf-8')
        return folder

    def environment(self, path):
        env = dict(os.environ, PATH=path, PATHEXT='.COM;.EXE;.BAT;.CMD')
        for key in ('PYTHON_EXE', 'PYTHON_ARGS', 'PYTHONHOME', 'PYTHONPATH', 'PYTHONSTARTUP'):
            env.pop(key, None)
        return env

    def invoke(self, folder, launcher, environment):
        # A relative runner avoids cmd /c's outer quote stripping on project paths with spaces.
        runner = folder/'invoke.cmd'
        runner.write_text('@echo off\ncall "%~dp0' + launcher + '" --probe "argument with spaces"\n'
                          'exit /b %errorlevel%\n', encoding='ascii')
        result = subprocess.run([self.cmd, '/d', '/c', 'invoke.cmd'], cwd=folder, env=environment,
                                input='\n', capture_output=True, text=True, timeout=25)
        records = [json.loads(line.split('=', 1)[1]) for line in result.stdout.splitlines()
                   if line.startswith('WANGCHUAN_START_PROBE=')]
        return result, records

    def assert_invocation(self, folder, launcher, environment, version, executable=None):
        result, records = self.invoke(folder, launcher, environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(records), 1, result.stdout + result.stderr)
        self.assertEqual(records[0]['version'], list(version))
        expected = ['--probe', 'argument with spaces']
        self.assertEqual(records[0]['args'], expected)
        if executable:
            self.assertEqual(Path(records[0]['executable']).resolve(), executable.resolve())

    def test_py_launcher_keeps_first_supported_version(self):
        if not shutil.which('py'):
            self.skipTest('This Windows machine has no Python Launcher')
        available = []
        for version in ('3.12', '3.13', '3.11'):
            if subprocess.run(['py', '-' + version, '-V'], capture_output=True, timeout=10).returncode == 0:
                available.append(tuple(map(int, version.split('.'))))
        if not available:
            self.skipTest('Python Launcher has no supported registered interpreter')
        folder = self.project('py project with spaces')
        for launcher in LAUNCHERS:
            with self.subTest(launcher=launcher, expected=available[0]):
                self.assert_invocation(folder, launcher, self.environment(os.environ['PATH']), available[0])

    def test_path_python_without_py(self):
        scripts = self.interpreter/'Scripts'
        path = str(scripts) + os.pathsep + self.system32
        self.assertIsNone(shutil.which('py', path=path))
        folder = self.project('path project with spaces')
        for launcher in LAUNCHERS:
            with self.subTest(launcher=launcher):
                self.assert_invocation(folder, launcher, self.environment(path),
                                       sys.version_info[:2], scripts/'python.exe')

    def test_project_venv_when_path_has_no_python(self):
        self.assertIsNone(shutil.which('py', path=self.system32))
        self.assertIsNone(shutil.which('python', path=self.system32))
        folder = self.project('venv project with spaces')
        shutil.copytree(self.interpreter, folder/'.venv')
        for launcher in LAUNCHERS:
            with self.subTest(launcher=launcher):
                self.assert_invocation(folder, launcher, self.environment(self.system32),
                                       sys.version_info[:2], folder/'.venv/Scripts/python.exe')

    def test_missing_interpreter_does_not_start_application(self):
        folder = self.project('no interpreter project')
        for launcher in LAUNCHERS:
            with self.subTest(launcher=launcher):
                result, records = self.invoke(folder, launcher, self.environment(self.system32))
                self.assertEqual(records, [])
                self.assertIn('did not start' if launcher == 'start-collector-windows.cmd'
                              else 'did not complete', result.stdout)



if __name__ == '__main__':
    unittest.main(verbosity=2)
