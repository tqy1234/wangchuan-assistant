"""Use an existing Conda/CPython interpreter; no pip or Node required for data import."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "backend/src"))

from wangchuan.base_catalog import build_catalog
from wangchuan.local_paths import default_data_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="构建忘川名士基础数据库与百科图片素材库")
    parser.add_argument("--source-dir", type=Path, default=PROJECT / ".firecrawl")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--download-images", action="store_true", help="下载主立绘与皮肤；可中断后重跑")
    parser.add_argument("--include-cats", action="store_true", help="另外纳入图片清单中的名士猫")
    args = parser.parse_args()
    print(f"Python：{sys.executable}（{sys.version.split()[0]}）", flush=True)
    print(f"Conda 环境：{os.environ.get('CONDA_DEFAULT_ENV', '未报告；也可使用普通 Python')}", flush=True)
    print(f"目标数据库：{args.data_dir / 'assistant.db'}", flush=True)
    try:
        report = build_catalog(args.source_dir.resolve(), args.data_dir,
                               args.download_images, args.include_cats)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        print(f"基础库构建未完成：{exc}", file=sys.stderr)
        return 1
    print(json.dumps({key: report[key] for key in (
        "status", "database", "source_characters", "counts", "image_states", "warnings", "invalid_files"
    )}, ensure_ascii=False, indent=2))
    print(f"完整核对报告：{args.data_dir / 'catalog-build-report.json'}", flush=True)
    if report["status"] != "complete":
        print("基础数据已导入；图片仍有待下载、解码或核对项。重跑同一命令可继续。", flush=True)
        if not report["image_decode_complete"]:
            print("没有 Pillow 时仅做文件头检查。可换用已带 Pillow 的 Conda 环境后重跑以完成解码核验。", flush=True)
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已中断；已提交的基础数据和图片保留，重跑可继续。", file=sys.stderr)
        raise SystemExit(130)
