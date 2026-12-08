"""Rebuild a native .venv, verify, build or serve the local application."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))
from project_environment import ensure_node, inspect_environment, prepare_venv
sys.path.insert(0, str(ROOT / 'backend/src'))
from wangchuan.startup_checks import preflight


def run(arguments: list[str], cwd: Path = ROOT) -> None:
    # npm on Windows is npm.cmd; CreateProcess cannot execute it directly.
    if os.name == "nt" and arguments and arguments[0].lower().endswith((".cmd", ".bat")):
        arguments = ["cmd.exe", "/d", "/c", *arguments]
    subprocess.run(arguments, cwd=cwd, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="忘川 BP 助手本机环境与启动")
    parser.add_argument("--doctor", action="store_true", help="只查看本机 Python、Conda、Node 和项目环境")
    parser.add_argument("--setup-only", action="store_true", help="只创建本机 .venv 并按锁文件安装后端，无需 Node")
    parser.add_argument("--recreate-venv", action="store_true", help="保留旧环境并在本机重建 .venv")
    parser.add_argument("--database-only", action="store_true", help="在 .venv 中构建基础库与下载图片，无需 Node")
    parser.add_argument("--check", action="store_true", help="运行后端测试与前端构建后退出")
    parser.add_argument("--no-install", action="store_true", help="复用当前 .venv 和前端依赖")
    parser.add_argument("--no-build", action="store_true", help="直接使用已打包网页，无需 Node")
    parser.add_argument('--receiver-host', help='启用Windows采集器接收入口，例如本机局域网IP')
    parser.add_argument('--receiver-port', type=int, default=8766)
    args = parser.parse_args()
    if args.doctor:
        print(json.dumps(inspect_environment(ROOT), ensure_ascii=False, indent=2))
        return
    if args.check and args.no_build:
        parser.error("--check 需要构建网页，不能同时使用 --no-build")
    if not (args.setup_only or args.database_only or args.check):
        receiver_host = args.receiver_host or os.environ.get('WANGCHUAN_RECEIVER_HOST')
        receiver_port = args.receiver_port if args.receiver_host else int(os.environ.get('WANGCHUAN_RECEIVER_PORT', '8766'))
        preflight(ROOT, receiver_host, receiver_port)
    python = prepare_venv(ROOT, args.no_install, args.recreate_venv)
    if args.setup_only:
        print("本机 .venv 已准备完成，可用 --no-install 复用。")
        return
    if args.database_only:
        run([str(python), "-I", str(ROOT / "tools/build_base_database.py"), "--download-images"])
        return
    if args.check:
        run([str(python), "-m", "pytest"], ROOT / "backend")
        run([str(python), "-I", str(ROOT / "tests/catalog/test_base_database.py")])
    if not args.no_build:
        _node, npm = ensure_node(ROOT)
        if not args.no_install:
            run([npm, "ci" if (ROOT / "frontend/package-lock.json").exists() else "install"], ROOT / "frontend")
        run([npm, "run", "build"], ROOT / "frontend")
    elif not (ROOT / "frontend/dist/index.html").is_file():
        raise ValueError("未找到打包网页，请先不带 --no-build 构建一次。")
    if args.check:
        print("后端检查与网页构建通过。")
        return
    print("服务就绪后打开 http://127.0.0.1:8765 ，按 Ctrl+C 停止。", flush=True)
    arguments = [str(python), '-m', 'wangchuan', 'serve']
    if args.receiver_host:
        arguments += ['--receiver-host', args.receiver_host, '--receiver-port', str(args.receiver_port)]
    run(arguments)


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
    except subprocess.CalledProcessError as exc:
        print(f"命令未完成（退出码 {exc.returncode}），请查看上方错误。", file=sys.stderr)
        raise SystemExit(exc.returncode)
    except KeyboardInterrupt:
        print("\n本地服务已停止。")
