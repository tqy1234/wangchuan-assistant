from __future__ import annotations

import argparse
import os
from pathlib import Path

from .catalog import prepare_bundle
from .config import PROJECT_ROOT, Settings
from .database import Database
from .startup_checks import preflight


def main() -> None:
    parser = argparse.ArgumentParser(description="忘川 BP 助手本地服务")
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("seed", help="校验已有快照并生成可交付的名士种子包")
    seed.add_argument("--source", type=Path, default=PROJECT_ROOT / ".firecrawl" / "wcbk-audit-mingshi-index.json")
    seed.add_argument("--output", type=Path, default=Settings().catalog_bundle)
    commands.add_parser("migrate", help="迁移 SQLite 到当前版本")
    serve = commands.add_parser("serve", help="启动仅本机可访问的服务")
    serve.add_argument("--reload", action="store_true", help="开发时重新加载代码")
    serve.add_argument('--receiver-host', help='另外启用仅采集器可访问的监听IP；主站仍只监听本机')
    serve.add_argument('--receiver-port', type=int, default=8766)
    args = parser.parse_args()
    if args.command == "seed":
        try:
            count = prepare_bundle(args.source, args.output)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.exit(1, f"种子包准备失败：{exc}\n")
        print(f"已校验并生成 {count} 条名士身份记录：{args.output}")
        print("来源快照已准备；请在网页点击导入名士目录，机制仍待核验。")
    elif args.command == "migrate":
        settings = Settings()
        settings.prepare_directories()
        database = Database(settings.database_path)
        try:
            database.migrate()
        finally:
            database.close()
        print(f"数据库已迁移：{settings.database_path}")
    else:
        if args.receiver_host:
            if not 1 <= args.receiver_port <= 65535 or args.receiver_port == 8765:
                parser.error('接收端口须为1—65535，且不能占用主站8765')
            os.environ['WANGCHUAN_RECEIVER_HOST'] = args.receiver_host
            os.environ['WANGCHUAN_RECEIVER_PORT'] = str(args.receiver_port)
        settings = Settings()
        try:
            preflight(PROJECT_ROOT, settings.receiver_host, settings.receiver_port)
        except ValueError as exc:
            parser.exit(1, str(exc) + '\n')
        import uvicorn
        uvicorn.run("wangchuan.app:app", host="127.0.0.1", port=8765, workers=1, reload=args.reload)


if __name__ == "__main__":
    main()
