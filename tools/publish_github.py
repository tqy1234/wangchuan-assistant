"""Publish the reviewed source from the user's authenticated computer."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def output(args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description='发布忘川源码到自己的GitHub；默认私有仓库')
    parser.add_argument('--name', default='wangchuan-assistant')
    parser.add_argument('--public', action='store_true', help='明确创建公开仓库；默认私有')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}', args.name):
        parser.error('仓库名仅支持字母、数字、点、下划线和连字符')
    gh = shutil.which('gh')
    if not gh:
        raise ValueError('未找到GitHub CLI。Mac先运行 brew install gh，再重试此脚本。')
    if subprocess.run([gh, 'auth', 'status'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        run([gh, 'auth', 'login', '--web', '--git-protocol', 'https'])
    account = json.loads(output([gh, 'api', 'user', '--jq', '{login: .login, id: .id}']))
    repository = account['login'] + '/' + args.name
    # These are the only two intended visibility choices; never change an existing repository's visibility.
    print(f'发布目标：https://github.com/{repository}；新仓库默认' + ('公开' if args.public else '私有'))
    if not (ROOT / '.git').exists():
        run(['git', 'init', '-b', 'main'])
    if subprocess.run(['git', 'rev-parse', '--verify', 'HEAD'], cwd=ROOT,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        run(['git', 'symbolic-ref', 'HEAD', 'refs/heads/main'])
    for field, value in [('user.name', account['login']),
                         ('user.email', f"{account['id']}+{account['login']}@users.noreply.github.com")]:
        if subprocess.run(['git', 'config', '--get', field], cwd=ROOT,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            run(['git', 'config', field, value])
    run(['git', 'add', '--all'])
    run([sys.executable, '-I', str(ROOT / 'tools/audit_publication.py')])
    run(['git', 'diff', '--cached', '--stat'])
    remotes = output(['git', 'remote']).splitlines()
    if 'origin' in remotes:
        origin = output(['git', 'remote', 'get-url', 'origin'])
        expected = {f'https://github.com/{repository}.git', f'https://github.com/{repository}',
                    f'git@github.com:{repository}.git'}
        if origin not in expected:
            raise ValueError('origin与目标仓库不同；未改远端或推送，请先核对仓库。')
    if subprocess.run(['git', 'diff', '--cached', '--quiet'], cwd=ROOT).returncode:
        run(['git', 'commit', '-m', 'Implement Mac receiver and standalone Windows collector'])
    exists = subprocess.run([gh, 'repo', 'view', repository, '--json', 'nameWithOwner'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not exists:
        command = [gh, 'repo', 'create', repository, '--public' if args.public else '--private']
        run(command)
    if 'origin' not in remotes:
        run(['git', 'remote', 'add', 'origin', f'https://github.com/{repository}.git'])
    run([gh, 'auth', 'setup-git', '--hostname', 'github.com'])
    branch = output(['git', 'symbolic-ref', '--short', 'HEAD'])
    run(['git', 'push', '-u', 'origin', branch])
    print(f'源码已发布：https://github.com/{repository}')
    print('在Actions手动运行Build Windows collector可生成EXE。推送v开头的版本标签可自动创建Release。')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f'发布未完成：{exc}', file=sys.stderr)
        raise SystemExit(1)
