from __future__ import annotations

import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from dsh_sag2_memory import MemoryStore
from dsh_sag2_memory.models import MemoryItem
from dsh_sag2_memory.sag2_engine import JevPolicy, Sag2Engine, Sag2StaleError, Sag2UnavailableError


class Sag2EngineTests(unittest.TestCase):
    def test_policy_rejects_invalid_limits(self) -> None:
        for options in (
            {"timeout_seconds": float("nan")}, {"timeout_seconds": 0}, {"enabled": "false"},
            {"retries": -1}, {"retries": 4}, {"max_candidates": True}, {"max_candidates": 0},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                JevPolicy(**options)

    def test_snapshot_round_trip_when_optional_dependency_is_installed(self) -> None:
        if not Sag2Engine.available():
            self.skipTest("optional SAG2 dependency is not installed")
        with tempfile.TemporaryDirectory() as temp_dir:
            item = MemoryItem(
                id="sag2-001",
                namespace="project:example",
                kind="fact",
                text="项目使用本地控制面",
                source={"type": "user", "id": "test"},
                scope=["project:example"],
                status="active",
            )
            engine = Sag2Engine(Path(temp_dir) / "index.sqlite")
            build = engine.rebuild([item])
            result = engine.search("本地控制面")
            self.assertEqual(1, build["indexed"])
            self.assertEqual("sag2-001", result["hits"][0]["memId"])
            self.assertEqual({"type": "user", "id": "test"}, result["hits"][0]["source"])
            self.assertEqual("sag2-bm25", result["retrievalStatus"])

    def test_missing_optional_dependency_is_explicit(self) -> None:
        if Sag2Engine.available():
            self.skipTest("optional SAG2 dependency is installed")
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(Sag2UnavailableError):
                Sag2Engine(Path(temp_dir) / "index.sqlite").rebuild([])


@unittest.skipUnless(Sag2Engine.available(), "optional SAG2 dependency is not installed")
class CheckedSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.engine = Sag2Engine(Path(temp.name) / "index.sqlite")
        self.item = MemoryItem(
            id="one", namespace="project:example", scope=["project:example"],
            kind="fact", source={"type": "user"}, text="Local search database", status="active",
        )
        self.items = [self.item, replace(self.item, id="two", text="Local search storage")]
        self.engine.rebuild(self.items)

    def test_stale_view_is_rejected_before_retrieval(self) -> None:
        from zleap.sag2 import SQLiteIndex

        jev = AsyncMock()
        with patch.object(SQLiteIndex, "search") as search:
            for view in (
                [], [self.item], [replace(self.item, scope=["other"]), self.items[1]],
                [replace(self.item, expires_at="2000-01-01T00:00:00Z"), self.items[1]],
                [replace(self.item, status="forgotten"), self.items[1]],
            ):
                with self.assertRaises(Sag2StaleError):
                    self.engine.search("local search", current_items=view, jev=jev)
            search.assert_not_called()
        jev.score.assert_not_called()

    def test_invalid_snapshot_falls_back_and_cannot_overwrite_another_file(self) -> None:
        path = self.engine.index_path
        path.write_bytes(b"unrelated file")
        with MemoryStore(path.with_name("facts.sqlite")) as store:
            scopes = self.item.scope
            store.propose(self.item, allowed_scopes=scopes)
            store.commit(self.item.id, allowed_scopes=scopes)
            result = store.search("local", allowed_scopes=scopes, sag2=self.engine)
            self.assertEqual("unavailable", result.trace["sag2Fallback"])
            self.assertEqual(["one"], [hit.memory.id for hit in result.hits])
            with self.assertRaisesRegex(ValueError, "overwrite"):
                store.rebuild_sag2(self.engine, allowed_scopes=scopes)
        self.assertEqual(b"unrelated file", path.read_bytes())

    def test_disabled_and_budgeted_scoring(self) -> None:
        jev = AsyncMock()
        local = self.engine.search(
            "local search", current_items=reversed(self.items), jev=jev, jev_policy=JevPolicy(enabled=False)
        )
        self.assertEqual("sag2-bm25", local["retrievalStatus"])
        jev.score.assert_not_called()

        async def score(query, candidates, evidence):
            if jev.score.await_count == 1:
                raise RuntimeError("private details")
            return [{**row, "jev_score": 0.9} for row in candidates], {"requests": 1, "judgments": len(candidates)}

        jev.score.side_effect = score
        result = asyncio.run(self.engine.search_async(
            "local search", current_items=self.items, jev=jev, jev_policy=JevPolicy(max_candidates=1, retries=1)
        ))
        self.assertEqual("sag2-jev", result["retrievalStatus"])
        self.assertEqual(2, len(result["hits"]))
        self.assertEqual(2, result["trace"]["jevAttempts"])
        self.assertEqual(1, result["trace"]["jevUsage"]["judgments"])
        self.assertEqual([1, 1], [len(call.args[1]) for call in jev.score.await_args_list])

    def test_only_scorer_failures_degrade_and_errors_are_redacted(self) -> None:
        from zleap.sag2 import SQLiteIndex

        jev = AsyncMock()
        jev.score.side_effect = RuntimeError("private details")
        result = self.engine.search("local search", jev=jev, current_items=self.items)
        self.assertEqual("sag2-degraded", result["retrievalStatus"])
        self.assertEqual("scoring_failed", result["trace"]["jevError"])
        self.assertNotIn("private details", str(result))
        self.assertEqual(2, len(result["hits"]))
        with patch.object(SQLiteIndex, "search", side_effect=RuntimeError("index unavailable")) as search:
            with self.assertRaisesRegex(RuntimeError, "index unavailable"):
                self.engine.search("local search", jev=jev, current_items=self.items)
            search.assert_awaited_once()

    def test_timeout_retries_are_bounded(self) -> None:
        async def slow_score(query, candidates, evidence):
            await asyncio.sleep(1)

        jev = AsyncMock()
        jev.score.side_effect = slow_score
        result = self.engine.search(
            "local search", jev=jev, current_items=self.items, jev_policy=JevPolicy(timeout_seconds=0.01, retries=1)
        )
        self.assertEqual("sag2-degraded", result["retrievalStatus"])
        self.assertEqual("timeout", result["trace"]["jevError"])
        self.assertEqual(2, jev.score.await_count)
        self.assertEqual(2, len(result["hits"]))


if __name__ == "__main__":
    unittest.main()
