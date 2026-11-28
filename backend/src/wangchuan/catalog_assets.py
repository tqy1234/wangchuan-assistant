"""Plan images from the site's observed manifest and static frontend rules."""
from __future__ import annotations

import sqlite3
from urllib.parse import urljoin, urlparse
from uuid import NAMESPACE_URL, uuid5

from .catalog_snapshots import portrait_overrides, skin_entries


def asset_url(value: str) -> str:
    url = urljoin("https://wcbk.top/", value)
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname != "wcbk.top" or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError("图片地址不属于已核对的百科来源")
    if not parsed.path.startswith(("/images/", "/assets/", "/api/jinge/wiki/media/")):
        raise ValueError("图片地址不在公开图片路径中")
    if any(segment in ("..", ".") for segment in parsed.path.split("/")):
        raise ValueError("图片地址包含异常路径")
    return url


def plan_assets(connection: sqlite3.Connection, snapshots: dict, by_id: dict, by_name: dict,
                include_cats: bool = False) -> dict:
    manifest = snapshots["images"]["data"]
    overrides = portrait_overrides(snapshots)
    counts = {"portrait": 0, "skin": 0, "cat": 0}
    warnings = []
    excluded = []

    def add(character_id, path, kind, skin_name, source_key):
        url = asset_url(path)
        identity = str(uuid5(NAMESPACE_URL, f"{character_id}|{url}"))
        connection.execute("""INSERT INTO visual_assets
            (id, character_id, source_snapshot_id, source_url, asset_kind, skin_name,
             page_type, status, verification_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', 'unverified')
            ON CONFLICT(character_id, source_url) DO NOTHING""",
            (identity, character_id, snapshots[source_key]["sha256"], url, kind, skin_name, "wiki_" + kind))
        counts[kind] += 1

    for source_id, filename in manifest["mingshi"].items():
        path = overrides.get(source_id)
        if path:
            source_key = "wiki-script"
        else:
            path = filename if filename.startswith("/") else "images/mingshi/" + filename
            source_key = "images"
        add(by_id[source_id], path, "portrait", None, source_key)
    if "wiki-script" not in snapshots:
        warnings.append("缺少前端图片覆盖规则，仅按图片清单建立主立绘候选")
    if "skin-script" not in snapshots:
        warnings.append("缺少皮肤目录快照，不能声明已覆盖页面全部皮肤")
    else:
        for skin in skin_entries(snapshots):
            character_id = by_name.get(skin["character_name"])
            if character_id is None:
                if skin["character_name"] in ("使君（男）", "使君（女）"):
                    excluded.append({"name": skin["character_name"], "skin": skin["skin_name"],
                                     "reason": "使君外观不属于名士目录"})
                else:
                    warnings.append(f"皮肤未关联名士：{skin['character_name']}／{skin['skin_name']}")
                continue
            folder = "pifu" if skin["filename"].startswith("pf_") else "zhaoying"
            path = skin["image"] or f"images/skin/{folder}/{skin['filename']}"
            add(character_id, path, "skin", skin["skin_name"], "skin-script")
    if include_cats:
        for source_id, filename in manifest.get("miao", {}).items():
            if source_id in by_id:
                path = filename if filename.startswith("/") else "images/miao/" + filename
                add(by_id[source_id], path, "cat", None, "images")
    return {"planned": counts, "warnings": warnings, "excluded_assets": excluded}
