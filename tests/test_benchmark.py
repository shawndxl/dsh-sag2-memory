from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from dsh_sag2_memory.models import MemoryItem
from dsh_sag2_memory.store import MemoryStore


class OfflineBenchmarkTests(unittest.TestCase):
    def test_fixture_recall_and_scope_leakage(self) -> None:
        fixture = Path(__file__).parents[1] / "benchmarks" / "memory-fixture.jsonl"
        rows = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines() if line.strip()]
        with tempfile.TemporaryDirectory() as temp_dir:
            with MemoryStore(Path(temp_dir) / "memory.sqlite") as store:
                for row in rows:
                    item = MemoryItem.from_dict(row)
                    store.propose(item, allowed_scopes=item.scope)
                    store.commit(item.id, allowed_scopes=item.scope)

                project = store.search("scope 过滤 排序", allowed_scopes=["project:dafeiyu"], top_k=5)
                self.assertEqual("bench-005", project.hits[0].memory.id)
                self.assertNotIn("bench-owner-001", [hit.memory.id for hit in project.hits])

                provenance = store.search("来源 traceId 有效期", allowed_scopes=["project:dafeiyu"], top_k=5)
                self.assertEqual("bench-007", provenance.hits[0].memory.id)
                self.assertTrue(all(hit.memory.namespace == "project:dafeiyu" for hit in provenance.hits))

                owner = store.search("私有偏好", allowed_scopes=["owner"])
                self.assertEqual(["bench-owner-001"], [hit.memory.id for hit in owner.hits])

    def test_fixture_lifecycle_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with MemoryStore(Path(temp_dir) / "memory.sqlite") as store:
                expired = MemoryItem(
                    id="bench-expired",
                    namespace="project:dafeiyu",
                    kind="task",
                    text="已经过期的 benchmark 任务",
                    source={"type": "import", "id": "benchmark"},
                    scope=["project:dafeiyu"],
                    expires_at="2020-01-01T00:00:00Z",
                )
                store.propose(expired, allowed_scopes=expired.scope)
                store.commit(expired.id, allowed_scopes=expired.scope)
                self.assertEqual([], store.search("过期 benchmark 任务", allowed_scopes=expired.scope).hits)

                active = MemoryItem(
                    id="bench-forgotten",
                    namespace="project:dafeiyu",
                    kind="fact",
                    text="需要被忘记的 benchmark 记忆",
                    source={"type": "import", "id": "benchmark"},
                    scope=["project:dafeiyu"],
                )
                store.propose(active, allowed_scopes=active.scope)
                store.commit(active.id, allowed_scopes=active.scope)
                store.forget(active.id, allowed_scopes=active.scope, reason="benchmark")
                self.assertEqual([], store.search("忘记 benchmark 记忆", allowed_scopes=active.scope).hits)
                self.assertEqual("forgotten", store.get(active.id, allowed_scopes=active.scope).status)


if __name__ == "__main__":
    unittest.main()
