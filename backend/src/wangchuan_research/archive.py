"""Read-only Mac snapshots. The archive ID is a content-addressed manifest path."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory


RESEARCH = ("analysis", "cases", "feedback", "jobs", "knowledge")
EXCLUDED = ["Windows 未回传记录及人工结果", "未索引媒体、外部素材、派生裁图及缓存"]


@dataclass(frozen=True)
class Scope:
    data: Path
    research: Path | None = None


@dataclass(frozen=True)
class Plan:
    scope: Scope
    manifest: dict
    new_bytes: int
    uncovered: list[str]


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _encode(manifest):
    return json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _open(path, *, frozen=False):
    mode = "?mode=ro&immutable=1" if frozen else "?mode=ro"
    return closing(sqlite3.connect(path.absolute().as_uri() + mode, uri=True))


def _validate_item(item, media):
    name = item["path"]
    if not re.fullmatch(r"[a-f0-9]{64}", item["sha256"]) or type(item["size"]) is not int or item["size"] <= 0:
        raise ValueError("对象摘要或长度无效")
    if media:
        if not re.fullmatch(r"evidence/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+[.](?:png|jpe?g)", name, re.I):
            raise ValueError("非法媒体路径")
    elif name != "assistant.db" and name not in {"research/" + n + ".sqlite3" for n in (*RESEARCH, "versions")}:
        raise ValueError("非法数据库路径")


def _safe(root, name):
    path = root / name
    if path.resolve() != root.resolve() / name or path.is_symlink():
        raise ValueError("不接受符号链接或越界路径")
    return path


def _snapshot(source, dest):
    if source.is_symlink() or not source.is_file() or source.stat().st_size == 0:
        raise ValueError("数据库缺失或路径无效")
    with _open(source) as live, closing(sqlite3.connect(dest)) as db:
        live.backup(db)
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA secure_delete=ON")
        if source.name == "assistant.db":
            db.execute("DELETE FROM collector_devices")
            db.execute("DELETE FROM collector_pairings")
        elif source.name == "jobs.sqlite3":
            db.execute("DELETE FROM settings WHERE key LIKE 'media:%'")
        db.commit()
        db.execute("VACUUM")


def _check(databases):
    for name, path in databases.items():
        with _open(path, frozen=True) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise ValueError("数据库完整性检查失败")
            if name in ("assistant.db", "research/jobs.sqlite3") and db.execute(
                    "SELECT 1 FROM jobs WHERE status='running'").fetchone():
                raise ValueError("请先停止运行中的任务")
    with _open(databases["assistant.db"], frozen=True) as db:
        if db.execute("SELECT 1 FROM capture_sessions WHERE status IN ('receiving','running','reconnecting','stopping')").fetchone():
            raise ValueError("请先结束运行中的会话")
        if db.execute("SELECT 1 FROM collector_devices UNION ALL SELECT 1 FROM collector_pairings").fetchone():
            raise ValueError("快照中仍有配对授权")
    if len(databases) == 1:
        return
    with _open(databases["research/cases.sqlite3"], frozen=True) as db:
        revisions = set(db.execute("SELECT case_id, revision FROM research_case_versions"))
        if not revisions.issuperset(db.execute("SELECT case_id, revision FROM research_cases")):
            raise ValueError("当前案例修订不存在")
    for name, table in (("feedback", "research_feedback"), ("versions", "version_assignments")):
        path = databases.get("research/" + name + ".sqlite3")
        if path:
            with _open(path, frozen=True) as db:
                if not revisions.issuperset(db.execute(f"SELECT case_id, case_revision FROM {table}")):
                    raise ValueError("跨库引用的案例修订不存在")
                if name == "versions" and db.execute(
                        "SELECT 1 FROM version_assignments WHERE battle_version_id<>'' "
                        "AND battle_version_id NOT IN (SELECT version_id FROM battle_versions)").fetchone():
                    raise ValueError("归属引用的版本不存在")


def _inventory(path):
    with _open(path, frozen=True) as db:
        media = [dict(id=i, path=p, sha256=h, size=n, type=t) for i, p, h, n, t in db.execute(
            "SELECT id,relative_path,sha256,byte_size,media_type FROM evidence ORDER BY id")]
        frames = [dict(frame_id=i, session_id=s, evidence_id=e, sha256=h) for i, s, e, h in db.execute(
            "SELECT f.id,f.session_id,f.evidence_id,e.sha256 FROM capture_frames f "
            "JOIN evidence e ON e.id=f.evidence_id ORDER BY f.id")]
        return media, frames


@contextmanager
def _prepare(scope):
    with TemporaryDirectory() as scratch:
        paths = {"assistant.db": scope.data / "assistant.db"}
        uncovered = EXCLUDED.copy()
        if scope.research:
            for name in (*RESEARCH, "versions"):
                source = scope.research / (name + ".sqlite3")
                if name == "versions" and not source.exists():
                    uncovered.append("尚无独立版本库")
                    continue
                paths["research/" + source.name] = source
        else:
            uncovered.append("未选择研究库")
        objects, databases = {}, []
        for name, source in paths.items():
            dest = Path(scratch) / source.name
            _snapshot(source, dest)
            sha = _digest(dest)
            objects[sha] = dest
            databases.append(dict(path=name, sha256=sha, size=dest.stat().st_size, type="application/sqlite3"))
        _check({item["path"]: objects[item["sha256"]] for item in databases})
        media, frames = _inventory(Path(scratch) / "assistant.db")
        missing = []
        for item in media:
            _validate_item(item, True)
            path = _safe(scope.data, item["path"])
            if not _matches(path, item["sha256"]) or path.stat().st_size != item["size"]:
                missing.append(item["path"])
            else:
                objects[item["sha256"]] = path
        yield dict(version=1, databases=databases, media=media, frames=frames,
                   uncovered=uncovered, missing=missing), objects


def _matches(path, sha):
    return path.is_file() and _digest(path) == sha


def plan_archive(scope: Scope, target: Path | None = None) -> Plan:
    with _prepare(scope) as (manifest, objects):
        size = sum(path.stat().st_size for sha, path in objects.items()
                   if target is None or not _matches(_safe(target, "objects/" + sha), sha))
        return Plan(scope, manifest, size, manifest["uncovered"])


def archive(plan: Plan, target: Path) -> Path:
    with _prepare(plan.scope) as (manifest, objects):
        if manifest["missing"]:
            raise ValueError("缺失或损坏原图，不能归档")
        if manifest != plan.manifest:
            raise ValueError("资料已变更，请重新预览")
        if target.is_symlink() or any(target.resolve().is_relative_to(p.resolve())
                                      for p in (plan.scope.data, plan.scope.research) if p):
            raise ValueError("归档目标须独立于源目录")
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = _safe(target, "objects")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target) as tmp:
            for sha, path in objects.items():
                dest = _safe(directory, sha)
                if not _matches(dest, sha):
                    staged = Path(tmp) / sha
                    shutil.copyfile(path, staged)
                    if _digest(staged) != sha:
                        raise ValueError("原图校验失败")
                    staged.replace(dest)
            data = _encode(manifest)
            archive_id = target / (hashlib.sha256(data).hexdigest() + ".json")
            staged = Path(tmp) / "manifest"
            staged.write_bytes(data)
            staged.replace(archive_id)
            return archive_id


def _read(archive_id):
    if archive_id.is_symlink():
        raise ValueError("非法清单路径")
    data = archive_id.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if archive_id.name != sha + ".json":
        raise ValueError("清单校验失败")
    manifest = json.loads(data)
    if manifest["version"] != 1 or manifest["missing"] or data != _encode(manifest):
        raise ValueError("无效或不完整的清单")
    names = set()
    for group in ("databases", "media"):
        for item in manifest[group]:
            _validate_item(item, group == "media")
            if item["path"].casefold() in names:
                raise ValueError("重复路径")
            names.add(item["path"].casefold())
    return manifest


def verify(archive_id: Path) -> dict:
    manifest = _read(archive_id)
    verified = set()
    for item in manifest["databases"] + manifest["media"]:
        path = _safe(archive_id.parent, "objects/" + item["sha256"])
        if not _matches(path, item["sha256"]) or path.stat().st_size != item["size"]:
            raise ValueError("对象校验失败")
        verified.add(item["sha256"])
    databases = {i["path"]: archive_id.parent / "objects" / i["sha256"] for i in manifest["databases"]}
    _check(databases)
    if _inventory(databases["assistant.db"]) != (manifest["media"], manifest["frames"]):
        raise ValueError("原图清单与数据库不一致")
    return dict(manifest_sha256=archive_id.stem, target=archive_id.parent.name, verified_objects=len(verified),
                verified_at=datetime.now(timezone.utc).isoformat(), failed=[], restored=False)


def restore(archive_id: Path, empty_dir: Path) -> dict:
    receipt = verify(archive_id)
    manifest = _read(archive_id)
    if empty_dir.is_symlink():
        raise ValueError("非法恢复目录")
    empty_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(empty_dir.iterdir()):
        raise ValueError("恢复目录必须为空")
    for item in manifest["databases"] + manifest["media"]:
        dest = empty_dir / item["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as output, (archive_id.parent / "objects" / item["sha256"]).open("rb") as stream:
            shutil.copyfileobj(stream, output)
        if _digest(dest) != item["sha256"]:
            raise ValueError("恢复校验失败")
    _check({i["path"]: empty_dir / i["path"] for i in manifest["databases"]})
    return dict(receipt, restored=True)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Mac 证据与研究资料离线归档")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "archive"):
        sub = commands.add_parser(name)
        sub.add_argument("--data", type=Path, required=True)
        sub.add_argument("--research", type=Path)
        sub.add_argument("--target", type=Path, required=True)
        if name == "archive":
            sub.add_argument("--paused", action="store_true", required=True, help="确认已暂停所有写入")
    for name in ("verify", "restore"):
        sub = commands.add_parser(name)
        sub.add_argument("archive_id", type=Path)
        if name == "restore":
            sub.add_argument("empty_dir", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command in ("plan", "archive"):
            plan = plan_archive(Scope(args.data, args.research), args.target)
            result = dict(plan.manifest, new_bytes=plan.new_bytes, free_bytes=shutil.disk_usage(
                next(p for p in (args.target, *args.target.parents) if p.exists())).free)
            if args.command == "archive":
                path = archive(plan, args.target)
                result = dict(verify(path), archive_id=str(path), uncovered=plan.uncovered)
        elif args.command == "verify":
            result = verify(args.archive_id)
        else:
            result = restore(args.archive_id, args.empty_dir)
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(json.dumps(dict(failed=[reason], restored=False), ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
