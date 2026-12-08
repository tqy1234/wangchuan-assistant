"""Local, reviewed knowledge with immutable SQLite snapshots; no implicit I/O providers."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock
from uuid import uuid4

from wangchuan_replay.analysis import KnowledgeFact


MAX_EXTRACTED_CLAIMS = 8
MAX_FACTS = 8
_UNSPECIFIED = frozenset(('', 'unknown', 'all', '*', '未知', '不限'))
DOCUMENT_STATUSES = frozenset(('success', 'metadata_only', 'restricted',
                               'tool_unavailable', 'error'))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _required(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{field} must be nonempty')
    return value.strip()


def _known(value: str) -> bool:
    return value.strip().casefold() not in _UNSPECIFIED


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


class SnapshotKnowledgeProvider:
    """Detached snapshot reader. Terms optionally filter by literal substring (OR).

    Query ranks matching facts, while an opaque query such as post_match_review
    still retrieves the snapshot. A different knowledge_version returns no facts.
    """

    def __init__(self, snapshot_id: str, facts: list[KnowledgeFact], terms=None, *, query=None):
        self.query = query
        self.version = snapshot_id
        self._facts = tuple(facts)
        if isinstance(terms, str):
            terms = (terms,)
        self._terms = tuple(_required(t, 'term').casefold() for t in (terms or ()))

    def retrieve(self, query: str, *, knowledge_version: str,
                 limit: int = MAX_FACTS) -> list[KnowledgeFact]:
        if knowledge_version != self.version:
            return []
        if type(limit) is not int or limit < 0:
            raise ValueError('limit must be a nonnegative integer')
        if not isinstance(query, str):
            raise ValueError('query must be text')
        facts = [f for f in self._facts if not self._terms or
                 any(term in f.text.casefold() for term in self._terms)]
        words = (self.query or query).casefold().split()
        facts.sort(key=lambda f: -sum(word in f.text.casefold() for word in words))
        return facts[:min(limit, MAX_FACTS)]


class KnowledgeStore:
    """Thread-safe local store. IDs are opaque strings; returned dicts are copies.

    Documents and claim text are append-only. Review decisions retain their full
    history, and snapshots copy eligible facts rather than joining mutable rows.
    Creating this store never registers sources or schedules network work.
    """

    def __init__(self, path):
        if str(path) != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._closed = False
        self._db = sqlite3.connect(str(path), timeout=5, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute('PRAGMA busy_timeout=5000')
        self._db.execute('PRAGMA journal_mode=WAL')
        self._db.execute('PRAGMA foreign_keys=ON')
        self._db.executescript('''
            CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY, platform TEXT NOT NULL, author_id TEXT NOT NULL,
                name TEXT NOT NULL, url TEXT NOT NULL, verified INTEGER NOT NULL,
                user_verified INTEGER NOT NULL, enabled INTEGER NOT NULL,
                verification_basis TEXT NOT NULL, created_at TEXT NOT NULL,
                UNIQUE(platform, author_id)
            );
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
                title TEXT NOT NULL, url TEXT NOT NULL, text TEXT NOT NULL,
                published_at TEXT, status TEXT NOT NULL, content_hash TEXT NOT NULL,
                previous_document_id TEXT REFERENCES documents(id), created_at TEXT NOT NULL,
                UNIQUE(source_id, url, content_hash)
            );
            CREATE TABLE IF NOT EXISTS claims (
                id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
                text TEXT NOT NULL, summary TEXT NOT NULL, mode TEXT NOT NULL,
                game_version TEXT NOT NULL, conditions TEXT NOT NULL, kind TEXT NOT NULL,
                status TEXT NOT NULL, origin_key TEXT NOT NULL, created_at TEXT NOT NULL,
                UNIQUE(document_id, origin_key)
            );
            CREATE TABLE IF NOT EXISTS claim_reviews (
                id TEXT PRIMARY KEY, claim_id TEXT NOT NULL REFERENCES claims(id),
                approve INTEGER NOT NULL, reviewer TEXT NOT NULL, mode TEXT NOT NULL,
                game_version TEXT NOT NULL, conditions TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS snapshots (
                snapshot_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                count INTEGER NOT NULL, mode TEXT NOT NULL, game_version TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS snapshot_facts (
                snapshot_id TEXT NOT NULL REFERENCES snapshots(snapshot_id),
                position INTEGER NOT NULL, fact_id TEXT NOT NULL, text TEXT NOT NULL,
                source_url TEXT NOT NULL, source_title TEXT NOT NULL,
                mode TEXT NOT NULL, game_version TEXT NOT NULL, conditions TEXT NOT NULL,
                kind TEXT NOT NULL, PRIMARY KEY(snapshot_id, position)
            );
        ''')

    @contextmanager
    def _transaction(self):
        with self._lock:
            if self._closed:
                raise RuntimeError('knowledge store is closed')
            # Serialize read/modify/write across independent store instances too.
            self._db.execute('BEGIN IMMEDIATE')
            try:
                yield self._db
            except BaseException:
                self._db.rollback()
                raise
            else:
                self._db.commit()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._db.close()
                self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def register_source(self, platform, author_id, name, url, verified=False) -> str:
        platform = _required(platform, 'platform')
        author_id = _required(author_id, 'author_id')
        name, url = _required(name, 'name'), _required(url, 'url')
        if type(verified) is not bool:
            raise ValueError('verified must be boolean')
        with self._transaction() as db:
            existing = db.execute('SELECT * FROM sources WHERE platform=? AND author_id=?',
                                  (platform, author_id)).fetchone()
            if existing:
                if verified:
                    db.execute('''UPDATE sources SET verified=1, user_verified=1,
                               enabled=1, verification_basis='user_verified' WHERE id=?''',
                               (existing['id'],))
                return existing['id']
            source_id = uuid4().hex
            db.execute('INSERT INTO sources VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (source_id, platform, author_id, name, url, int(verified),
                        int(verified), int(verified),
                        'user_verified' if verified else 'unverified', _now()))
            return source_id

    def _configure_source(self, source_id, *, enabled, verification_basis):
        """Used by the explicit default-source registry, without asserting verification."""
        with self._transaction() as db:
            if not db.execute('SELECT id FROM sources WHERE id=?', (source_id,)).fetchone():
                raise KeyError(source_id)
            db.execute('UPDATE sources SET enabled=?, verification_basis=? WHERE id=?',
                       (int(enabled), verification_basis, source_id))

    def sources(self) -> list[dict]:
        with self._transaction() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM sources ORDER BY rowid')]
        for row in rows:
            for key in ('verified', 'user_verified', 'enabled'):
                row[key] = bool(row[key])
        return rows

    def record_document(self, source_id, title, url, text, published_at=None,
                        status='success') -> str:
        if status not in DOCUMENT_STATUSES:
            raise ValueError('unsupported document status')
        title, url = _required(title, 'title'), _required(url, 'url')
        if text is None:
            text = ''
        if not isinstance(text, str):
            raise ValueError('text must be a string or None')
        if len(text.encode('utf-8')) > 1024 * 1024:
            raise ValueError('document exceeds 1 MiB text limit')
        if published_at is not None and not isinstance(published_at, str):
            raise ValueError('published_at must be a string or None')
        if status == 'success' and not text.strip():
            status = 'metadata_only'
        if status != 'success':
            text = ''  # Restricted/error/tool messages can never become knowledge.
        content_hash = _hash([title, text, published_at, status])
        with self._transaction() as db:
            if not db.execute('SELECT id FROM sources WHERE id=?', (source_id,)).fetchone():
                raise KeyError(source_id)
            existing = db.execute('''SELECT id FROM documents
                WHERE source_id=? AND url=? AND content_hash=?''',
                (source_id, url, content_hash)).fetchone()
            if existing:
                return existing['id']
            previous = db.execute('''SELECT id FROM documents WHERE source_id=? AND url=?
                                  ORDER BY rowid DESC LIMIT 1''', (source_id, url)).fetchone()
            document_id = uuid4().hex
            db.execute('INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (document_id, source_id, title, url, text, published_at, status,
                        content_hash, previous['id'] if previous else None, _now()))
            return document_id

    def documents(self) -> list[dict]:
        with self._transaction() as db:
            return [dict(r) for r in db.execute('SELECT * FROM documents ORDER BY rowid')]

    def _add_claim(self, db, document_id, text, mode, game_version, conditions, kind):
        text_value = _required(text, 'text')
        mode = _required(mode, 'mode')
        game_version = _required(game_version, 'game_version')
        if not isinstance(conditions, str):
            raise ValueError('conditions must be text')
        if kind not in ('opinion', 'mechanic'):
            raise ValueError('kind must be opinion or mechanic')
        document = db.execute('SELECT * FROM documents WHERE id=?', (document_id,)).fetchone()
        if document is None:
            raise KeyError(document_id)
        if document['status'] != 'success' or not document['text'].strip():
            raise ValueError('claims require a successful document with text')
        # The origin key remains fixed even when a reviewer changes applicability.
        origin_key = _hash([text, mode, game_version, conditions, kind])
        existing = db.execute('SELECT id FROM claims WHERE document_id=? AND origin_key=?',
                              (document_id, origin_key)).fetchone()
        if existing:
            return existing['id']
        claim_id = uuid4().hex
        summary = ' '.join(text_value.split())
        summary = summary if len(summary) <= 160 else summary[:159] + '…'
        db.execute('INSERT INTO claims VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (claim_id, document_id, text, summary, mode, game_version, conditions,
                    kind, 'pending', origin_key, _now()))
        return claim_id

    def add_claim(self, document_id, text, mode='target', game_version='unknown',
                  conditions='', kind='opinion') -> str:
        with self._transaction() as db:
            return self._add_claim(db, document_id, text, mode, game_version, conditions, kind)

    def extract_claims(self, document_id) -> list[dict]:
        """Propose at most eight verbatim paragraphs, never infer game mechanics.

        Excerpts over 2000 characters are skipped instead of truncating away
        qualifiers. Calling again does not reset reviewed decisions to pending.
        """
        with self._transaction() as db:
            document = db.execute('SELECT * FROM documents WHERE id=?', (document_id,)).fetchone()
            if document is None:
                raise KeyError(document_id)
            if document['status'] != 'success' or not document['text'].strip():
                return []
            ids = []
            for paragraph in re.split(r'\n\s*\n', document['text']):
                paragraph = paragraph.strip()
                if not paragraph or len(paragraph) > 2000:
                    continue
                claim_id = self._add_claim(db, document_id, paragraph,
                                           'target', 'unknown', '', 'opinion')
                if claim_id not in ids:
                    ids.append(claim_id)
                if len(ids) == MAX_EXTRACTED_CLAIMS:
                    break
            return [c for c in self._claims(db, 'pending') if c['id'] in ids]

    def _claims(self, db, status=None) -> list[dict]:
        sql = '''SELECT c.*, d.url AS source_url, d.title AS source_title,
                        d.source_id, d.content_hash AS document_content_hash
                 FROM claims c JOIN documents d ON c.document_id=d.id'''
        args = ()
        if status is not None:
            sql += ' WHERE c.status=?'
            args = (status,)
        rows = [dict(r) for r in db.execute(sql + ' ORDER BY c.rowid', args)]
        reviews = {}
        for review in db.execute('SELECT * FROM claim_reviews ORDER BY rowid'):
            item = dict(review)
            item['approve'] = bool(item['approve'])
            reviews.setdefault(item['claim_id'], []).append(item)
        for row in rows:
            row['reviews'] = reviews.get(row['id'], [])
        return rows

    def claims(self, status=None) -> list[dict]:
        if status not in (None, 'pending', 'approved', 'rejected'):
            raise ValueError('unsupported claim status')
        with self._transaction() as db:
            return self._claims(db, status)

    def review_claim(self, claim_id, approve, reviewer, mode='target',
                     game_version='unknown', conditions=None) -> None:
        reviewer = _required(reviewer, 'reviewer')
        mode, game_version = _required(mode, 'mode'), _required(game_version, 'game_version')
        if type(approve) is not bool:
            raise ValueError('approve must be boolean')
        if conditions is not None and not isinstance(conditions, str):
            raise ValueError('conditions must be text or None')
        with self._transaction() as db:
            claim = db.execute('SELECT * FROM claims WHERE id=?', (claim_id,)).fetchone()
            if claim is None:
                raise KeyError(claim_id)
            conditions = claim['conditions'] if conditions is None else conditions
            db.execute('INSERT INTO claim_reviews VALUES (?,?,?,?,?,?,?,?)',
                       (uuid4().hex, claim_id, int(approve), reviewer, mode,
                        game_version, conditions, _now()))
            db.execute('''UPDATE claims SET status=?, mode=?, game_version=?, conditions=?
                          WHERE id=?''',
                       ('approved' if approve else 'rejected', mode, game_version,
                        conditions, claim_id))

    @staticmethod
    def _eligible(claim, mode, game_version):
        if claim['mode'] not in (mode, 'all'):
            return False
        if claim['kind'] == 'mechanic':
            return (_known(mode) and _known(game_version) and _known(claim['conditions'])
                    and claim['mode'] == mode and claim['game_version'] == game_version)
        return claim['game_version'] in (game_version, 'unknown')

    def snapshot(self, mode='target', game_version='unknown') -> str:
        mode, game_version = _required(mode, 'mode'), _required(game_version, 'game_version')
        with self._transaction() as db:
            claims = [c for c in self._claims(db, 'approved')
                      if self._eligible(c, mode, game_version)]
            snapshot_id = 'knowledge_' + _hash([mode, game_version, [
                {k: c[k] for k in ('id', 'text', 'source_url', 'source_title', 'mode', 'game_version', 'conditions', 'kind')}
                for c in claims]])
            if db.execute('SELECT 1 FROM snapshots WHERE snapshot_id=?', (snapshot_id,)).fetchone():
                return snapshot_id
            db.execute('INSERT INTO snapshots VALUES (?,?,?,?,?)',
                       (snapshot_id, _now(), len(claims), mode, game_version))
            for position, claim in enumerate(claims):
                # The contract has no kind/conditions fields, so carry them in text.
                if claim['kind'] == 'opinion':
                    warning = ('；版本未知，适用性待核对' if claim['game_version'] == 'unknown' else '')
                    prefix = f"[观点提示；非机制硬规则{warning}]"
                else:
                    prefix = '[已审核机制]'
                text = (f"{prefix} 模式={claim['mode']}；版本={claim['game_version']}；"
                        f"条件={claim['conditions'] or '未注明，需人工判断适用性'}\n{claim['text']}")
                db.execute('INSERT INTO snapshot_facts VALUES (?,?,?,?,?,?,?,?,?,?)',
                           (snapshot_id, position, claim['id'], text, claim['source_url'],
                            claim['source_title'], claim['mode'], claim['game_version'],
                            claim['conditions'], claim['kind']))
            return snapshot_id

    def snapshots(self) -> list[dict]:
        with self._transaction() as db:
            return [dict(r) for r in db.execute('SELECT * FROM snapshots ORDER BY rowid')]

    def provider(self, snapshot_id, terms=None, *, query=None) -> SnapshotKnowledgeProvider:
        with self._transaction() as db:
            if not db.execute('SELECT snapshot_id FROM snapshots WHERE snapshot_id=?',
                              (snapshot_id,)).fetchone():
                raise KeyError(snapshot_id)
            facts = [KnowledgeFact(r['fact_id'], r['text'], r['source_url'], snapshot_id, True)
                     for r in db.execute('''SELECT * FROM snapshot_facts WHERE snapshot_id=?
                                           ORDER BY position''', (snapshot_id,))]
        return SnapshotKnowledgeProvider(snapshot_id, facts, terms, query=query)
