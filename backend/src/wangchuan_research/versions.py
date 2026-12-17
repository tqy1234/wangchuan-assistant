"""Auditable notices and human-confirmed battle intervals. All stored times are UTC."""
from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import hashlib
import re
import json
from uuid import uuid4

from .knowledge import KnowledgeStore
from .sources import SourceSyncService
from .versions_sources import OfficialAdapter, SOURCES, download, classify


class VersionBook:
    def __init__(self, directory: Path, *, clock=lambda: datetime.now(timezone.utc)):
        directory = Path(directory)
        directory.mkdir(exist_ok=True, parents=True)
        self.path = directory / "versions.sqlite3"
        self.clock = clock
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS battle_versions(
                    revision INTEGER PRIMARY KEY, version_id TEXT, server TEXT, mode TEXT,
                    effective_at TEXT, basis TEXT, changes TEXT, reviewed_at TEXT,
                    reviewed_seq INTEGER, official_number TEXT);
                CREATE TABLE IF NOT EXISTS version_assignments(
                    case_id TEXT, case_revision INTEGER, battle_version_id TEXT, basis TEXT,
                    timeline_revision TEXT, status TEXT,
                    UNIQUE(case_id, case_revision, timeline_revision, battle_version_id, status));
                CREATE TABLE IF NOT EXISTS notice_checks(
                    source TEXT, checked_at TEXT, latest TEXT, coverage TEXT, detail TEXT);
                CREATE TABLE IF NOT EXISTS notice_events(
                    seq INTEGER PRIMARY KEY, source TEXT, url TEXT, document_id TEXT,
                    fetched_at TEXT, kind TEXT, window TEXT);
            """)

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def notices(self):
        with self._db() as db:
            if not db.execute("SELECT 1 FROM notice_events").fetchone():
                return []
            return [dict(r) for r in db.execute("""
                SELECT e.*, d.title, d.published_at, d.text, d.content_hash, d.status
                FROM notice_events e JOIN documents d ON d.id=e.document_id
                ORDER BY d.published_at DESC, e.seq DESC""")]

    def checks(self):
        with self._db() as db:
            return [dict(row) for row in db.execute("""
                SELECT c.*, (SELECT MAX(checked_at) FROM notice_checks p
                    WHERE p.source=c.source AND p.coverage!='incomplete') AS last_success
                FROM notice_checks c WHERE rowid IN
                (SELECT MAX(rowid) FROM notice_checks GROUP BY source)""")]

    def sync_notices(self, source_id, *, fetch=download):
        url = SOURCES[source_id]
        with KnowledgeStore(self.path) as store:
            sid = store.register_source(source_id, source_id, source_id, url, verified=True)
            result = SourceSyncService(store, {source_id: OfficialAdapter(fetch)}).sync(sid)
            docs = {d["id"]: d for d in store.documents()}
        now = self.clock().astimezone(timezone.utc)
        added = revised = 0
        latest_battle = ""
        latest = ""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            for doc_id in result["document_ids"]:
                d = docs[doc_id]
                if d["url"] == url:
                    continue
                latest = max(latest, d["published_at"] or "")
                kind, window = classify(d)
                if kind in ("正式公告", "延期或撤回"):
                    latest_battle = max(latest_battle, d["published_at"] or "")
                old = db.execute("SELECT document_id FROM notice_events WHERE url=? ORDER BY seq DESC LIMIT 1",
                                 (d["url"],)).fetchone()
                if old and old[0] == doc_id:
                    continue
                added += int(not old)
                revised += int(bool(old))
                db.execute("INSERT INTO notice_events VALUES(NULL,?,?,?,?,?,?)",
                           (source_id, d["url"], doc_id, now.isoformat(), kind, window))
            if result["status"] != "success" or not latest:
                coverage = "incomplete"
            elif not latest_battle or not timedelta(0) <= now - datetime.fromisoformat(latest_battle) <= timedelta(days=7):
                coverage = "stale"
            else:
                coverage = "fresh"
            db.execute("INSERT INTO notice_checks VALUES(?,?,?,?,?)",
                       (source_id, now.isoformat(), latest, coverage, result["detail"]))
        return dict(added=added, revised=revised, coverage=coverage, latest=latest,
                    detail=result["detail"])

    @staticmethod
    def _timeline(db, server, mode):
        return [dict(r) for r in db.execute("""
            SELECT * FROM battle_versions WHERE server=? AND mode=? AND revision IN
            (SELECT MAX(revision) FROM battle_versions GROUP BY version_id)
            ORDER BY effective_at""", (server, mode))]

    def timeline(self, server, mode):
        with self._db() as db:
            return self._timeline(db, server, mode)

    def confirm(self, server, mode, effective_at, basis, *, changes=(), version_id=None,
                official_number=""):
        """Attest actual game state, including reviewed source revisions. No forecast inputs."""
        start = _utc(effective_at)
        now = self.clock().astimezone(timezone.utc).isoformat()
        if start > now or not all(isinstance(s, str) and s.strip() for s in (server, mode, basis)):
            raise ValueError("请填写区服、玩法、已实际生效的时间和游戏内核实依据")
        if isinstance(changes, str) or not all(isinstance(c, str) and c.strip() for c in changes):
            raise ValueError("请逐条填写已核实的变更")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            timeline = self._timeline(db, server, mode)
            if version_id and not any(r["version_id"] == version_id for r in timeline):
                raise ValueError("此版本不在当前区服和玩法")
            if any(r["effective_at"] == start and r["version_id"] != version_id for r in timeline):
                raise ValueError("该时刻已有版本，请选择更正")
            version_id = version_id or uuid4().hex
            seq = db.execute("SELECT COALESCE(MAX(seq),0) FROM notice_events").fetchone()[0]
            db.execute("INSERT INTO battle_versions VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                       (version_id, server, mode, start, basis.strip(),
                        json.dumps(list(changes), ensure_ascii=False), now, seq, official_number))
        return version_id

    def resolve(self, server, mode, start, end, *, current=False):
        try:
            start, end = _utc(start), _utc(end)
        except (ValueError, TypeError, OverflowError):
            return _pending("对局时间缺失或无时区")
        now = self.clock().astimezone(timezone.utc).isoformat()
        if not server or not mode or end < start or end > now:
            return _pending("区服、玩法或时间范围待核")
        with self._db() as db:
            db.execute("BEGIN")
            timeline = self._timeline(db, server, mode)
            past = [r for r in timeline if r["effective_at"] <= start]
            if not past:
                return _pending("没有已核实的生效版本")
            r = past[-1]
            if any(start < item["effective_at"] <= end for item in timeline):
                return _pending("采集时段跨越版本边界")
            if current:
                if r != timeline[-1]:
                    return _pending("历史版本，不能用于当前推荐")
            pending = db.execute("""
                SELECT kind FROM notice_events WHERE seq IN
                (SELECT MAX(seq) FROM notice_events GROUP BY url)
                AND (seq>? OR window>?) AND COALESCE(NULLIF(window,''), fetched_at)<=?
                AND (window='' OR window>=? OR EXISTS (
                    SELECT 1 FROM notice_events old WHERE old.url=notice_events.url
                        AND old.seq<notice_events.seq))
                AND (kind IN ('正式公告','延期或撤回','正文缺失')
                     OR (kind='前瞻' AND window!='')) LIMIT 1""",
                (r["reviewed_seq"], r["reviewed_at"], now if current else end, r["effective_at"])).fetchone()
            if pending:
                return _pending(f"时效待核，{pending[0]}需核实实际生效情况")
            if current:
                last = db.execute("""
                    SELECT MAX(checked_at) FROM notice_checks WHERE coverage='fresh'
                    AND rowid IN (SELECT MAX(rowid) FROM notice_checks GROUP BY source)
                    AND checked_at<=?""", (now,)).fetchone()[0]
                checked = max(last or "", r["reviewed_at"])
                if not timedelta(0) <= datetime.fromisoformat(now) - datetime.fromisoformat(
                        checked) <= timedelta(hours=1):
                    return _pending("时效待核，距上次有效核实已超过 60 分钟")
        fingerprint = hashlib.sha256(json.dumps(r, sort_keys=True).encode()).hexdigest()
        return dict(status="verified", version_id=r["version_id"], reason="",
                    fingerprint=fingerprint, revision=r["revision"],
                    official_number=r["official_number"], effective_at=r["effective_at"],
                    changes=json.loads(r["changes"]) if current or r["reviewed_at"] <= end else [])

    @staticmethod
    def balance(notice, pool=()):
        rows = []
        subject = ""
        number = r"([+-]?\d+(?:\.\d+)?[%％]?)"
        for paragraph, text in enumerate(notice["text"].splitlines(), 1):
            target = re.search("【([^】]+)】", text)
            if target:
                subject = target[1]
            image = "图片待核" in text
            categories = ("金戈|规则|回合", "名士|技能|伤害|攻击|防御|暴击|效果|治疗",
                          "灵器|名士猫", "禁用|禁选|Ban|BP", "修复|热修")
            priority = next((i for i, regex in enumerate(categories)
                             if re.search(regex, text, re.I)), len(categories))
            if not image and priority == len(categories):
                continue
            pairs = re.findall(r"(?:从|由)\s*" + number +
                               r"\s*(?:提升至|提高至|降至|降低至|调整为|改为|变为|至|→)\s*" + number, text)
            old = "、".join(a for a, _ in pairs) or "旧值未披露"
            new = "、".join(b for _, b in pairs) or "、".join(
                re.findall(r"(?:调整为|提升至|降至|改为|变为)\s*" + number, text))
            rows.append(dict(object=subject or "范围见原文", old=old, new=new or "见原文",
                             in_pool=not image and any(n and n in subject + text for n in pool),
                             paragraph=paragraph, text=text, url=notice["url"], priority=priority,
                             status="图片待核" if image else notice["kind"] + " · 待核实"))
        return sorted(rows, key=lambda r: (not r["in_pool"], r["priority"]))

    def preview(self, cases, server, mode):
        """Audit the observed intervals of reviewed cases, never their import timestamps."""
        rows = []
        jobs = self.path.with_name("jobs.sqlite3")
        proofs = {}
        if jobs.is_file():
            with closing(sqlite3.connect(jobs.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                proofs = {key: json.loads(value) for key, value in db.execute(
                    "SELECT key,value FROM settings WHERE key LIKE 'coach-confirm:%'")}
        for item in cases.list_cases():
            case_id = item["case_id"]
            report = cases.report(case_id)
            proof = proofs.get(f"coach-confirm:{case_id}:{report['revision']}", {})
            if (item["mode"] != mode or report["revision"] != item["revision"]
                    or not proof.get("confirmed_at") or proof.get("server") != server):
                result = _pending("请先在 BP 教练核实本修订的区服、玩法与局界")
            else:
                result = self.resolve(server, mode, report["started_at"], report["ended_at"])
            rows.append(dict(case_id=case_id, case_revision=item["revision"], **result))
        with self._db() as db:
            db.executemany("INSERT OR IGNORE INTO version_assignments VALUES(?,?,?,?,?,?)",
                           [(r["case_id"], r["case_revision"], r["version_id"],
                             r.get("effective_at", r["reason"]), r["fingerprint"], r["status"]) for r in rows])
        return rows


def _utc(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("时间必须带时区")
    return dt.astimezone(timezone.utc).isoformat()


def _pending(reason):
    return dict(status="pending", reason=reason, version_id="", fingerprint="", changes=[])
