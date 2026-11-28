"""Label-free game-image reference index built exclusively from decoded wiki assets."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from .bp_matcher import descriptor

VERSION = "wiki_sift_v1"
CONFIG = {"max_edge": 1400, "features": 1200, "contrast_threshold": 0.025, "edge_threshold": 10,
          "sigma": 1.6, "global_shape": [32, 64], "opencv": cv2.__version__, "version": VERSION}


class IndexIncomplete(RuntimeError):
    pass


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read_wiki_assets(data_dir: Path) -> tuple[list[dict], list[dict]]:
    connection = sqlite3.connect((data_dir / "assistant.db").as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in connection.execute("""SELECT a.id AS asset_id, a.character_id,
            c.name AS character_name, a.asset_kind, a.skin_name, a.source_url, a.relative_path,
            a.sha256, a.width, a.height FROM visual_assets a JOIN characters c ON c.id=a.character_id
            WHERE a.status='downloaded' AND a.verification_status='decoded'
            AND a.asset_kind IN ('portrait','skin') ORDER BY a.id""")]
    finally:
        connection.close()
    grouped = {}
    for row in rows:
        path = (data_dir / row["relative_path"]).resolve()
        if not path.is_relative_to((data_dir / "assets/wiki").resolve()) or digest(path.read_bytes()) != row["sha256"]:
            raise ValueError("百科参考图片缺失、越界或哈希不符")
        grouped.setdefault(row["sha256"], []).append(row)
    assets, ambiguous = [], []
    for sha, group in sorted(grouped.items()):
        if len({item["character_id"] for item in group}) != 1:
            ambiguous.extend(group)
            continue
        entry = dict(group[0])
        entry["duplicate_asset_ids"] = [item["asset_id"] for item in group]
        entry["duplicate_skin_names"] = [item["skin_name"] for item in group]
        assets.append(entry)
    if not assets:
        raise ValueError("没有已下载并解码、身份关联明确的百科图片")
    return assets, ambiguous


def open_asset(data_dir: Path, asset: dict):
    path = (data_dir / asset["relative_path"]).resolve()
    if not path.is_relative_to((data_dir / "assets/wiki").resolve()):
        raise ValueError("参考图必须位于百科图库，不能使用游戏标注裁剪")
    raw = path.read_bytes()
    if digest(raw) != asset["sha256"]:
        raise ValueError("百科图片哈希与数据库不一致")
    with Image.open(path) as original:
        rgba = original.convert("RGBA")
        alpha = np.array(rgba.getchannel("A"), dtype=np.uint8)
        image = Image.alpha_composite(Image.new("RGBA", rgba.size, (238, 238, 238, 255)), rgba).convert("RGB")
    return image, alpha


def extract_features(image: Image.Image, alpha=None, config: dict | None = None) -> dict:
    config = config or CONFIG
    scale = min(1.0, config["max_edge"] / max(image.size))
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    rgb = np.array(image.resize(size, Image.Resampling.LANCZOS), dtype=np.uint8)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    mask = None if alpha is None else cv2.resize((alpha > 20).astype(np.uint8) * 255, size, interpolation=cv2.INTER_NEAREST)
    extractor = cv2.SIFT_create(nfeatures=config["features"], contrastThreshold=config["contrast_threshold"],
                                edgeThreshold=config["edge_threshold"], sigma=config["sigma"])
    keypoints, vectors = extractor.detectAndCompute(gray, mask)
    points = np.array([keypoint.pt for keypoint in keypoints], dtype=np.float32).reshape(-1, 2)
    if vectors is None:
        vectors = np.empty((0, 128), dtype=np.float32)
    global_descriptor = descriptor(image)
    global_vector = np.zeros(4096, dtype=np.float32) if global_descriptor is None else np.concatenate([
        np.array(part if part is not None else [0.] * 2048, dtype=np.float32) for part in global_descriptor])
    return {"points": points, "descriptors": vectors.astype(np.float32), "global_vector": global_vector,
            "processed_size": np.array(size, dtype=np.int32), "scale": np.array(scale, dtype=np.float64)}


def read_feature_file(path: Path, source_sha: str, config_id: str) -> dict:
    with np.load(path, allow_pickle=False) as archive:
        values = {name: archive[name] for name in archive.files}
    if str(values.pop("source_sha")) != source_sha or str(values.pop("config_id")) != config_id:
        raise ValueError("缓存版本或图片来源不一致")
    vectors, points = values["descriptors"], values["points"]
    if vectors.ndim != 2 or vectors.shape[1] != 128 or points.shape != (len(vectors), 2):
        raise ValueError("局部向量缓存维度不正确")
    if values["global_vector"].shape != (4096,) or not np.isfinite(vectors).all():
        raise ValueError("全局向量缓存无效")
    return values


def build_index(data_dir: Path, new_asset_limit: int | None = None) -> dict:
    data_dir = data_dir.resolve()
    assets, ambiguous = read_wiki_assets(data_dir)
    config_id = digest(json.dumps(CONFIG, sort_keys=True).encode())
    folder = data_dir / "features" / VERSION / config_id[:12]
    folder.mkdir(parents=True, exist_ok=True)
    built = 0
    for index, asset in enumerate(assets):
        path = folder / (asset["sha256"] + ".npz")
        try:
            values = read_feature_file(path, asset["sha256"], config_id)
        except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
            if new_asset_limit is not None and built >= new_asset_limit:
                raise IndexIncomplete(f"已缓存 {index}/{len(assets)} 张；可重跑继续，未开始匹配")
            image, alpha = open_asset(data_dir, asset)
            values = extract_features(image, alpha)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=folder, delete=False) as output:
                    temporary = Path(output.name)
                    np.savez_compressed(output, **values, source_sha=np.array(asset["sha256"]), config_id=np.array(config_id))
                    output.flush()
                    os.fsync(output.fileno())
                temporary.replace(path)
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)
            built += 1
        asset["feature_path"] = path.relative_to(data_dir).as_posix()
        asset["feature_sha256"] = digest(path.read_bytes())
        asset["keypoint_count"] = len(values["descriptors"])
        asset["processed_size"] = values["processed_size"].tolist()
        asset["scale"] = float(values["scale"])
        if (index + 1) % 20 == 0 or index + 1 == len(assets):
            print(f"百科向量缓存 {index + 1}/{len(assets)}", flush=True)
    fingerprint = digest(json.dumps({"config": CONFIG, "assets": assets}, sort_keys=True, ensure_ascii=False).encode())
    result = {"schema_version": 1, "version": VERSION, "config": dict(CONFIG), "config_id": config_id,
              "index_id": fingerprint, "reference_source": "visual_assets/wiki_only",
              "game_annotations_used": False, "neural_network_used": False,
              "assets": assets, "ambiguous_assets_excluded": ambiguous,
              "character_count": len({a["character_id"] for a in assets}),
              "descriptor_count": sum(a["keypoint_count"] for a in assets),
              "feature_dimension": 128, "cache_bytes": sum((data_dir/a["feature_path"]).stat().st_size for a in assets)}
    output = folder / "index.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    result["index_path"] = output.relative_to(data_dir).as_posix()
    return result


def load_index(data_dir: Path, metadata: dict) -> dict:
    entries, points, offsets, globals_ = [], [], [0], []
    for asset in metadata["assets"]:
        path = (data_dir / asset["feature_path"]).resolve()
        if not path.is_relative_to((data_dir / "features").resolve()) or digest(path.read_bytes()) != asset["feature_sha256"]:
            raise ValueError("特征缓存文件缺失或哈希不一致")
        values = read_feature_file(path, asset["sha256"], metadata["config_id"])
        entries.append(values["descriptors"])
        points.append(values["points"])
        offsets.append(offsets[-1] + len(values["descriptors"]))
        globals_.append(values["global_vector"])
    descriptors = np.concatenate(entries).astype(np.float32)
    return {"metadata": metadata, "descriptors": descriptors, "points": np.concatenate(points),
            "offsets": np.array(offsets, dtype=np.int64), "global_vectors": np.stack(globals_),
            "owners": np.repeat(np.arange(len(entries), dtype=np.int32), np.diff(offsets))}
