from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from dsh_sag2_memory.models import MemoryItem
from dsh_sag2_memory.sag2_engine import Sag2Engine
from dsh_sag2_memory.store import MemoryStore


PROJECT = "project:alpha"
TEAM = "team:beta"


def memory(memory_id: str, *, namespace: str = PROJECT, branch: str | None = None) -> MemoryItem:
    return MemoryItem(
        id=memory_id,
        namespace=namespace,
        scope=[namespace],
        branch=branch,
        kind="fact",
        source={"type": "user"},
        text=f"Database storage {memory_id}",
    )


class WithoutFts5(sqlite3.Connection):
    """Simulate a SQLite build without the FTS5 module, retaining a real fact store."""

    def execute(self, sql, parameters=()):
        if "using fts5" in sql.lower():
            raise sqlite3.OperationalError("no such module: fts5")
        return super().execute(sql, parameters)


class StoreRetrievalTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = root / "facts.sqlite"
        self.engine = Sag2Engine(root / "snapshot.sqlite")

    def test_keyword_search_lifecycle_without_fts5(self) -> None:
        with patch("sqlite3.connect", side_effect=WithoutFts5):
            store = self.enterContext(MemoryStore(self.db))
        self.assertFalse(store.fts_available)
        store.propose(memory("first"), allowed_scopes=[PROJECT])
        self.assertFalse(store.search("database", allowed_scopes=[PROJECT]).hits)
        store.commit("first", allowed_scopes=[PROJECT])
        store.propose(memory("second"), allowed_scopes=[PROJECT])
        store.commit("second", allowed_scopes=[PROJECT], supersedes="first")
        self.assertEqual({"indexed": 0, "skipped": 1}, store.rebuild())
        result = store.search("database", allowed_scopes=[PROJECT])
        self.assertEqual("fallback", result.retrieval_status)
        self.assertEqual("sqlite-keyword", result.trace["engine"])
        self.assertEqual(["second"], [hit.memory.id for hit in result.hits])
        self.assertFalse(store.search("database", allowed_scopes=[TEAM]).hits)
        store.forget("second", allowed_scopes=[PROJECT])
        store.rebuild()
        self.assertFalse(store.search("database", allowed_scopes=[PROJECT]).hits)
        self.assertEqual("forgotten", store.get("second", allowed_scopes=[PROJECT]).status)

    def test_fts5_recovery_includes_commits_made_without_an_index(self) -> None:
        with patch("sqlite3.connect", side_effect=WithoutFts5), MemoryStore(self.db) as offline:
            offline.propose(memory("offline"), allowed_scopes=[PROJECT])
            offline.commit("offline", allowed_scopes=[PROJECT])
        with MemoryStore(self.db) as restored:
            if not restored.fts_available:
                self.skipTest("SQLite does not support FTS5")
            restored.propose(memory("online"), allowed_scopes=[PROJECT])
            restored.commit("online", allowed_scopes=[PROJECT])
            result = restored.search("database", allowed_scopes=[PROJECT])
            self.assertEqual("bm25", result.retrieval_status)
            self.assertEqual({"offline", "online"}, {hit.memory.id for hit in result.hits})

    def test_rebuilt_index_finds_future_memory_when_it_becomes_valid(self) -> None:
        store = self.enterContext(MemoryStore(self.db))
        future = memory("future")
        future.valid_from = "2030-01-01T00:00:00Z"
        for item in (memory("present"), future):
            store.propose(item, allowed_scopes=[PROJECT])
            store.commit(item.id, allowed_scopes=[PROJECT])
        with patch("dsh_sag2_memory.store.datetime") as clock:
            clock.now.return_value = datetime(2029, 12, 31, tzinfo=timezone.utc)
            store.rebuild()
            before = store.search("database", allowed_scopes=[PROJECT])
            self.assertEqual(["present"], [hit.memory.id for hit in before.hits])
            clock.now.return_value = datetime(2030, 1, 1, tzinfo=timezone.utc)
            after = store.search("database", allowed_scopes=[PROJECT])
            self.assertEqual({"present", "future"}, {hit.memory.id for hit in after.hits})

    def test_shared_memory_requires_full_write_access_to_forget(self) -> None:
        store = self.enterContext(MemoryStore(self.db))
        shared = memory("shared")
        shared.scope.append(TEAM)
        store.propose(shared, allowed_scopes=[PROJECT, TEAM])
        store.commit(shared.id, allowed_scopes=[PROJECT, TEAM])
        for reader in (TEAM, PROJECT):
            with self.subTest(reader=reader):
                self.assertEqual("active", store.get(shared.id, allowed_scopes=[reader]).status)
                with self.assertRaises(PermissionError):
                    store.forget(shared.id, allowed_scopes=[reader])
                with self.assertRaises(PermissionError):
                    store.forget_text(shared.text, allowed_scopes=[reader])
        self.assertEqual(1, store.forget_text(shared.text, allowed_scopes=[PROJECT, TEAM]))
        bundle = store.export_bundle(allowed_scopes=[PROJECT, TEAM])
        self.assertEqual(["shared"], [record["target_id"] for record in bundle["tombstones"]])
        self.assertEqual(1, sum(record["action"] == "forget" for record in bundle["audit"]))

    def test_missing_index_or_dependency_falls_back_locally(self) -> None:
        store = self.enterContext(MemoryStore(self.db))
        store.propose(memory("one"), allowed_scopes=[PROJECT])
        store.commit("one", allowed_scopes=[PROJECT])
        jev = AsyncMock()
        result = store.search("database", allowed_scopes=[PROJECT], sag2=self.engine, jev=jev)
        self.assertEqual("missing" if Sag2Engine.available() else "unavailable", result.trace["sag2Fallback"])
        self.assertEqual(["one"], [hit.memory.id for hit in result.hits])
        jev.score.assert_not_called()

    def test_rebuild_rejects_empty_scope_and_fact_database_path(self) -> None:
        store = self.enterContext(MemoryStore(self.db))
        with self.assertRaises(PermissionError):
            store.rebuild_sag2(self.engine, allowed_scopes=[])
        with self.assertRaises(ValueError):
            store.rebuild_sag2(Sag2Engine(self.db), allowed_scopes=[PROJECT])
        self.assertFalse(self.engine.index_path.exists())


@unittest.skipUnless(Sag2Engine.available(), "optional SAG2 dependency is not installed")
class SnapshotRetrievalTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = self.enterContext(MemoryStore(root / "facts.sqlite"))
        self.engine = Sag2Engine(root / "snapshot.sqlite")
        self.jev = AsyncMock()

    def commit(self, item: MemoryItem) -> None:
        self.store.propose(item, allowed_scopes=item.scope)
        self.store.commit(item.id, allowed_scopes=item.scope)

    def assert_stale(self, expected_ids: set[str], **filters) -> None:
        result = self.store.search("database", sag2=self.engine, jev=self.jev, **filters)
        self.assertEqual("stale", result.trace["sag2Fallback"])
        self.assertIn(result.retrieval_status, {"bm25", "fallback"})
        self.assertEqual(expected_ids, {hit.memory.id for hit in result.hits})
        self.jev.score.assert_not_called()

    def test_commit_and_forget_invalidate_existing_snapshot(self) -> None:
        self.commit(memory("one"))
        self.store.rebuild_sag2(self.engine, allowed_scopes=[PROJECT])
        self.store.propose(memory("two"), allowed_scopes=[PROJECT])
        fresh = self.store.search("database", allowed_scopes=[PROJECT], sag2=self.engine)
        self.assertEqual("sag2-bm25", fresh.retrieval_status)
        self.assertEqual(["one"], [hit.memory.id for hit in fresh.hits])
        self.store.commit("two", allowed_scopes=[PROJECT])
        self.assert_stale({"one", "two"}, allowed_scopes=[PROJECT])
        self.store.rebuild_sag2(self.engine, allowed_scopes=[PROJECT])
        self.store.forget("one", allowed_scopes=[PROJECT])
        self.assert_stale({"two"}, allowed_scopes=[PROJECT])

    def test_scope_namespace_and_branch_changes_prevent_external_scoring(self) -> None:
        self.commit(memory("main", branch="main"))
        self.commit(memory("feature", branch="feature"))
        self.commit(memory("common"))
        self.commit(memory("team", namespace=TEAM))
        self.store.rebuild_sag2(self.engine, allowed_scopes=[PROJECT], branch="main")
        self.assert_stale({"team"}, allowed_scopes=[TEAM], branch="main")
        self.assert_stale({"team"}, allowed_scopes=[PROJECT, TEAM], namespace=TEAM, branch="main")
        self.assert_stale({"common", "feature"}, allowed_scopes=[PROJECT], branch="feature")

    def test_forget_during_scoring_excludes_hit_from_response(self) -> None:
        self.commit(memory("one"))
        self.store.rebuild_sag2(self.engine, allowed_scopes=[PROJECT])

        async def forget_while_scoring(query, candidates, evidence):
            with MemoryStore(self.store.path) as writer:
                writer.forget("one", allowed_scopes=[PROJECT])
            return [{**row, "jev_score": 1} for row in candidates], {}

        self.jev.score.side_effect = forget_while_scoring
        result = self.store.search("database", allowed_scopes=[PROJECT], sag2=self.engine, jev=self.jev)
        self.jev.score.assert_awaited_once()
        self.assertEqual("sag2-jev", result.retrieval_status)
        self.assertFalse(result.hits)
