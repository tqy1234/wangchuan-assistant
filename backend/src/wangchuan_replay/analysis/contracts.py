"""Provider contracts; no SDK, environment credentials, storage or implicit calls."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Protocol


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
