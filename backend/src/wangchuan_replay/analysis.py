"""Ports for optional grounded analysis. This module never calls a provider."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from copy import deepcopy
from typing import Protocol
from .records import digest


@dataclass(frozen=True)
class KnowledgeFact:
    fact_id: str
    text: str
    source: str
    version: str
    reviewed: bool = False


class KnowledgeProvider(Protocol):
    def retrieve(self, query: str, *, knowledge_version: str, limit: int = 8) -> list[KnowledgeFact]: ...


class InferenceProvider(Protocol):
    def analyze(self, context: dict, facts: list[KnowledgeFact], *, request_id: str) -> dict: ...


class NoKnowledge:
    def retrieve(self, query: str, *, knowledge_version: str, limit: int = 8) -> list[KnowledgeFact]:
        return []


def analysis_context(report: dict, *, knowledge_version="unconfigured", roster_snapshot_id=None) -> dict:
    """Explicit allowlist: no credentials, database paths or player display names."""
    matches = []
    for r in report["records"]:
        matches.append({k: r[k] for k in ("record_key", "revision", "lifecycle", "boundary_status",
                         "mode", "lineup", "bans", "picks", "result", "missing", "warnings")})
        matches[-1]["evidence"] = [{k: e[k] for k in ("frame_id", "sha256", "sequence", "page_hint", "available")}
                                   for e in r["evidence"]]
    context = {"kind": "replay-analysis-context", "schema_version": 1,
               "session_id": report["session_id"], "source_report_revision": report["revision"],
               "source_report_sha256": report["content_sha256"],
               "knowledge_version": knowledge_version, "roster_snapshot_id": roster_snapshot_id,
               "purpose": "post_match_review", "matches": matches, "knowledge_facts": [],
               "instructions": "引用record_key和frame_id；候选、确认、未知分开；不猜胜负、练度或克制；不从终态倒推逐手。"}
    context["context_sha256"] = digest(context)
    return context


def validate_analysis(result: dict, context: dict) -> None:
    if result.get("context_sha256") != context["context_sha256"]:
        raise ValueError("analysis is stale or belongs to another snapshot")
    known = {m["record_key"] for m in context["matches"]}
    if not isinstance(result.get("claims"), list):
        raise ValueError("analysis claims required")
    for claim in result["claims"]:
        if claim.get("record_key") not in known or not isinstance(claim.get("text"), str):
            raise ValueError("analysis must reference a known record")
        frames = {e['frame_id'] for m in context['matches'] if m['record_key'] == claim['record_key']
                  for e in m['evidence']}
        facts = {f['fact_id'] for f in context.get('knowledge_facts', [])}
        if not set(claim.get('evidence_frame_ids', [])) <= frames or not set(claim.get('knowledge_fact_ids', [])) <= facts:
            raise ValueError('analysis cites unknown evidence or knowledge')
    # Validation binds provenance; it does not establish truth or apply conclusions to records.


def prepare_analysis(report: dict, *, knowledge: KnowledgeProvider | None = None,
                     knowledge_version='unconfigured', roster_snapshot_id=None) -> dict:
    """Explicit preparation outside capture. Only reviewed, versioned knowledge enters."""
    context = analysis_context(report, knowledge_version=knowledge_version,
                               roster_snapshot_id=roster_snapshot_id)
    provider = knowledge or NoKnowledge()
    facts = provider.retrieve('post_match_review', knowledge_version=knowledge_version, limit=8)
    eligible = [f for f in facts if f.reviewed and f.source and f.version == knowledge_version][:8]
    if len({f.fact_id for f in eligible}) != len(eligible):
        raise ValueError('duplicate knowledge fact IDs')
    context['knowledge_facts'] = [asdict(f) for f in eligible]
    context.pop('context_sha256')
    context['context_sha256'] = digest(context)
    return context


def run_analysis(context: dict, provider: InferenceProvider) -> dict:
    """User-triggered optional inference. Providers are injected; none is configured by default."""
    checked = dict(context)
    expected = checked.pop('context_sha256')
    if digest(checked) != expected:
        raise ValueError('analysis context changed')
    facts = [KnowledgeFact(**f) for f in context.get('knowledge_facts', [])]
    result = provider.analyze(deepcopy(context), facts, request_id=expected)
    validate_analysis(result, context)
    return result
