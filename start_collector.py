"""Prepare only the native collector dependencies; reuse the project's .venv."""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--no-install', action='store_true')
    args, remaining = parser.parse_known_args()
    if not (3, 11) <= sys.version_info[:2] < (3, 14):
        raise ValueError('请用本机 Python 3.11—3.13，建议3.12。')
    folder = ROOT / '.venv'
    python = folder / ('Scripts/python.exe' if sys.platform == 'win32' else 'bin/python')
    if not folder.exists():
        if args.no_install:
            raise ValueError('尚无本机环境，请先不带--no-install启动一次。')
        venv.EnvBuilder(with_pip=True).create(folder)
    if not python.is_file():
        raise ValueError('现有.venv不适用于本机；不要跨系统复制环境，请用干净源码目录启动。')
    probe = 'import sys,platform,json;print(json.dumps([sys.platform,platform.machine(),sys.prefix]))'
    actual = json.loads(subprocess.check_output([str(python), '-I', '-c', probe], text=True))
    if actual[:2] != [sys.platform, platform.machine()] or Path(actual[2]).resolve() != folder.resolve():
        raise ValueError('现有.venv与本机不匹配，请在干净源码目录启动采集器。')
    if not args.no_install:
        subprocess.run([str(python), '-m', 'pip', 'install', '--break-system-packages', '--require-hashes',
                        '-r', str(ROOT / 'collector/requirements.lock')], check=True)
    return subprocess.call([str(python), '-I', str(ROOT / 'tools/run_collector.py'), *remaining], cwd=ROOT)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f'采集器未启动：{exc}', file=sys.stderr)
        raise SystemExit(1)
