"""Build a self-contained offline grading page from one frozen prediction batch."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
import base64
import io
import json

from PIL import Image, ImageDraw



def data_url(image: Image.Image, max_size: tuple[int, int] | None = None, quality: int = 82) -> str:
    rgba = image.convert("RGBA")
    image = Image.alpha_composite(Image.new("RGBA", rgba.size, (238, 238, 238, 255)), rgba).convert("RGB")
    if max_size and (image.width > max_size[0] or image.height > max_size[1]):
        image = image.copy()
        image.thumbnail(max_size, Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def latest_batch(data_dir: Path) -> Path:
    candidates = [json.loads(path.read_text(encoding="utf-8")) | {"_path": path}
                  for path in (data_dir / "grading-batches").glob("*/predictions.json")]
    if not candidates:
        raise SystemExit("没有已冻结的预测批次，请先运行匹配")
    return max(candidates, key=lambda packet: packet["generated_at"])["_path"]


def build(batch_path: Path, output: Path) -> dict:
    data_dir = ROOT / "runtime-data"
    packet = json.loads(batch_path.read_text(encoding="utf-8"))
    assets = {asset["asset_id"]: data_url(Image.open(data_dir / asset["relative_path"]), (320, 320), 78)
              for asset in json.loads((ROOT / "runtime-data/wiki-image-manifest.json").read_text(encoding="utf-8"))}
    used_assets = {candidate["asset_id"] for item in packet["items"] for candidate in item["candidates"]}
    assets = {key: value for key, value in assets.items() if key in used_assets}
    media = {"sources": {}, "crops": {}, "assets": assets, "focus": {}}
    manifest = {entry["asset_id"]: entry for entry in json.loads((ROOT / "runtime-data/wiki-image-manifest.json").read_text(encoding="utf-8"))}
    for source in packet["sources"]:
        with Image.open(ROOT / source["relative_path"]) as image:
            media["sources"][source["image_id"]] = data_url(image, (1400, 800), 80)
    for item in packet["items"]:
        with Image.open(data_dir / item["crop_path"]) as image:
            media["crops"][item["item_id"]] = data_url(image, None, 88)
        if not item["candidates"]:
            continue
        top = item["candidates"][0]
        with Image.open(data_dir / manifest[top["asset_id"]]["relative_path"]) as image:
            rgba = image.convert("RGBA")
            if top.get("quad"):
                draw = ImageDraw.Draw(rgba)
                points = [tuple(point) for point in top["quad"]]
                draw.line(points + [points[0]], fill=(17, 157, 104, 255), width=max(3, round(max(rgba.size) / 260)))
            media["focus"].setdefault(item["item_id"], {})[top["asset_id"]] = data_url(rgba, (320, 320), 78)
    bundle = {"packet": packet, "media": media}
    payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c").replace("&", "\\u0026")
    template = (ROOT / "tools/review/grading_page.template.html").read_text(encoding="utf-8")
    core = (ROOT / "tools/review/grading_state.js").read_text(encoding="utf-8")
    ui = (ROOT / "tools/review/grading_ui.js").read_text(encoding="utf-8")
    for marker in ("__GRADING_DATA__", "__GRADING_CORE__", "__GRADING_UI__"):
        if template.count(marker) != 1:
            raise SystemExit(f"模板占位符异常：{marker}")
    page = template.replace("__GRADING_DATA__", payload).replace("__GRADING_CORE__", core).replace("__GRADING_UI__", ui)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page, encoding="utf-8")
    return {"output": str(output.relative_to(ROOT)), "bytes": output.stat().st_size, "items": len(packet["items"]),
            "sources": len(media["sources"]), "crops": len(media["crops"]), "wiki_assets": len(assets),
            "focus_previews": sum(len(value) for value in media["focus"].values()), "batch_id": packet["batch_id"]}


def main():
    parser = argparse.ArgumentParser(description="生成离线人工判卷网页")
    parser.add_argument("--batch", type=Path, help="predictions.json；默认最新批次")
    parser.add_argument("--output", type=Path, default=ROOT / "runtime-data/reports/human-grading/grading.html")
    args = parser.parse_args()
    batch = args.batch or latest_batch(ROOT / "runtime-data")
    print(json.dumps(build(batch, args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
