"""Explicit source synchronization through supplied tools, with no HTTP/media fallback."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from typing import Iterable, Mapping, Protocol

from .knowledge import DOCUMENT_STATUSES, KnowledgeStore


@dataclass(frozen=True)
class SourceReadResult:
    """One text document or an explicit unavailable/restricted metadata record.

    Non-success text is discarded by the store. Adapters must use authorized text
    tools only; media download/transcription and HTTP fallbacks are not provided.
    """

    status: str
    title: str = ''
    url: str = ''
    text: str = ''
    published_at: str | None = None
    detail: str = ''


class SourceAdapter(Protocol):
    def read(self, source: dict) -> SourceReadResult | Iterable[SourceReadResult]:
        """Read text or report tool_unavailable/metadata_only/restricted explicitly."""
        ...


class SourceToolUnavailable(RuntimeError):
    """An adapter can report that its actual connected tool is unavailable."""


class SourceSyncService:
    """Manual sync boundary. Construction and job inspection never call adapters.

    sync returns source_id/status/document_ids/pending_claim_ids/detail. Mixed
    outcomes return partial_success; documents retain their individual statuses.
    """

    def __init__(self, store: KnowledgeStore,
                 adapters: Mapping[str, SourceAdapter] | None = None):
        self.store = store
        self.adapters = dict(adapters or {})

    def sync(self, source_id) -> dict:
        source = next((s for s in self.store.sources() if s['id'] == source_id), None)
        if source is None:
            raise KeyError(source_id)
        if not source['enabled']:
            return self._save(source, [SourceReadResult(
                'metadata_only', detail='source_unverified: awaiting explicit source verification')])
        adapter = self.adapters.get(source['platform'])
        if adapter is None:
            return self._save(source, [SourceReadResult(
                'tool_unavailable', detail='No connected text-reading adapter is configured')])
        try:
            results = adapter.read(dict(source))
            results = [results] if isinstance(results, SourceReadResult) else list(islice(results, 33))
            if len(results) > 32:
                raise ValueError('adapter exceeded 32 documents per sync')
            for result in results:
                if (not isinstance(result, SourceReadResult)
                        or not isinstance(result.status, str)
                        or result.status not in DOCUMENT_STATUSES
                        or any(not isinstance(value, str) for value in
                               (result.title, result.url, result.detail))
                        or (result.text is not None and not isinstance(result.text, str))
                        or (result.published_at is not None
                            and not isinstance(result.published_at, str))):
                    raise ValueError('adapter must return valid text SourceReadResult records')
        except SourceToolUnavailable:
            results = [SourceReadResult('tool_unavailable', detail='Connected text tool unavailable')]
        except Exception as exc:
            results = [SourceReadResult('error', detail=f'adapter_error: {type(exc).__name__}')]
        if not results:
            results = [SourceReadResult('metadata_only', detail='No readable text documents returned')]
        return self._save(source, results)

    def _save(self, source, results) -> dict:
        document_ids, claim_ids, statuses, details = [], [], [], []
        for result in results:
            status = result.status
            if status == 'success' and (not isinstance(result.text, str) or not result.text.strip()):
                status = 'metadata_only'
            document_id = self.store.record_document(
                source['id'], result.title or source['name'], result.url or source['url'],
                result.text, published_at=result.published_at, status=status)
            if document_id not in document_ids:
                document_ids.append(document_id)
            if status == 'success':
                for claim in self.store.extract_claims(document_id):
                    if claim['id'] not in claim_ids:
                        claim_ids.append(claim['id'])
            statuses.append(status)
            if result.detail:
                details.append(result.detail)
        unique = set(statuses)
        if len(unique) == 1:
            status = statuses[0]
        elif 'success' in unique:
            status = 'partial_success'
        else:
            status = next(s for s in ('error', 'restricted', 'tool_unavailable', 'metadata_only')
                          if s in unique)
        return {'source_id': source['id'], 'status': status,
                'document_ids': document_ids, 'pending_claim_ids': claim_ids,
                'detail': '; '.join(details)}

    def job_spec(self, source_id, *, interval_seconds=86400) -> dict:
        """Return inert scheduler configuration. A host must explicitly run sync."""
        if type(interval_seconds) is not int or interval_seconds <= 0:
            raise ValueError('interval_seconds must be a positive integer')
        if not any(s['id'] == source_id for s in self.store.sources()):
            raise KeyError(source_id)
        return {'source_id': source_id, 'interval_seconds': interval_seconds,
                'enabled': False, 'operation': 'sync'}

    def register_defaults(self) -> dict[str, str]:
        return register_defaults(self.store)


def register_defaults(store: KnowledgeStore) -> dict[str, str]:
    """Register user-specified identities locally, without verification/network calls.

    嘉期如梦 was user-verified. 蝴蝶君_ / 3734 is only a candidate public
    author link, not independent proof of identity; it stays disabled unless the
    user has explicitly verified it. XHS is a keyword source, not a verified author.
    """
    jiaqi = store.register_source('bilibili', '1742446719', '嘉期如梦',
                                 'https://space.bilibili.com/1742446719', verified=True)
    butterfly = store.register_source('bilibili', '3734', '蝴蝶君_',
                                     'https://space.bilibili.com/3734')
    xhs = store.register_source('xiaohongshu', 'keyword:忘川金戈,金戈攻略', '小红书：忘川金戈 / 金戈攻略',
                               'https://www.xiaohongshu.com/search_result?keyword=%E5%BF%98%E5%B7%9D%E9%87%91%E6%88%88')
    sources = {s['id']: s for s in store.sources()}
    if not sources[butterfly]['verified']:
        store._configure_source(butterfly, enabled=False, verification_basis='public_author_link')
    if not sources[xhs]['verified']:
        store._configure_source(xhs, enabled=True, verification_basis='keyword')
    return {'jiaqi': jiaqi, 'butterfly': butterfly, 'xhs': xhs}
