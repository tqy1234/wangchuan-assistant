"""Download only planned public wiki images, keeping failed entries resumable."""
from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import struct
import tempfile
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .catalog_assets import asset_url

MAX_BYTES = 25 * 1024 * 1024


class WikiRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        asset_url(new_url)
        return super().redirect_request(request, fp, code, message, headers, new_url)


def inspect_image(raw: bytes) -> tuple[str, str, int, int, str]:
    width = height = 0
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) >= 33 and raw[12:16] == b"IHDR":
        extension, media_type = "png", "image/png"
        width, height = struct.unpack(">II", raw[16:24])
        if raw[-8:-4] != b"IEND":
            raise ValueError("PNG 缺少完整结束块")
    elif len(raw) >= 30 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        extension, media_type = "webp", "image/webp"
        if int.from_bytes(raw[4:8], "little") + 8 != len(raw):
            raise ValueError("WebP 文件长度不完整")
        if raw[12:16] == b"VP8X":
            width = int.from_bytes(raw[24:27], "little") + 1
            height = int.from_bytes(raw[27:30], "little") + 1
        elif raw[12:16] == b"VP8L" and raw[20] == 47:
            bits = int.from_bytes(raw[21:25], "little")
            width, height = (bits & 16383) + 1, ((bits >> 14) & 16383) + 1
        elif raw[12:16] == b"VP8 " and raw[23:26] == b"\x9d\x01\x2a":
            width = int.from_bytes(raw[26:28], "little") & 16383
            height = int.from_bytes(raw[28:30], "little") & 16383
    elif raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9"):
        extension, media_type = "jpg", "image/jpeg"
        offset = 2
        while offset + 4 <= len(raw):
            if raw[offset] != 255:
                break
            while offset < len(raw) and raw[offset] == 255:
                offset += 1
            marker = raw[offset]
            offset += 1
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            length = int.from_bytes(raw[offset:offset + 2], "big")
            if marker in (0xC0, 0xC1, 0xC2):
                height, width = struct.unpack(">HH", raw[offset + 3:offset + 7])
                break
            if length < 2:
                break
            offset += length
    else:
        raise ValueError("返回内容不是支持的 PNG、JPEG 或 WebP 图片")
    if not width or not height or width * height > 40_000_000:
        raise ValueError("图片尺寸无效或超过像素限制")
    verification = "header_only"
    try:
        from PIL import Image
    except ImportError:
        pass
    else:
        with Image.open(io.BytesIO(raw)) as image:
            if image.size != (width, height):
                raise ValueError("图片头部和解码尺寸不一致")
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
        verification = "decoded"
    return extension, media_type, width, height, verification


def fetch_image(url: str) -> bytes:
    request = Request(asset_url(url), headers={
        "User-Agent": "WangchuanPersonalCatalog/0.1", "Accept": "image/webp,image/png,image/jpeg",
        "Referer": "https://wcbk.top/",
    })
    opener = build_opener(WikiRedirects())
    chunks, size = [], 0
    with opener.open(request, timeout=30) as response:
        asset_url(response.url)
        while chunk := response.read(256 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError("图片超过单文件 25 MiB 限制")
            chunks.append(chunk)
    return b"".join(chunks)


def save_image(data_dir: Path, raw: bytes, digest: str, extension: str) -> str:
    relative = Path("assets/wiki") / digest[:2] / f"{digest}.{extension}"
    destination = data_dir / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise ValueError("本地图片哈希异常，未覆盖原文件")
        return relative.as_posix()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(destination)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    return relative.as_posix()


def download_assets(connection: sqlite3.Connection, data_dir: Path, limit: int | None = None) -> None:
    if limit is None:
        rows = list(connection.execute("SELECT * FROM visual_assets ORDER BY asset_kind, source_url"))
    else:
        rows = list(connection.execute("""SELECT * FROM visual_assets WHERE status != 'downloaded'
            ORDER BY CASE status WHEN 'queued' THEN 0 ELSE 1 END, asset_kind, source_url LIMIT ?""", (limit,)))
    with ThreadPoolExecutor(max_workers=3) as executor:
        pending = {executor.submit(prepare_asset, dict(row), data_dir): row for row in rows}
        try:
            for index, future in enumerate(as_completed(pending), 1):
                row = pending[future]
                try:
                    values = future.result()
                    connection.execute("""UPDATE visual_assets SET status='downloaded', relative_path=?,
                        sha256=?, width=?, height=?, byte_size=?, media_type=?, fetched_at=?,
                        error=NULL, verification_status=? WHERE id=?""", (*values, row["id"]))
                except Exception as exc:
                    connection.execute("UPDATE visual_assets SET status='failed', error=? WHERE id=?",
                                       (str(exc)[:1000], row["id"]))
                    print(f"图片未完成：{row['source_url']}：{exc}", flush=True)
                if index % 10 == 0 or index == len(rows):
                    print(f"图片处理进度 {index}/{len(rows)}", flush=True)
        except BaseException:
            for future in pending:
                future.cancel()
            raise


def prepare_asset(row: dict, data_dir: Path) -> tuple:
    raw = None
    if row["relative_path"]:
        existing = (data_dir / row["relative_path"]).resolve()
        if existing.is_relative_to(data_dir.resolve()) and existing.is_file():
            candidate = existing.read_bytes()
            if hashlib.sha256(candidate).hexdigest() == row["sha256"]:
                raw = candidate
    if raw is None:
        raw = fetch_image(row["source_url"])
    extension, media_type, width, height, verification = inspect_image(raw)
    digest = hashlib.sha256(raw).hexdigest()
    relative = save_image(data_dir, raw, digest, extension)
    return (relative, digest, width, height, len(raw), media_type,
            datetime.now(timezone.utc).isoformat(), verification)
