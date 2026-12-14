"""Optional SAG2 snapshot adapter.

The core service remains dependency-free and uses its SQLite FTS5 engine. This
module is an explicit adapter for callers that install ``dsh-sag2-memory[sag2]``.
Each instance owns one already-authorized scope snapshot. Rebuild after commit,
forget, expiry, or scope changes before using the snapshot for search.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from .models import MemoryItem


class Sag2UnavailableError(RuntimeError):
    """Raised when the optional SAG2 dependency is not installed."""


class _LocalScorer:
    """SAG2 scorer that preserves lexical ranking without external JEV calls."""

    async def score(
        self, _query: str, candidates: list[dict[str, Any]], _evidence: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return [
            {**candidate, "jev_score": float(candidate.get("fusion_score", 0.0)), "jev_model": "local"}
            for candidate in candidates
        ], {
            "requests": 0,
            "judgments": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "batches": [],
        }


def _sag2_types() -> tuple[Any, Any]:
    try:
        from zleap.sag2 import LancePassage, SQLiteIndex
    except (ImportError, UnicodeError) as error:
        raise Sag2UnavailableError(
            "SAG2 is unavailable; install dsh-sag2-memory[sag2] to enable it"
        ) from error
    return LancePassage, SQLiteIndex


def _digest(items: Sequence[MemoryItem]) -> str:
    payload = [
        {
            "id": item.id,
            "text": item.text,
            "namespace": item.namespace,
            "kind": item.kind,
            "source": item.source,
            "scope": item.scope,
            "branch": item.branch,
            "updatedAt": item.updated_at,
        }
        for item in sorted(items, key=lambda value: value.id)
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class Sag2Engine:
    """Search an immutable SAG2 index built from one authorized memory view."""

    def __init__(self, index_path: str | Path):
        self.index_path = Path(index_path)

    @staticmethod
    def available() -> bool:
        try:
            _sag2_types()
        except Sag2UnavailableError:
            return False
        return True

    def rebuild(self, items: Iterable[MemoryItem]) -> dict[str, Any]:
        passages_type, index_type = _sag2_types()
        materialized = list(items)
        if any(item.status != "active" for item in materialized):
            raise ValueError("SAG2 snapshots can only contain active memories")
        corpus_digest = _digest(materialized)
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        temp_name = f"{self.index_path.name}.build-{os.getpid()}-{uuid.uuid4().hex}"
        temp_path = self.index_path.with_name(temp_name)
        passages = [
            passages_type(
                title=f"{item.kind}: {item.namespace}",
                content=item.text,
                source_id=item.id,
                metadata={
                    "memory_id": item.id,
                    "namespace": item.namespace,
                    "scope": item.scope,
                    "source": item.source,
                },
            )
            for item in materialized
        ]
        index = None
        try:
            index = index_type.create(
                temp_path,
                passages,
                corpus_digest=corpus_digest,
                metadata={"memory_count": len(materialized), "engine": "dsh-sag2-memory"},
            )
            index.close()
            index = None
            os.replace(temp_path, self.index_path)
        finally:
            if index is not None:
                index.close()
            if temp_path.exists():
                temp_path.unlink()
        return {"indexed": len(materialized), "corpusDigest": corpus_digest}

    async def search_async(
        self,
        query: str,
        *,
        top_k: int = 8,
        jev: Any | None = None,
    ) -> dict[str, Any]:
        _, index_type = _sag2_types()
        if not self.index_path.is_file():
            raise FileNotFoundError(f"SAG2 index is missing: {self.index_path}")
        if not 1 <= top_k <= 100:
            raise ValueError("top_k must be between 1 and 100")
        scorer = jev or _LocalScorer()

        async def run_search(active_scorer: Any) -> tuple[dict[str, Any], Any, str | None]:
            index = index_type.open(self.index_path)
            try:
                raw = await index.search(query, scorer=active_scorer, candidate_k=max(20, top_k))
                passages = index.get_passages([candidate["id"] for candidate in raw.get("candidates", [])])
                corpus_digest = getattr(index, "corpus_digest", None)
                return raw, passages, corpus_digest
            finally:
                index.close()

        degraded_error: str | None = None
        try:
            raw, passages, corpus_digest = await run_search(scorer)
        except Exception as error:
            if jev is None:
                raise
            degraded_error = f"{type(error).__name__}: {error}"
            raw, passages, corpus_digest = await run_search(_LocalScorer())
        hits = []
        for candidate in raw.get("candidates", [])[:top_k]:
            passage = passages.get(candidate["id"])
            metadata = (passage.metadata if passage is not None else {}) or {}
            hits.append(
                {
                    "memId": metadata.get("memory_id", candidate.get("source_id")),
                    "text": candidate.get("content", ""),
                    "score": candidate.get("jev_score", candidate.get("fusion_score", 0.0)),
                    "source": metadata.get("source", {}),
                    "namespace": metadata.get("namespace"),
                    "scope": metadata.get("scope", []),
                }
            )
        return {
            "hits": hits,
            "retrievalStatus": "sag2-degraded" if degraded_error else ("sag2-jev" if jev is not None else "sag2-bm25"),
            "trace": {
                "engine": "sag2",
                "corpusDigest": corpus_digest,
                "candidateCount": len(raw.get("candidates", [])),
                "elapsedMs": raw.get("elapsed_ms"),
                "jevUsage": raw.get("jev_usage", {}),
                **({"jevError": degraded_error} if degraded_error else {}),
            },
        }

    def search(self, query: str, *, top_k: int = 8, jev: Any | None = None) -> dict[str, Any]:
        """Synchronous facade for the current stdio/CLI service."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.search_async(query, top_k=top_k, jev=jev))
        raise RuntimeError("use search_async when an event loop is already running")
