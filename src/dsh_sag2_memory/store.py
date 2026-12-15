from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .models import MemoryItem, RetrievalHit, RetrievalResult, utc_now
from .sag2_engine import JevPolicy, Sag2Engine, Sag2StaleError, Sag2UnavailableError


_TOKEN_PATTERN = re.compile(r"[\w\u3400-\u9fff]+", re.UNICODE)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _tokens(value: str) -> list[str]:
    return [token.casefold() for token in _TOKEN_PATTERN.findall(value) if token.strip()]


def _fts_query(value: str) -> str:
    tokens = list(dict.fromkeys(_tokens(value)))
    return " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens[:80])


class MemoryStore:
    """SQLite fact store with an FTS5 index and scope-first search filtering."""

    def __init__(self, path: str | Path, *, read_only: bool = False):
        self.path = Path(path)
        self.fts_available = False
        existing_preview = read_only and self.path.exists() and self.path.stat().st_size > 0
        if existing_preview:
            self.db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
        elif read_only:
            # A first-use preview must not create the database or its parent directories.
            self.db = sqlite3.connect(":memory:")
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path, timeout=5.0)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA busy_timeout = 5000")
        if not existing_preview:
            self._init_schema()
        if read_only:
            self.db.execute("PRAGMA query_only = ON")

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, _type, _value, _traceback) -> None:
        self.close()

    def _init_schema(self) -> None:
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS memory_items (
                id TEXT PRIMARY KEY,
                schema_version INTEGER NOT NULL,
                namespace TEXT NOT NULL,
                kind TEXT NOT NULL,
                text TEXT NOT NULL,
                source_json TEXT NOT NULL,
                scope_json TEXT NOT NULL,
                branch TEXT,
                confidence REAL,
                valid_from TEXT,
                valid_until TEXT,
                expires_at TEXT,
                status TEXT NOT NULL,
                supersedes TEXT,
                tags_json TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS memory_items_namespace ON memory_items(namespace);
            CREATE INDEX IF NOT EXISTS memory_items_status ON memory_items(status);
            CREATE INDEX IF NOT EXISTS memory_items_hash ON memory_items(content_hash);
            CREATE TABLE IF NOT EXISTS memory_tombstones (
                id TEXT PRIMARY KEY,
                target_id TEXT NOT NULL,
                reason TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_audit (
                id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                memory_id TEXT,
                detail_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_index_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        try:
            self.db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(memory_id UNINDEXED, text, namespace, kind)"
            )
            self.db.execute("SELECT 1 FROM memory_fts LIMIT 0")
            self.fts_available = True
        except sqlite3.OperationalError as error:
            if "no such module: fts5" not in str(error).lower():
                raise
        self.db.commit()
        if self.fts_available and self.db.execute(
            "SELECT 1 FROM memory_index_meta WHERE key = 'fts_dirty'"
        ).fetchone():
            self.rebuild()

    def _audit(self, action: str, memory_id: str | None, detail: dict[str, object]) -> None:
        self.db.execute(
            "INSERT INTO memory_audit(id, action, memory_id, detail_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, action, memory_id, _json(detail), utc_now()),
        )

    def _remove_fts(self, memory_id: str) -> None:
        if self.fts_available:
            self.db.execute("DELETE FROM memory_fts WHERE memory_id = ?", (memory_id,))
        else:
            # A later process may have FTS5. Reconcile its index before the first query.
            self.db.execute("INSERT OR IGNORE INTO memory_index_meta VALUES ('fts_dirty', '1')")

    def _insert_fts(self, item: MemoryItem) -> None:
        self.db.execute(
            "INSERT INTO memory_fts(memory_id, text, namespace, kind) VALUES (?, ?, ?, ?)",
            (item.id, item.text, item.namespace, item.kind),
        )

    def _row_to_item(self, row: sqlite3.Row) -> MemoryItem:
        return MemoryItem(
            id=row["id"],
            namespace=row["namespace"],
            kind=row["kind"],
            text=row["text"],
            source=json.loads(row["source_json"]),
            status=row["status"],
            scope=json.loads(row["scope_json"]),
            branch=row["branch"],
            confidence=row["confidence"],
            valid_from=row["valid_from"],
            valid_until=row["valid_until"],
            expires_at=row["expires_at"],
            supersedes=row["supersedes"],
            tags=json.loads(row["tags_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            schema_version=row["schema_version"],
        )

    def _get_unchecked(self, memory_id: str) -> MemoryItem | None:
        row = self.db.execute("SELECT * FROM memory_items WHERE id = ?", (memory_id,)).fetchone()
        return self._row_to_item(row) if row else None

    def _insert_candidate(self, item: MemoryItem) -> None:
        item.status = "candidate"
        item.updated_at = utc_now()
        item.validate()
        content_hash = hashlib.sha256(item.text.encode("utf-8")).hexdigest()
        self.db.execute(
            """
            INSERT INTO memory_items(
                id, schema_version, namespace, kind, text, source_json, scope_json,
                branch, confidence, valid_from, valid_until, expires_at, status,
                supersedes, tags_json, content_hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.id,
                item.schema_version,
                item.namespace,
                item.kind,
                item.text,
                _json(item.source),
                _json(item.scope),
                item.branch,
                item.confidence,
                item.valid_from,
                item.valid_until,
                item.expires_at,
                item.status,
                item.supersedes,
                _json(item.tags),
                content_hash,
                item.created_at,
                item.updated_at,
            ),
        )
        self._audit("propose", item.id, {"namespace": item.namespace, "kind": item.kind})

    def _require_scope(self, item: MemoryItem, allowed_scopes: Iterable[str]) -> None:
        if not self._visible(item, set(allowed_scopes), None):
            raise PermissionError("scope denied for memory")

    def _require_write_scope(self, item: MemoryItem, allowed_scopes: Iterable[str]) -> None:
        scopes = set(allowed_scopes)
        if item.namespace not in scopes:
            raise PermissionError("write scope denied for namespace")
        if not item.scope or not set(item.scope).issubset(scopes):
            raise PermissionError("memory scope exceeds caller scope")

    def propose(self, item: MemoryItem, *, allowed_scopes: Iterable[str]) -> MemoryItem:
        self._require_write_scope(item, allowed_scopes)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self._get_unchecked(item.id) is not None:
                raise ValueError(f"memory id already exists: {item.id}")
            self._insert_candidate(item)
        return item

    @staticmethod
    def _import_key(item: MemoryItem) -> tuple:
        # IDs and file names may change between exports. Preserve distinct sharing,
        # subject, provenance and validity even for identical text.
        return (
            item.namespace, frozenset(item.scope), item.kind, item.branch, item.text,
            item.valid_from, item.valid_until, item.expires_at, item.confidence, _json(item.tags),
            _json([item.source.get(key) for key in ("owner", "plugin", "entity", "heading")]),
        )

    def propose_imports(
        self, items: Iterable[MemoryItem], *, allowed_scopes: Iterable[str], dry_run: bool = False
    ) -> list[MemoryItem]:
        """Plan or atomically propose a batch, including duplicate checks against tombstoned rows."""
        allowed = set(allowed_scopes)
        selected: list[MemoryItem] = []
        seen: set[tuple] = set()
        with self.db:
            # Serialize the duplicate and ID checks with concurrent proposals.
            self.db.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
            for item in items:
                item.validate()
                self._require_write_scope(item, allowed)
                key = self._import_key(item)
                if key in seen:
                    continue
                seen.add(key)
                rows = self.db.execute(
                    "SELECT * FROM memory_items WHERE content_hash = ? AND namespace = ?",
                    (hashlib.sha256(item.text.encode("utf-8")).hexdigest(), item.namespace),
                )
                if any(self._import_key(self._row_to_item(row)) == key for row in rows):
                    continue
                if not dry_run:
                    if self._get_unchecked(item.id) is not None:
                        item.source["originalId"] = item.id
                        item.id = f"mem_import_{uuid.uuid4().hex}"
                    self._insert_candidate(item)
                selected.append(item)
        return selected

    def commit(
        self,
        memory_id: str,
        *,
        allowed_scopes: Iterable[str],
        supersedes: str | None = None,
    ) -> MemoryItem:
        allowed = set(allowed_scopes)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            item = self._get_unchecked(memory_id)
            if item is None:
                raise KeyError(f"memory not found: {memory_id}")
            self._require_write_scope(item, allowed)
            if item.status not in {"candidate", "active"}:
                raise ValueError(f"memory cannot be committed from status {item.status}")
            if item.status == "active" and (not supersedes or supersedes == item.supersedes):
                return item
            item.status = "active"
            item.supersedes = supersedes or item.supersedes
            if item.supersedes == item.id:
                raise ValueError("a memory cannot supersede itself")
            item.updated_at = utc_now()
            self.db.execute(
                "UPDATE memory_items SET status = 'active', supersedes = ?, updated_at = ? WHERE id = ?",
                (item.supersedes, item.updated_at, item.id),
            )
            if item.supersedes:
                previous = self._get_unchecked(item.supersedes)
                if previous is None:
                    raise KeyError(f"superseded memory not found: {item.supersedes}")
                self._require_write_scope(previous, allowed)
                if previous.namespace != item.namespace:
                    raise ValueError("superseded memory must use the same namespace")
                if previous.status != "active":
                    raise ValueError("superseded memory must be active")
                self.db.execute(
                    "UPDATE memory_items SET status = 'superseded', updated_at = ? WHERE id = ? AND status = 'active'",
                    (item.updated_at, item.supersedes),
                )
                self._remove_fts(item.supersedes)
            self._remove_fts(item.id)
            if self.fts_available:
                self._insert_fts(item)
            self._audit("commit", item.id, {"supersedes": item.supersedes})
        return item

    def get(
        self,
        memory_id: str,
        *,
        allowed_scopes: Iterable[str],
    ) -> MemoryItem | None:
        with self.db:
            self._mark_expired(datetime.now(timezone.utc))
        item = self._get_unchecked(memory_id)
        if item is None:
            return None
        self._require_scope(item, allowed_scopes)
        return item

    def forget(
        self,
        memory_id: str,
        *,
        allowed_scopes: Iterable[str],
        reason: str = "user_request",
    ) -> MemoryItem:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            item = self._get_unchecked(memory_id)
            if item is None:
                raise KeyError(f"memory not found: {memory_id}")
            self._require_write_scope(item, allowed_scopes)
            self._forget_item(item, reason)
        return item

    def _forget_item(self, item: MemoryItem, reason: str) -> None:
        if item.status == "forgotten":
            return
        now = utc_now()
        self.db.execute(
            "UPDATE memory_items SET status = 'forgotten', updated_at = ? WHERE id = ?",
            (now, item.id),
        )
        self._remove_fts(item.id)
        self.db.execute(
            "INSERT INTO memory_tombstones(id, target_id, reason, created_at) VALUES (?, ?, ?, ?)",
            (uuid.uuid4().hex, item.id, reason, now),
        )
        self._audit("forget", item.id, {"reason": reason})
        item.status = "forgotten"
        item.updated_at = now

    def forget_text(
        self,
        text: str,
        *,
        allowed_scopes: Iterable[str],
        namespace: str | None = None,
        reason: str = "exact_text_request",
    ) -> int:
        query = "SELECT * FROM memory_items WHERE text = ? AND status != 'forgotten'"
        params: list[object] = [text]
        if namespace:
            query += " AND namespace = ?"
            params.append(namespace)
        scopes = set(allowed_scopes)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            items = [self._row_to_item(row) for row in self.db.execute(query, params)]
            for item in items:
                self._require_write_scope(item, scopes)
            for item in items:
                self._forget_item(item, reason)
        return len(items)

    def _visible(self, item: MemoryItem, allowed_scopes: set[str], namespace: str | None) -> bool:
        if namespace and item.namespace != namespace:
            return False
        if not allowed_scopes:
            return False
        return item.namespace in allowed_scopes or not allowed_scopes.isdisjoint(item.scope)

    def _active_view(
        self, scopes: set[str], namespace: str | None, branch: str | None, now: datetime
    ) -> list[MemoryItem]:
        rows = self.db.execute("SELECT * FROM memory_items WHERE status = 'active' ORDER BY id")
        return [
            item for item in map(self._row_to_item, rows)
            if self._visible(item, scopes, namespace)
            and (branch is None or item.branch in {None, branch})
            and item.is_valid_at(now)
        ]

    def rebuild_sag2(
        self,
        engine: Sag2Engine,
        *,
        allowed_scopes: Iterable[str],
        namespace: str | None = None,
        branch: str | None = None,
    ) -> dict[str, Any]:
        scopes = set(allowed_scopes)
        if not scopes or not all(isinstance(scope, str) and scope.strip() for scope in scopes):
            raise PermissionError("SAG2 rebuild requires an authorized scope")
        if engine.index_path.resolve() == self.path.resolve():
            raise ValueError("the SAG2 snapshot must be separate from the memory database")
        view = self._active_view(scopes, namespace, branch, datetime.now(timezone.utc))
        return engine.rebuild(view)

    def _fallback_hits(self, query: str, items: Iterable[MemoryItem]) -> list[tuple[MemoryItem, float, str]]:
        query_tokens = set(_tokens(query))
        query_folded = query.casefold().strip()
        results: list[tuple[MemoryItem, float, str]] = []
        for item in items:
            text_folded = item.text.casefold()
            overlap = len(query_tokens & set(_tokens(item.text)))
            phrase_bonus = 1.0 if query_folded and query_folded in text_folded else 0.0
            if overlap or phrase_bonus:
                score = overlap / max(1, len(query_tokens)) + phrase_bonus
                results.append((item, score, "fallback"))
        return results

    def search(
        self,
        query: str,
        *,
        allowed_scopes: Iterable[str],
        namespace: str | None = None,
        top_k: int = 8,
        branch: str | None = None,
        sag2: Sag2Engine | None = None,
        jev: Any | None = None,
        jev_policy: JevPolicy | None = None,
    ) -> RetrievalResult:
        if not 1 <= top_k <= 100:
            raise ValueError("top_k must be between 1 and 100")
        trace_id = uuid.uuid4().hex
        scopes = set(allowed_scopes)
        now = datetime.now(timezone.utc)
        with self.db:
            self._mark_expired(now)
        fts_expression = _fts_query(query)
        candidates: list[tuple[MemoryItem, float, str]] = []
        trace: dict[str, object] = {
            "engine": "sqlite-fts5-bm25" if self.fts_available else "sqlite-keyword",
            "candidateCount": 0,
            "filteredCount": 0,
            "queryTokens": _tokens(query)[:80],
            "namespace": namespace,
            "scopes": sorted(scopes),
        }
        if sag2 is not None:
            visible = self._active_view(scopes, namespace, branch, now)
            try:
                result = sag2.search(
                    query, top_k=top_k, current_items=visible, jev=jev, jev_policy=jev_policy
                )
            except Sag2StaleError:
                trace["sag2Fallback"] = "stale"
            except FileNotFoundError:
                trace["sag2Fallback"] = "missing"
            except Sag2UnavailableError:
                trace["sag2Fallback"] = "unavailable"
            else:
                # Re-read the facts after scoring. A concurrent forget or expiry wins.
                current = datetime.now(timezone.utc)
                hits = []
                for hit in result["hits"]:
                    item = self._get_unchecked(hit["memId"])
                    if item and self._visible(item, scopes, namespace) and item.is_valid_at(current):
                        if branch is None or item.branch in {None, branch}:
                            hits.append(RetrievalHit(item, hit["score"], result["retrievalStatus"]))
                trace.update(result["trace"], filteredCount=len(hits))
                return RetrievalResult(query, hits, result["retrievalStatus"], trace_id, trace)
        if fts_expression and self.fts_available:
            try:
                rows = self.db.execute(
                    "SELECT memory_id, bm25(memory_fts) AS score FROM memory_fts WHERE memory_fts MATCH ? ORDER BY score",
                    (fts_expression,),
                ).fetchall()
                for row in rows:
                    item = self._get_unchecked(row["memory_id"])
                    if item and self._visible(item, scopes, namespace) and item.is_valid_at(now):
                        if branch is None or item.branch in {None, branch}:
                            candidates.append((item, max(0.0, -float(row["score"])), "bm25"))
            except sqlite3.OperationalError:
                trace["ftsError"] = True
        if not candidates:
            visible = self._active_view(scopes, namespace, branch, now)
            candidates = self._fallback_hits(query, visible)
            trace["fallback"] = True
        trace["candidateCount"] = len(candidates)
        trace["filteredCount"] = len(candidates)
        candidates.sort(key=lambda value: value[1], reverse=True)
        hits = [RetrievalHit(memory=item, score=score, matched_by=matched_by) for item, score, matched_by in candidates[:top_k]]
        return RetrievalResult(
            query=query,
            hits=hits,
            retrieval_status="bm25" if any(hit.matched_by == "bm25" for hit in hits) else "fallback",
            trace_id=trace_id,
            trace=trace,
        )

    def _mark_expired(self, now: datetime) -> None:
        now_text = now.isoformat().replace("+00:00", "Z")
        rows = self.db.execute(
            "SELECT * FROM memory_items WHERE status = 'active' AND (valid_until IS NOT NULL OR expires_at IS NOT NULL)"
        ).fetchall()
        expired_ids = [
            row["id"]
            for row in rows
            if self._row_to_item(row).has_expired(now)
        ]
        self.db.executemany(
            "UPDATE memory_items SET status = 'expired', updated_at = ? WHERE id = ? AND status = 'active'",
            [(now_text, memory_id) for memory_id in expired_ids],
        )

    def _export_items(self, *, include_forgotten: bool = True) -> list[dict[str, object]]:
        rows = self.db.execute("SELECT * FROM memory_items ORDER BY created_at, id").fetchall()
        items = [self._row_to_item(row).to_dict() for row in rows]
        if include_forgotten:
            return items
        return [item for item in items if item["status"] != "forgotten"]

    def export_bundle(
        self,
        *,
        allowed_scopes: Iterable[str],
        namespace: str | None = None,
        include_forgotten: bool = True,
    ) -> dict[str, object]:
        scopes = set(allowed_scopes)
        items = [
            item
            for item in self._export_items(include_forgotten=include_forgotten)
            if self._visible(MemoryItem.from_dict(item), scopes, namespace)
        ]
        ids = {item["id"] for item in items}
        tombstones = [
            dict(row)
            for row in self.db.execute(
                "SELECT id, target_id, reason, created_at FROM memory_tombstones ORDER BY created_at, id"
            ).fetchall()
            if row["target_id"] in ids
        ]
        audit = [
            dict(row)
            for row in self.db.execute(
                "SELECT id, action, memory_id, detail_json, created_at FROM memory_audit ORDER BY created_at, id"
            ).fetchall()
            if row["memory_id"] is None or row["memory_id"] in ids
        ]
        for record in audit:
            record["detail"] = json.loads(record.pop("detail_json"))
        return {
            "format": "dsh-sag2-memory-export",
            "schemaVersion": 1,
            "items": items,
            "tombstones": tombstones,
            "audit": audit,
        }

    def rebuild(self) -> dict[str, int]:
        now = datetime.now(timezone.utc)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._mark_expired(now)
            if self.fts_available:
                self.db.execute("DELETE FROM memory_fts")
                self.db.execute("DELETE FROM memory_index_meta WHERE key = 'fts_dirty'")
            rows = self.db.execute("SELECT * FROM memory_items WHERE status = 'active'").fetchall()
            indexed = 0
            skipped = 0
            for row in rows:
                item = self._row_to_item(row)
                if self.fts_available:
                    # Future-valid items become searchable when their start time arrives.
                    self._insert_fts(item)
                    indexed += 1
                else:
                    skipped += 1
            self.db.executemany(
                "INSERT OR REPLACE INTO memory_index_meta(key, value) VALUES (?, ?)",
                (
                    ("engine", "sqlite-fts5-bm25" if self.fts_available else "sqlite-keyword"),
                    ("indexed", str(indexed)),
                    ("skipped", str(skipped)),
                    ("rebuiltAt", utc_now()),
                ),
            )
            self._audit("rebuild", None, {"indexed": indexed, "skipped": skipped})
        return {"indexed": indexed, "skipped": skipped}
