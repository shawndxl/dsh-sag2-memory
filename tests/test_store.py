from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from dsh_sag2_memory.models import MemoryItem
from dsh_sag2_memory.store import MemoryStore


def item(
    memory_id: str,
    text: str,
    *,
    namespace: str = "project:example",
    scope: list[str] | None = None,
    expires_at: str | None = None,
) -> MemoryItem:
    return MemoryItem(
        id=memory_id,
        namespace=namespace,
        kind="fact",
        text=text,
        source={"type": "user", "id": "test"},
        scope=scope or [namespace],
        expires_at=expires_at,
    )


class MemoryStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.temp_dir.name) / "memory.sqlite")

    def tearDown(self) -> None:
        self.store.close()
        self.temp_dir.cleanup()

    def test_candidate_is_invisible_until_commit(self) -> None:
        self.store.propose(item("mem_candidate", "本项目使用本地控制面"), allowed_scopes=["project:example"])
        self.assertEqual([], self.store.search("本地控制面", allowed_scopes=["project:example"]).hits)
        self.store.commit("mem_candidate", allowed_scopes=["project:example"])
        result = self.store.search("本地控制面", allowed_scopes=["project:example"])
        self.assertEqual(["mem_candidate"], [hit.memory.id for hit in result.hits])

    def test_scope_isolation(self) -> None:
        self.store.propose(item("mem_owner", "管理员个人偏好", namespace="owner", scope=["owner"]), allowed_scopes=["owner"])
        self.store.commit("mem_owner", allowed_scopes=["owner"])
        self.assertEqual([], self.store.search("个人偏好", allowed_scopes=["guest"]).hits)
        self.assertEqual(["mem_owner"], [hit.memory.id for hit in self.store.search("个人偏好", allowed_scopes=["owner"]).hits])

    def test_forget_removes_search_hit_and_survives_rebuild(self) -> None:
        self.store.propose(item("mem_forget", "需要删除的长期记忆"), allowed_scopes=["project:example"])
        self.store.commit("mem_forget", allowed_scopes=["project:example"])
        self.store.forget("mem_forget", allowed_scopes=["project:example"])
        self.assertEqual([], self.store.search("删除 长期记忆", allowed_scopes=["project:example"]).hits)
        self.store.rebuild()
        self.assertEqual([], self.store.search("删除 长期记忆", allowed_scopes=["project:example"]).hits)
        self.assertEqual("forgotten", self.store.get("mem_forget", allowed_scopes=["project:example"]).status)

    def test_expired_item_is_hidden(self) -> None:
        self.store.propose(item("mem_expired", "已经过期的任务", expires_at="2020-01-01T00:00:00Z"), allowed_scopes=["project:example"])
        self.store.commit("mem_expired", allowed_scopes=["project:example"])
        self.assertEqual([], self.store.search("过期任务", allowed_scopes=["project:example"]).hits)

    def test_superseded_item_is_removed_from_index(self) -> None:
        self.store.propose(item("mem_old", "旧的项目方案"), allowed_scopes=["project:example"])
        self.store.commit("mem_old", allowed_scopes=["project:example"])
        self.store.propose(item("mem_new", "新的项目方案"), allowed_scopes=["project:example"])
        self.store.commit("mem_new", allowed_scopes=["project:example"], supersedes="mem_old")
        self.assertEqual("superseded", self.store.get("mem_old", allowed_scopes=["project:example"]).status)
        result = self.store.search("项目方案", allowed_scopes=["project:example"])
        self.assertEqual(["mem_new"], [hit.memory.id for hit in result.hits])

    def test_export_round_trip_shape(self) -> None:
        original = item("mem_export", "可迁移的记忆")
        self.store.propose(original, allowed_scopes=["project:example"])
        exported = self.store._export_items()
        restored = MemoryItem.from_dict(exported[0])
        self.assertEqual(original.id, restored.id)
        self.assertEqual(original.text, restored.text)

    def test_duplicate_id_cannot_overwrite_existing_item(self) -> None:
        self.store.propose(item("mem_duplicate", "first"), allowed_scopes=["project:example"])
        with self.assertRaises(ValueError):
            self.store.propose(item("mem_duplicate", "second"), allowed_scopes=["project:example"])

    def test_naive_datetime_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.store.propose(
                item("mem_naive", "timezone required", expires_at="2030-01-01T00:00:00"),
                allowed_scopes=["project:example"],
            )

    def test_get_and_forget_require_scope(self) -> None:
        self.store.propose(item("mem_private", "私有事实", namespace="owner", scope=["owner"]), allowed_scopes=["owner"])
        self.store.commit("mem_private", allowed_scopes=["owner"])
        with self.assertRaises(PermissionError):
            self.store.get("mem_private", allowed_scopes=["guest"])
        with self.assertRaises(PermissionError):
            self.store.forget("mem_private", allowed_scopes=["guest"])

    def test_propose_requires_namespace_and_full_memory_scope(self) -> None:
        with self.assertRaises(PermissionError):
            self.store.propose(
                item("mem_wrong_namespace", "owner fact", namespace="owner", scope=["owner"]),
                allowed_scopes=["project:example"],
            )
        with self.assertRaises(PermissionError):
            self.store.propose(
                item("mem_shared", "shared fact", scope=["project:example", "owner"]),
                allowed_scopes=["project:example"],
            )

    def test_supersedes_cannot_cross_namespace(self) -> None:
        self.store.propose(item("mem_owner_old", "owner old", namespace="owner", scope=["owner"]), allowed_scopes=["owner"])
        self.store.commit("mem_owner_old", allowed_scopes=["owner"])
        self.store.propose(item("mem_project_new", "project new"), allowed_scopes=["project:example"])
        with self.assertRaises((PermissionError, ValueError)):
            self.store.commit("mem_project_new", allowed_scopes=["project:example"], supersedes="mem_owner_old")

    def test_memory_cannot_supersede_itself(self) -> None:
        self.store.propose(item("mem_self", "self reference"), allowed_scopes=["project:example"])
        with self.assertRaises(ValueError):
            self.store.commit("mem_self", allowed_scopes=["project:example"], supersedes="mem_self")

    def test_get_marks_expired_memory(self) -> None:
        self.store.propose(item("mem_get_expired", "expired get", expires_at="2020-01-01T00:00:00Z"), allowed_scopes=["project:example"])
        self.store.commit("mem_get_expired", allowed_scopes=["project:example"])
        self.assertEqual("expired", self.store.get("mem_get_expired", allowed_scopes=["project:example"]).status)

    def test_expiration_with_timezone_offset(self) -> None:
        self.store.propose(
            item("mem_offset_expired", "offset expiry", expires_at="2020-01-01T08:00:00+08:00"),
            allowed_scopes=["project:example"],
        )
        self.store.commit("mem_offset_expired", allowed_scopes=["project:example"])
        self.assertEqual("expired", self.store.get("mem_offset_expired", allowed_scopes=["project:example"]).status)

    def test_forget_text_preflights_scope(self) -> None:
        self.store.propose(item("mem_shared_text", "same text", namespace="owner", scope=["owner"]), allowed_scopes=["owner"])
        self.store.commit("mem_shared_text", allowed_scopes=["owner"])
        self.store.propose(item("mem_project_text", "same text"), allowed_scopes=["project:example"])
        self.store.commit("mem_project_text", allowed_scopes=["project:example"])
        with self.assertRaises(PermissionError):
            self.store.forget_text("same text", allowed_scopes=["project:example"])
        self.assertEqual("active", self.store.get("mem_project_text", allowed_scopes=["project:example"]).status)


if __name__ == "__main__":
    unittest.main()
