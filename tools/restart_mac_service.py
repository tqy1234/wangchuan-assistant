"""Run on the user's Mac: identify listeners, recover this project, verify readiness."""
from __future__ import annotations

import json
from datetime import datetime, timezone
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend/src'))
from wangchuan.startup_checks import StartupProblem, port_owners, preflight, ready_receiver

DIAGNOSTICS = ROOT / 'runtime-data' / 'diagnostics'


def save_report(report):
    report['checked_at'] = datetime.now(timezone.utc).isoformat()
    temporary = DIAGNOSTICS / 'mac-service.json.tmp'
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(DIAGNOSTICS / 'mac-service.json')


def receiver_addresses():
    try:
        text = subprocess.check_output(['/sbin/ifconfig'], text=True, timeout=4)
        values = sorted(set(re.findall(r'\binet (\d+\.\d+\.\d+\.\d+)\b', text)))
        return ['http://' + value + ':8766' for value in values if not value.startswith(('127.', '169.254.'))]
    except (OSError, subprocess.SubprocessError):
        return []


def stop_project_listeners(owners, *, inspect=port_owners, send=os.kill, wait_seconds=12):
    # Inspect again immediately before signalling: never trust a stale PID snapshot.
    unique = {p['pid']: p for values in owners.values() for p in values}
    if any(not p['project_owned'] for p in unique.values()):
        raise StartupProblem('端口被其他程序占用，已记录PID与程序名，未自动结束；请查看本窗口诊断。')
    for pid in unique:
        fresh = [p for port in (8765, 8766) for p in inspect(port, ROOT) if p['pid'] == pid]
        if not fresh:
            continue
        if not all(p['project_owned'] for p in fresh):
            raise StartupProblem('占用进程身份发生变化，停止自动恢复。')
        print(f'向本项目旧服务 PID {pid} 发送正常退出信号…', flush=True)
        try:
            send(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + wait_seconds
    while True:
        remaining = {str(p): inspect(p, ROOT) for p in (8765, 8766)}
        if not any(remaining.values()):
            return
        if time.monotonic() >= deadline:
            raise StartupProblem('旧服务尚未释放端口，未强制终止；请等待旧窗口退出后重试。')
        time.sleep(.15)


def main():
    if platform.system() != 'Darwin':
        raise StartupProblem('此入口必须在Mac本机运行，不能用隔离Linux代替本机诊断。')
    DIAGNOSTICS.mkdir(parents=True, exist_ok=True)
    report = {'status': 'checking', 'ports': {}, 'receiver_host': '0.0.0.0'}
    process = None
    reader = None
    logfile = None
    try:
        for port in (8765, 8766):
            report['ports'][str(port)] = port_owners(port, ROOT)
        print(json.dumps(report['ports'], ensure_ascii=False, indent=2), flush=True)
        save_report(report)
        existing = [p for values in report['ports'].values() for p in values]
        if existing and all(p['project_owned'] for p in existing) and ready_receiver():
            report.update(status='ready_existing', receiver_addresses=receiver_addresses())
            save_report(report)
            print('现有主站与接收入口均正常，直接复用。', flush=True)
            print('\n'.join(report['receiver_addresses']), flush=True)
            webbrowser.open('http://127.0.0.1:8765/#collectors')
            return 0
        stop_project_listeners(report['ports'])
        preflight(ROOT, '0.0.0.0', 8766)
        command = [sys.executable, str(ROOT / 'start.py'), '--no-install', '--no-build',
                   '--receiver-host', '0.0.0.0']
        report['status'] = 'starting'; save_report(report)
        process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding='utf-8', errors='replace', start_new_session=True)
        # Output remains visible in Terminal and is readable by the assistant from the shared folder.
        logfile = (DIAGNOSTICS / 'mac-service.log').open('w', encoding='utf-8')
        def tee():
            for line in process.stdout:
                print(line, end='', flush=True); logfile.write(line); logfile.flush()
        reader = threading.Thread(target=tee, daemon=True); reader.start()
        deadline = time.monotonic() + 30
        while process.poll() is None and time.monotonic() < deadline:
            if ready_receiver():
                report.update(status='ready', receiver_addresses=receiver_addresses())
                save_report(report)
                print('\n主站与接收入口已验证可用。Windows接收地址：', flush=True)
                print('\n'.join(report['receiver_addresses']) or '请查看Mac网络设置中的实际IP并使用8766端口。', flush=True)
                webbrowser.open('http://127.0.0.1:8765/#collectors')
                break
            time.sleep(.3)
        else:
            raise StartupProblem('服务未在预期时间内就绪，请查看runtime-data/diagnostics/mac-service.log。')
        code = process.wait()
        reader.join(3)
        report.update(status='stopped', exit_code=code); save_report(report)
        return code
    except KeyboardInterrupt:
        report['status'] = 'stopping'; save_report(report)
        raise
    except (StartupProblem, OSError) as exc:
        report.update(status='failed', error=str(exc)); save_report(report)
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        if process:
            # Terminate only the process group created by this launcher, including start.py's child.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                print('启动进程尚未退出，请等待正常关闭。', file=sys.stderr)
        if reader:
            reader.join(3)
        if logfile and (reader is None or not reader.is_alive()):
            logfile.close()


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('\n已请求停止本次服务。')
