from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from dsh_sag2_memory.migrate import ImportFormatError, import_records, read_records
from dsh_sag2_memory.store import MemoryStore


class MigrationFormatTests(unittest.TestCase):
    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)

    def read_json(self, value):
        path = self.root / "input.json"
        path.write_text(json.dumps(value), encoding="utf-8-sig")
        return read_records(path)

    def test_mem0_results_memories_and_legacy_array(self) -> None:
        rows = [{"id": "a", "memory": "喜欢乌龙茶", "source": {"verified": True}}]
        for value in ({"results": rows, "relations": []}, {"memories": rows}, rows, rows[0]):
            with self.subTest(value=value):
                (record,) = self.read_json(value)
                self.assertEqual("a", record["id"])
                self.assertEqual("喜欢乌龙茶", record["text"])
                self.assertEqual({"plugin": "mem0"}, record["source"])

    def test_memory_graph_and_jsonl_keep_entity_and_ignore_relations(self) -> None:
        entity = {"name": "Lin", "entityType": "person", "observations": ["likes tea", "likes hiking"]}
        relation = {"from": "Lin", "to": "Bo", "relationType": "knows"}
        graph = self.read_json({"entities": [entity], "relations": [relation]})
        self.assertEqual(graph, self.read_json({"structuredContent": {"entities": [entity]}}))
        path = self.root / "graph.jsonl"
        path.write_text(
            json.dumps({"type": "entity", **entity}) + "\n\n" + json.dumps({"type": "relation", **relation}),
            encoding="utf-8-sig",
        )
        self.assertEqual(graph, read_records(path))
        self.assertEqual(["likes tea", "likes hiking"], [item["text"] for item in graph])
        with MemoryStore(self.root / "memory.sqlite") as store:
            result = import_records(store, graph, allowed_scopes=["user:lin"], namespace="user:lin")
            self.assertEqual(2, result["imported"])
            for memory_id in result["candidateIds"]:
                item = store.get(memory_id, allowed_scopes=["user:lin"])
                self.assertEqual("candidate", item.status)
                self.assertEqual("@modelcontextprotocol/server-memory", item.source["plugin"])
                self.assertEqual("Lin", item.source["entity"])
                self.assertEqual("person", item.source["entityType"])

    def test_export_tombstones_override_active_status_and_remove_verified(self) -> None:
        records = self.read_json({
            "format": "dsh-sag2-memory-export",
            "schemaVersion": 1,
            "items": [
                {"id": "a", "text": "was deleted", "status": "active"},
                {"id": "b", "text": "was also deleted"},
                {"id": "c", "text": "keep", "source": {"type": "user", "verified": True}},
            ],
            "tombstones": [{"target_id": "a"}, {"targetId": "b"}],
        })
        self.assertNotIn("verified", records[-1]["source"])
        with MemoryStore(self.root / "memory.sqlite") as store:
            result = import_records(store, records, allowed_scopes=["user:lin"], namespace="user:lin")
            self.assertEqual(2, result["skipped"])
            self.assertEqual(1, result["imported"])

    def test_invalid_documents_identify_the_field(self) -> None:
        for value, field in [
            ({"schemaVersion": 2, "items": []}, "schemaVersion"),
            ({"items": [{"schemaVersion": True, "text": "x"}]}, "schemaVersion"),
            ({"items": [], "tombstones": [{}]}, "target_id"),
            ({"results": "invalid"}, "results"),
            ({"memories": [{"memory": None}]}, "memory"),
            ({"memory": "deleted", "is_deleted": "true"}, "is_deleted"),
            ({"memory": "invalid status", "status": []}, "status"),
            ({"entities": [{"observations": []}]}, "name"),
            ({"entities": [{"name": "Lin", "observations": "not an array"}]}, "observations"),
            ({"entities": [{"name": "Lin", "observations": [""]}]}, "observations"),
        ]:
            with self.subTest(value=value), self.assertRaisesRegex(ImportFormatError, field):
                self.read_json(value)

    def test_jsonl_error_names_line_and_field(self) -> None:
        path = self.root / "input.ndjson"
        path.write_text('{"text":"one"}\n{"type":"entity","name":"Lin"}', encoding="utf-8")
        with self.assertRaisesRegex(ImportFormatError, "JSONL line 2.*observations"):
            read_records(path)

    def test_deleted_mem0_and_inactive_jsonl_stay_inactive(self) -> None:
        path = self.root / "input.jsonl"
        path.write_text(
            '{"id":"a","memory":"deleted","is_deleted":true}\n'
            '{"id":"b","text":"deleted","status":"Deleted"}\n'
            '{"id":"c","content":"deleted","status":"Forgotten"}\n'
            '{"id":"d","text":"keep"}',
            encoding="utf-8",
        )
        with MemoryStore(self.root / "memory.sqlite") as store:
            result = import_records(store, read_records(path), allowed_scopes=["user:lin"], namespace="user:lin")
            self.assertEqual(3, result["skipped"])
            self.assertEqual(1, result["imported"])

    def test_markdown_with_bom(self) -> None:
        path = self.root / "notes.md"
        path.write_text("# Drinks\n- Oolong", encoding="utf-8-sig")
        self.assertEqual([{"heading": "Drinks", "text": "Oolong"}], read_records(path))

    def test_include_inactive_preserves_tombstones_and_validates_direct_input(self) -> None:
        with MemoryStore(self.root / "facts.sqlite") as store:
            records = [
                {"text": "removed", "is_deleted": True},
                {"text": "forgotten", "status": "forgotten"},
                {"text": "old version", "status": "superseded"},
            ]
            result = import_records(store, records, allowed_scopes=["user"], namespace="user", include_inactive=True)
            self.assertEqual(2, result["inactive"])
            self.assertEqual(1, result["imported"])
            with self.assertRaisesRegex(ImportFormatError, "schemaVersion"):
                import_records(store, [{"schemaVersion": 2, "text": "bad"}], allowed_scopes=["user"], namespace="user")

    def test_plain_json_preserves_source_and_plugin_specific_id(self) -> None:
        source = {"plugin": "legacy", "uri": "notes.json"}
        (record,) = self.read_json({"id": 42, "memory": "text", "source": source})
        self.assertEqual("42", record["id"])
        self.assertEqual(source, record["source"])
