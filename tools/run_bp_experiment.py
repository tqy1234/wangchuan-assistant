"""Import reviewed BP labels and optionally retrieve candidates with the existing backend environment."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend/src"))

from fastapi import UploadFile
from wangchuan.annotations import import_annotation
from wangchuan.config import Settings
from wangchuan.database import Database
from wangchuan.imports import stage_images
from wangchuan.recognition import start_recognition
from wangchuan.recognition_view import run_detail


def stage(path: Path, settings: Settings):
    with path.open("rb") as file:
        return stage_images([UploadFile(file=file, filename=path.name)], settings)[0]


def main():
    parser = argparse.ArgumentParser(description="导入人工 BP 标注并运行另一张完成页的实验候选")
    parser.add_argument("--annotation", type=Path, required=True)
    parser.add_argument("--image", type=Path, help="标注对应原图；省略时只在项目目录内解析原始路径")
    parser.add_argument("--target", type=Path, help="已人工确认布局一致的另一张 BP 完成页")
    parser.add_argument("--my-side", choices=["left", "right"], help="只作用于目标图，不继承参考图我方侧")
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    raw = args.annotation.read_bytes()
    if args.image:
        source = args.image.resolve()
    else:
        source = (ROOT / json.loads(raw)["source"]["project_relative_path"]).resolve()
        if not source.is_relative_to(ROOT.resolve()):
            parser.error("标注来源路径超出项目，请用 --image 明确指定原图")
    settings = Settings(data_dir=args.data_dir.resolve()) if args.data_dir else Settings()
    settings.prepare_directories()
    database = Database(settings.database_path)
    staged = None
    try:
        database.migrate()
        staged = stage(source, settings)
        imported = import_annotation(database, settings, raw, staged)
        print(json.dumps({"annotation": imported}, ensure_ascii=False, indent=2), flush=True)
        staged.path.unlink(missing_ok=True)
        staged = None
        if args.target:
            staged = stage(args.target.resolve(), settings)
            result = start_recognition(database, settings, staged, imported["id"], True, args.my_side)
            output = settings.data_dir / "recognition-reports"
            output.mkdir(exist_ok=True)
            with database.read() as session:
                result = run_detail(session, result["id"])
            (output / f"{result['id']}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"run_id": result["id"], "status": result["status"],
                "slots": len(result["slots"]), "reference_characters": result["corpus_character_count"],
                "reviewed_count": result["reviewed_count"], "warnings": result["warnings"]}, ensure_ascii=False, indent=2))
    finally:
        if staged:
            staged.path.unlink(missing_ok=True)
        database.close()


if __name__ == "__main__":
    main()
