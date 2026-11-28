"""Read audited source files as data, never execute downloaded JavaScript."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

EXPECTED = {
    "mingshi-index": ("wcbk-audit-mingshi-index.json", "ef025a04c46387b0d0fd49bea1a30f610757eb4b969e51ad774c15f9e2258b5c", "api/jinge/wiki/public/mingshi-index.json"),
    "mingshi": ("wcbk-audit-mingshi.json", "1d6141aac9dda75164ff3ad893345769d2acd02dc81c98ddc22370974757a49c", "api/jinge/wiki/public/mingshi.json"),
    "images": ("wcbk-audit-images-manifest.json", "2761c29af06ca8eeb028614f6888954be8de611315abd462b9cc66c0274df51d", "api/jinge/wiki/public/images-manifest.json"),
    "lingshi": ("wcbk-audit-lingshi.json", "de9c4badf677df26983835ed86f987ff735126b416ae867b44368995ac515213", "api/jinge/wiki/public/lingshi.json"),
    "lingqi": ("wcbk-audit-lingqi.json", "146d271c9baa980cdb11360e030444bbafdd2f3921ccfb543e25b8136a250d7a", "data/lingqi.json"),
    "meta": ("wcbk-audit-meta.json", "7514626037ce82e64619214a58d4fde6f0e907df51443c99a0167a01826125a8", "api/jinge/wiki/public/meta.json"),
}


def load_snapshots(directory: Path) -> dict:
    result = {}
    for key, (filename, expected_hash, source_path) in EXPECTED.items():
        path = directory / filename
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError(f"来源文件过大：{filename}")
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != expected_hash:
            raise ValueError(f"快照哈希与审计不符：{filename}；未导入，请先核对新版本来源")
        result[key] = {"raw": raw, "sha256": digest, "filename": filename,
                       "source_url": "https://wcbk.top/" + source_path,
                       "data": json.loads(raw), "acquired_at": "2026-11-26"}
    for key, filename in (("wiki-script", "wcbk-wiki-884cb1a1.js"), ("skin-script", "wcbk-skinCatalog.js")):
        path = directory / filename
        if not path.is_file():
            continue
        if path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError(f"前端来源文件过大：{filename}")
        raw = path.read_bytes()
        remote_name = {"wiki-script": "wiki-884cb1a1.js", "skin-script": "skinCatalog-26c5c38c.js"}[key]
        result[key] = {"raw": raw, "sha256": hashlib.sha256(raw).hexdigest(),
                       "filename": filename, "source_url": f"https://wcbk.top/assets/{remote_name}",
                       "data": raw.decode("utf-8"), "acquired_at": "2026-11-26"}
    validate_snapshots(result)
    return result


def validate_snapshots(snapshots: dict) -> None:
    index = snapshots["mingshi-index"]["data"]
    details = snapshots["mingshi"]["data"]
    def ids(rows):
        values = [str(row["id"]) for row in rows]
        if len(values) != len(set(values)):
            raise ValueError("名士来源存在重复 ID")
        return set(values)
    if len(index) != 146 or ids(index) != ids(details):
        raise ValueError("名士索引和详情覆盖不一致")
    if set(snapshots["images"]["data"]["mingshi"]) != ids(index):
        raise ValueError("主立绘清单未完整覆盖名士索引")
    if len({row["name"] for row in index}) != len(index):
        raise ValueError("名士名称不唯一，皮肤映射需要先核对")
    if len(snapshots["lingshi"]["data"]) != 87 or len(snapshots["lingqi"]["data"]) != 26:
        raise ValueError("灵器或九世灵数量与已审计快照不符")
    for key, field in (("lingshi", "id"), ("lingqi", "suitid")):
        rows = snapshots[key]["data"]
        if len({str(row[field]) for row in rows}) != len(rows):
            raise ValueError(f"{key} 来源实体 ID 不唯一，未静默合并")
    if any(not row.get("name") or not isinstance(row.get("skills"), list) for row in details):
        raise ValueError("名士详情缺少姓名或技能列表")


def portrait_overrides(snapshots: dict) -> dict[str, str]:
    script = snapshots.get("wiki-script", {}).get("data", "")
    return dict(re.findall(r'if\(String\(\w+\)===`(\d+)`\)return \w+\(`(images/mingshi/[^`]+)`\)', script))


def skin_entries(snapshots: dict) -> list[dict]:
    script = snapshots.get("skin-script", {}).get("data", "")
    matches = re.findall(r'\{mingshi:`([^`]+)`,name:`([^`]+)`,file:`([^`]+)`([^{}]*)\}', script)
    if len(matches) != len(re.findall(r'mingshi:', script)):
        raise ValueError("皮肤目录格式变化，未完整解析，需重新核对来源")
    result = []
    for character_name, skin_name, filename, extra in matches:
        override = re.search(r'image:`([^`]+)`', extra)
        result.append({"character_name": character_name, "skin_name": skin_name,
                       "filename": filename, "image": override.group(1) if override else None})
    return result
