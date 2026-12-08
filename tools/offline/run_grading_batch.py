"""Match every registered screenshot region against the wiki-only vector index and freeze the batch."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
import json
import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

from wangchuan.grading_batch import make_batch
from wangchuan.grading_regions import PAGE_TYPES


def main() -> int:
    parser = argparse.ArgumentParser(description="用百科向量索引匹配 samples 下全部截图并冻结预测")
    args = parser.parse_args()
    unregistered = sorted(path.name for path in (ROOT / "samples").rglob("*")
                          if path.is_file() and path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                          and path.name not in PAGE_TYPES)
    if unregistered:
        print("以下截图没有页面类型／裁剪规则，本次不出题（请在 grading_regions.py 登记）：", file=sys.stderr)
        for name in unregistered:
            print("  " + name, file=sys.stderr)
    report = json.loads((ROOT / "runtime-data/wiki-vector-report.json").read_text(encoding="utf-8"))
    packet, folder = make_batch(ROOT, ROOT / "runtime-data" / report["published_index"])
    print(json.dumps({"batch_id": packet["batch_id"], "folder": str(folder.relative_to(ROOT)), "summary": packet["summary"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
