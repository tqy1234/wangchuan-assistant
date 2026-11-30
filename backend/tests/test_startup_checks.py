"""Startup recovery never signals an unverified process or touches the real service."""
import importlib.util
import os
import signal
import socket
from pathlib import Path

import pytest

from wangchuan import startup_checks as checks

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('mac_recovery', ROOT/'tools/restart_mac_service.py')
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


def test_project_identity_requires_service_marker_and_ownership(tmp_path):
    uid = os.getuid()
    root = tmp_path/'project'
    assert checks.is_project_service(f'{root}/.venv/bin/python -m wangchuan serve', '/tmp', uid, root)
    assert checks.is_project_service('python -m wangchuan serve', str(root), uid, root)
    assert not checks.is_project_service('python another_app.py', str(root), uid, root)
    assert not checks.is_project_service('python -m wangchuan serve', '/tmp', uid, root)
    assert not checks.is_project_service('python -m wangchuan serve', str(root), uid+1, root)


def test_bind_preflight_detects_live_listener_and_free_port(tmp_path):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0)); listener.listen(1)
        port = listener.getsockname()[1]
        with pytest.raises(checks.StartupProblem, match='占用'):
            checks.check_bind('127.0.0.1', port, tmp_path)
    checks.check_bind('127.0.0.1', port, tmp_path)
    with pytest.raises(checks.StartupProblem, match='不能'):
        checks.preflight(tmp_path, '0.0.0.0', 8765)


def test_unknown_listener_is_never_signalled():
    calls = []
    with pytest.raises(checks.StartupProblem, match='其他程序'):
        recovery.stop_project_listeners({'8765': [{'pid': 123, 'project_owned': False}]},
                                       send=lambda *args: calls.append(args))
    assert not calls


def test_known_pid_rechecked_and_terminated_once():
    owner = {'pid': 123, 'project_owned': True}
    active, calls = [True], []
    def inspect(port, root):
        return [owner] if active[0] else []
    def send(pid, sig):
        calls.append((pid, sig)); active[0] = False
    recovery.stop_project_listeners({'8765': [owner], '8766': [owner]}, inspect=inspect, send=send)
    assert calls == [(123, signal.SIGTERM)]


def test_changed_pid_identity_and_slow_exit_are_not_forced():
    owner = {'pid': 123, 'project_owned': True}
    calls = []
    with pytest.raises(checks.StartupProblem, match='身份'):
        recovery.stop_project_listeners({'8765': [owner]},
            inspect=lambda *args: [{'pid': 123, 'project_owned': False}],
            send=lambda *args: calls.append(args))
    assert not calls
    with pytest.raises(checks.StartupProblem, match='未强制'):
        recovery.stop_project_listeners({'8765': [owner]}, inspect=lambda *args: [owner],
                                       send=lambda *args: calls.append(args), wait_seconds=0)
    assert calls == [(123, signal.SIGTERM)]


def test_ready_requires_both_main_site_and_requested_receiver(monkeypatch):
    responses = {'/api/health': {'status': 'ok', 'capabilities': {'collector_receive': True}},
                 '/api/collectors/status': {'running': True, 'host': '0.0.0.0', 'port': 8766}}
    monkeypatch.setattr(checks, 'local_json', lambda path: responses[path])
    assert checks.ready_receiver()
    responses['/api/collectors/status']['running'] = False
    assert not checks.ready_receiver()


def test_occupied_launcher_exits_before_install_or_database(monkeypatch):
    launcher_spec = importlib.util.spec_from_file_location('native_start', ROOT/'start.py')
    launcher = importlib.util.module_from_spec(launcher_spec)
    launcher_spec.loader.exec_module(launcher)
    monkeypatch.setattr('sys.argv', ['start.py', '--no-install', '--no-build'])
    def conflict(*args):
        raise checks.StartupProblem('8765占用')
    monkeypatch.setattr(launcher, 'preflight', conflict)
    monkeypatch.setattr(launcher, 'prepare_venv', lambda *args: pytest.fail('must not install'))
    with pytest.raises(checks.StartupProblem, match='8765'):
        launcher.main()
