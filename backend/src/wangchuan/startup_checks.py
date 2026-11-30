"""Standard-library preflight and conservative native process identification."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


class StartupProblem(ValueError):
    pass


def is_project_service(command: str, cwd: str, uid: int, root: Path) -> bool:
    marker = bool(re.search(r'(?:^|\s)-m\s+wangchuan\s+serve(?:\s|$)', command)
                  or re.search(r'\buvicorn\s+wangchuan\.app:app(?:\s|$)', command))
    return (marker and uid == os.getuid() and
            (str(root / '.venv') in command or Path(cwd).resolve() == root.resolve()))


def port_owners(port: int, root: Path) -> list[dict]:
    if platform.system() != 'Darwin':
        return []  # Never describe VM processes as native Mac processes.
    lsof = shutil.which('lsof') or '/usr/sbin/lsof'
    query = subprocess.run([lsof, '-nP', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fp'],
                           capture_output=True, text=True, timeout=4)
    if query.returncode not in (0, 1):
        raise StartupProblem('无法检查本机端口占用，请检查lsof是否可用')
    result = []
    for pid in sorted({int(line[1:]) for line in query.stdout.splitlines() if re.fullmatch(r'p\d+', line)}):
        def ps(field):
            return subprocess.check_output(['ps', '-ww', '-p', str(pid), '-o', field + '='],
                                           text=True, timeout=3).strip()
        try:
            command, program, uid = ps('command'), ps('comm'), int(ps('uid'))
            info = subprocess.run([lsof, '-a', '-p', str(pid), '-d', 'cwd', '-Fn'],
                                  capture_output=True, text=True, timeout=4)
            cwd = next((line[1:] for line in info.stdout.splitlines() if line.startswith('n')), '')
            result.append({'pid': pid, 'program': program, 'cwd': cwd,
                           'project_owned': is_project_service(command, cwd, uid, root)})
        except (OSError, ValueError, subprocess.SubprocessError):
            result.append({'pid': pid, 'program': '无法识别', 'cwd': '', 'project_owned': False})
    return result


def check_bind(host: str, port: int, root: Path) -> None:
    if not 1 <= port <= 65535:
        raise StartupProblem('监听端口须为1—65535')
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
    except OSError as exc:
        owners = port_owners(port, root)
        if owners:
            names = '；'.join(f"PID {p['pid']}，{p['program']}" for p in owners)
            raise StartupProblem(f'{host}:{port}已被占用：{names}。Mac可运行restart-mac-service.command恢复本项目服务。') from exc
        if exc.errno in (48, 98, 10048):
            raise StartupProblem(f'{host}:{port}已被占用；请检查已有服务。') from exc
        raise StartupProblem(f'无法监听{host}:{port}：请使用本机实际IP或0.0.0.0，确认端口可用。') from exc


def preflight(root: Path, receiver_host: str | None, receiver_port: int):
    if receiver_host and receiver_port == 8765:
        raise StartupProblem('接收端口不能与主站8765相同')
    check_bind('127.0.0.1', 8765, root)
    if receiver_host:
        check_bind(receiver_host, receiver_port, root)


def local_json(path: str) -> dict:
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open('http://127.0.0.1:8765' + path, timeout=1) as response:
            value = json.loads(response.read(65537))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def ready_receiver(port: int = 8766) -> bool:
    health, receiver = local_json('/api/health'), local_json('/api/collectors/status')
    return (health.get('status') == 'ok' and health.get('capabilities', {}).get('collector_receive') is True
            and receiver.get('running') is True and receiver.get('port') == port
            and receiver.get('host') == '0.0.0.0')
