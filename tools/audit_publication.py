"""Audit the Git index without printing suspected credentials or file contents."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PARTS = {'samples', 'runtime-data', '.firecrawl', '.venv', '.node', 'node_modules', '__pycache__', '.claude'}
ROOT_FILES = {'README.md', '.gitignore', '.python-version', 'start.py', 'start_collector.py', 'start-windows.cmd',
              'start-capture-windows.cmd', 'start-collector-windows.cmd', 'publish-github-macos.command'}
FOLDERS = {'backend', 'frontend', 'collector', 'tools', 'docs', '.github'}
PATTERNS = (
    rb'gh[pousr]_[A-Za-z0-9]{30,}', rb'github_pat_[A-Za-z0-9_]{30,}',
    rb'sk-ant-[A-Za-z0-9_-]{20,}', rb'-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----',
    rb'(?im)^\s*["\']?(?:token|password|secret|api_key)["\']?\s*[:=]\s*["\'][^"\'\r\n]{20,}["\']\s*[,}]?\s*$',
)


def audit() -> list[str]:
    names = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '-z']).decode().split('\0')
    issues = []
    for name in filter(None, names):
        path = Path(name)
        if (any(p in FORBIDDEN_PARTS or p.endswith('.egg-info') for p in path.parts)
                or path.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp', '.db', '.sqlite', '.sqlite3', '.zip', '.exe', '.pem', '.key'}
                or path.name.startswith('.env')
                or (path.parts[0] not in FOLDERS and name not in ROOT_FILES)):
            issues.append(f'不应发布的路径：{name}')
            continue
        content = subprocess.check_output(['git', '-C', str(ROOT), 'show', ':' + name])
        if len(content) > 3 * 1024 * 1024:
            issues.append(f'超出源码体积限制：{name}')
        if any(re.search(pattern, content) for pattern in PATTERNS):
            issues.append(f'疑似凭据，需要人工检查：{name}')
    return issues


if __name__ == '__main__':
    problems = audit()
    if problems:
        print('\n'.join(problems))
        raise SystemExit(1)
    print('Git索引检查通过：未发现样本、运行数据、环境或已知凭据格式。')
