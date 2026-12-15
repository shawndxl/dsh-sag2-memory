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
import math
import os
import uuid
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import MemoryItem


class Sag2UnavailableError(RuntimeError):
    """Raised when the optional SAG2 backend or snapshot is unavailable."""


class Sag2StaleError(RuntimeError):
    """The snapshot no longer matches the authorized active memories."""


@dataclass(frozen=True, slots=True)
class JevPolicy:
    """Cap distinct external candidates per search. Each retry repeats the same batch."""

    enabled: bool = True
    timeout_seconds: float | None = 10.0
    retries: int = 0
    max_candidates: int = 20

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        timeout = self.timeout_seconds
        if timeout is not None and (
            type(timeout) not in (float, int) or not math.isfinite(timeout) or timeout <= 0
        ):
            raise ValueError("timeout_seconds must be a positive finite number or None")
        if type(self.retries) is not int or not 0 <= self.retries <= 3:
            raise ValueError("retries must be between 0 and 3")
        if type(self.max_candidates) is not int or not 1 <= self.max_candidates <= 100:
            raise ValueError("max_candidates must be between 1 and 100")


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


class _ScoringFailed(Exception):
    """Only failures from the external scorer can trigger a local retry."""


class _JevScorer(_LocalScorer):
    def __init__(self, client: Any, policy: JevPolicy):
        self.client = client
        self.policy = policy
        self.attempts = 0
        self.scores: dict[int, float] = {}

    async def _judge(self, query: str, batch: list[dict], context: list[dict]) -> dict:
        expected_ids = {row["id"] for row in batch}
        for attempt in range(self.policy.retries + 1):
            self.attempts += 1
            try:
                async with asyncio.timeout(self.policy.timeout_seconds):
                    answers, metrics = await self.client.score(
                        query, [row.copy() for row in batch], [row.copy() for row in context]
                    )
                scores = {row["id"]: float(row["jev_score"]) for row in answers}
                if scores.keys() != expected_ids or not all(0 <= score <= 1 for score in scores.values()):
                    raise ValueError("invalid JEV scores")
                fields = ("requests", "judgments", "input_tokens", "output_tokens")
                usage = {key: metrics.get(key) for key in fields}
                if any(value is not None and type(value) is not int for value in usage.values()):
                    raise ValueError("invalid JEV usage")
            except Exception as error:
                if attempt == self.policy.retries:
                    reason = "timeout" if isinstance(error, TimeoutError) else "scoring_failed"
                    raise _ScoringFailed(reason) from None
            else:
                self.scores.update(scores)
                return usage

    async def score(
        self, query: str, candidates: list[dict[str, Any]], evidence: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        scored, usage = await super().score(query, candidates, evidence)
        # SAG2 may revisit candidates across hops. Only send new IDs within the search budget.
        remaining = self.policy.max_candidates - len(self.scores)
        batch = [row for row in candidates if row["id"] not in self.scores][:remaining]
        if batch:
            visible_ids = self.scores.keys() | {row["id"] for row in batch}
            context = [row for row in evidence if row["id"] in visible_ids]
            usage.update(await self._judge(query, batch, context))
        for row in scored:
            if row["id"] in self.scores:
                row["jev_score"] = self.scores[row["id"]]
                row["jev_model"] = "external"
        return scored, usage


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

    @contextmanager
    def _open_snapshot(self, index_type: Any) -> Iterator[Any]:
        # SQLAlchemy is provided by the optional SAG2 distribution.
        from sqlalchemy.exc import SQLAlchemyError

        try:
            index = index_type.open(self.index_path)
            try:
                if not isinstance(index.metadata, dict) or index.metadata.get("engine") != "dsh-sag2-memory":
                    raise ValueError("foreign snapshot")
                yield index
            finally:
                index.close()
        except (SQLAlchemyError, OSError, ValueError, KeyError, TypeError) as error:
            raise Sag2UnavailableError("cannot read the memory SAG2 snapshot") from error

    def rebuild(self, items: Iterable[MemoryItem]) -> dict[str, Any]:
        passages_type, index_type = _sag2_types()
        materialized = list(items)
        now = datetime.now(timezone.utc)
        if any(not item.is_valid_at(now) for item in materialized):
            raise ValueError("SAG2 snapshots can only contain currently active memories")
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
            if self.index_path.exists():
                try:
                    with self._open_snapshot(index_type):
                        pass
                except Sag2UnavailableError as error:
                    raise ValueError("refusing to overwrite a file that is not a memory SAG2 snapshot") from error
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
        current_items: Iterable[MemoryItem] | None = None,
        jev_policy: JevPolicy | None = None,
    ) -> dict[str, Any]:
        """Pass the current authorized view to check freshness before any retrieval or scoring."""
        _, index_type = _sag2_types()
        if not self.index_path.is_file():
            raise FileNotFoundError(f"SAG2 index is missing: {self.index_path}")
        if not 1 <= top_k <= 100:
            raise ValueError("top_k must be between 1 and 100")
        policy = JevPolicy() if jev_policy is None else jev_policy
        if not isinstance(policy, JevPolicy):
            raise TypeError("jev_policy must be a JevPolicy")
        external = _JevScorer(jev, policy) if jev is not None and policy.enabled else None
        degraded_error: str | None = None
        with self._open_snapshot(index_type) as index:
            corpus_digest = index.corpus_digest
            if current_items is not None:
                items = list(current_items)
                now = datetime.now(timezone.utc)
                if any(not item.is_valid_at(now) for item in items) or _digest(items) != corpus_digest:
                    raise Sag2StaleError("SAG2 snapshot is stale for the authorized view; rebuild required")
            candidate_k = max(20, top_k)
            try:
                raw = await index.search(query, scorer=external or _LocalScorer(), candidate_k=candidate_k)
            except _ScoringFailed as error:
                degraded_error = str(error)
                raw = await index.search(query, scorer=_LocalScorer(), candidate_k=candidate_k)
            passages = index.get_passages([candidate["id"] for candidate in raw.get("candidates", [])])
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
            "retrievalStatus": "sag2-degraded" if degraded_error else ("sag2-jev" if external else "sag2-bm25"),
            "trace": {
                "engine": "sag2",
                "corpusDigest": corpus_digest,
                "candidateCount": len(raw.get("candidates", [])),
                "elapsedMs": raw.get("elapsed_ms"),
                "jevUsage": raw.get("jev_usage", {}),
                "jevAttempts": external.attempts if external else 0,
                **({"jevError": degraded_error} if degraded_error else {}),
            },
        }

    def search(
        self,
        query: str,
        *,
        top_k: int = 8,
        jev: Any | None = None,
        current_items: Iterable[MemoryItem] | None = None,
        jev_policy: JevPolicy | None = None,
    ) -> dict[str, Any]:
        """Synchronous facade for the current stdio/CLI service."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(
                self.search_async(query, top_k=top_k, jev=jev, current_items=current_items, jev_policy=jev_policy)
            )
        raise RuntimeError("use search_async when an event loop is already running")
