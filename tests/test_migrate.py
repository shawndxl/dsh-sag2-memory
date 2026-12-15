from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from dsh_sag2_memory.cli import main
from dsh_sag2_memory.migrate import ImportFormatError, import_records, read_records
from dsh_sag2_memory.models import MemoryItem
from dsh_sag2_memory.store import MemoryStore


class MigrationTests(unittest.TestCase):
    def test_json_bundle_imports_as_candidates_and_skips_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_path = root / "memories.json"
            input_path.write_text(
                json.dumps(
                    {
                        "format": "dsh-sag2-memory-export",
                        "items": [
                            {
                                "id": "old-1",
                                "namespace": "workspace:alpha",
                                "kind": "fact",
                                "text": "Portable fact",
                                "source": {"type": "user"},
                                "status": "active",
                                "scope": ["workspace:alpha"],
                            },
                            {
                                "id": "deleted-1",
                                "namespace": "workspace:alpha",
                                "kind": "fact",
                                "text": "Do not restore",
                                "source": {"type": "user"},
                                "status": "forgotten",
                                "scope": ["workspace:alpha"],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with MemoryStore(root / "memory.sqlite") as store:
                result = import_records(
                    store,
                    read_records(input_path),
                    allowed_scopes=["workspace:alpha"],
                    source_uri=str(input_path),
                    source_plugin="legacy-memory",
                )
                self.assertEqual({"imported": 1, "skipped": 1}, {key: result[key] for key in ("imported", "skipped")})
                imported = store.get("old-1", allowed_scopes=["workspace:alpha"])
                self.assertIsNotNone(imported)
                self.assertEqual("candidate", imported.status)
                self.assertEqual("import", imported.source["type"])
                self.assertEqual("legacy-memory", imported.source["plugin"])
                self.assertEqual([], store.search("Portable fact", allowed_scopes=["workspace:alpha"]).hits)

    def test_id_collision_gets_new_id_and_preserves_original(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with MemoryStore(root / "memory.sqlite") as store:
                existing = MemoryItem(
                    id="same-id",
                    namespace="workspace:alpha",
                    kind="fact",
                    text="existing",
                    source={"type": "user"},
                    scope=["workspace:alpha"],
                )
                store.propose(existing, allowed_scopes=["workspace:alpha"])
                result = import_records(
                    store,
                    [{"id": "same-id", "namespace": "workspace:alpha", "text": "imported"}],
                    allowed_scopes=["workspace:alpha"],
                )
                self.assertEqual(1, result["imported"])
                imported_id = result["candidateIds"][0]
                self.assertNotEqual("same-id", imported_id)
                imported = store.get(imported_id, allowed_scopes=["workspace:alpha"])
                self.assertEqual("same-id", imported.source["originalId"])

    def test_markdown_auto_detects_headings_bullets_and_paragraphs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "notes.md"
            path.write_text("# Decisions\n\n- Use SQLite\n- Keep candidates\n\nA plain paragraph.", encoding="utf-8")
            records = read_records(path)
            self.assertEqual(["Use SQLite", "Keep candidates", "A plain paragraph."], [record["text"] for record in records])
            self.assertEqual("Decisions", records[0]["heading"])


class ImportBatchTests(unittest.TestCase):
    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.db = self.root / "new directory" / "memory.sqlite"
        self.scopes = ["workspace:alpha"]

    def run_import(self, path: Path, *options: str, expected_code: int = 0) -> dict:
        args = ["--db", str(self.db), "import", "--input", str(path), "--allow-scope", self.scopes[0], *options]
        stdout, stderr = StringIO(), StringIO()
        env = {"DSH_HOME": str(self.root)}
        with patch.dict("os.environ", env, clear=True), redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(args)
        self.assertEqual(expected_code, code, stderr.getvalue())
        if code:
            self.assertEqual("", stdout.getvalue())
            return json.loads(stderr.getvalue())
        self.assertEqual("", stderr.getvalue())
        return json.loads(stdout.getvalue())

    def test_cli_errors_use_json_and_identify_the_invalid_input(self) -> None:
        for filename, content, error in [
            ("bad.json", '[\n{"text":]', r"JSON line 2.*column"),
            ("bad.jsonl", '{"text":"ok"}\n{', r"JSONL line 2.*column"),
            ("missing.json", None, r"missing\.json"),
            ("large.md", "x" * 20001, r"record 1.*text.*20000"),
            ("denied.json", '{"text":"private","scope":["owner"]}', r"scope"),
        ]:
            with self.subTest(filename=filename):
                path = self.root / filename
                if content is not None:
                    path.write_text(content, encoding="utf-8")
                result = self.run_import(path, "--namespace", self.scopes[0], "--dry-run", expected_code=2)
                self.assertRegex(result["error"], error)
                self.assertFalse(self.db.parent.exists())

    def test_invalid_or_unauthorized_second_record_leaves_no_candidates_or_audit(self) -> None:
        with MemoryStore(self.db) as store:
            for invalid, exception, message in [
                ({"namespace": "owner"}, PermissionError, "namespace"),
                ({"scope": [self.scopes[0], "owner"]}, PermissionError, "scope"),
                ({"scope": "owner"}, ImportFormatError, "record 2.*scope"),
                ({"text": "x" * 20001}, ImportFormatError, "record 2.*text.*20000"),
                ({"source": "bad"}, ImportFormatError, "record 2.*source"),
                ({"status": "unknown"}, ImportFormatError, "record 2.*status"),
                ({"expiresAt": "2025-01-01"}, ImportFormatError, "record 2.*expiresAt"),
            ]:
                with self.subTest(message=message):
                    batch = [{"text": "valid"}, {"text": "invalid", **invalid}]
                    with self.assertRaisesRegex(exception, message):
                        import_records(store, batch, allowed_scopes=self.scopes, default_namespace=self.scopes[0])
                    self.assertEqual(0, store.db.execute("SELECT count(*) FROM memory_items").fetchone()[0])
                    self.assertEqual(0, store.db.execute("SELECT count(*) FROM memory_audit").fetchone()[0])

    def test_preview_counts_duplicates_without_creating_or_modifying_database(self) -> None:
        path = self.root / "notes.md"
        path.write_text("# Decisions\n- Go offline\n- Go offline", encoding="utf-8")
        options = ["--namespace", self.scopes[0]]
        preview = self.run_import(path, *options, "--dry-run")
        self.assertTrue(preview["dryRun"])
        self.assertEqual(0, preview["imported"])
        self.assertEqual([], preview["candidateIds"])
        self.assertEqual(1, preview["wouldImport"])
        self.assertEqual(1, preview["duplicates"])
        self.assertEqual("Go offline", preview["preview"][0]["text"])
        self.assertFalse(self.db.parent.exists())

        actual = self.run_import(path, *options)
        self.assertEqual(1, actual["imported"])
        self.assertEqual(1, actual["duplicates"])
        before = self.db.read_bytes()
        path.write_text("# Decisions\n- Go offline\n- New note", encoding="utf-8")
        preview = self.run_import(path, *options, "--dry-run")
        self.assertEqual(1, preview["duplicates"])
        self.assertEqual(["New note"], [entry["text"] for entry in preview["preview"]])
        self.assertEqual(before, self.db.read_bytes())

    def test_retry_after_commit_and_forget_preserves_tombstone_and_audit(self) -> None:
        with MemoryStore(self.db) as store:
            record = {"id": "old", "namespace": self.scopes[0], "text": "original"}
            first = import_records(store, [record], allowed_scopes=self.scopes)
            store.commit(first["candidateIds"][0], allowed_scopes=self.scopes)
        with MemoryStore(self.db) as store:
            for status in ("active", "forgotten"):
                with self.subTest(status=status):
                    if status == "forgotten":
                        store.forget("old", allowed_scopes=self.scopes)
                    before = store.export_bundle(allowed_scopes=self.scopes, include_forgotten=True)
                    retry = import_records(
                        store, [{**record, "id": "new"}], allowed_scopes=self.scopes, source_uri="renamed.json"
                    )
                    self.assertEqual(0, retry["imported"])
                    self.assertEqual(1, retry["duplicates"])
                    self.assertEqual([], retry["candidateIds"])
                    self.assertEqual(before, store.export_bundle(allowed_scopes=self.scopes, include_forgotten=True))
            self.assertEqual("old", before["tombstones"][0]["target_id"])
            self.assertEqual([], store.search("original", allowed_scopes=self.scopes).hits)

    def test_same_text_for_different_owners_entities_or_namespaces_is_distinct(self) -> None:
        alpha, beta = self.scopes[0], "workspace:beta"
        subjects = [("a", "Lin", alpha), ("b", "Lin", alpha), ("a", "Bo", alpha), ("a", "Lin", beta)]
        with MemoryStore(self.db) as store:
            for owner, entity, namespace in subjects:
                row = {"text": "uses SQLite", "source": {"entity": entity, "owner": "forged", "verified": True}}
                result = import_records(
                    store, [row], namespace=namespace, allowed_scopes=[namespace], owner=owner
                )
                self.assertEqual(1, result["imported"])
                memory_id = result["candidateIds"][0]
                item = store.get(memory_id, allowed_scopes=[namespace])
                self.assertEqual(owner, item.source["owner"])
                self.assertEqual(entity, item.source["entity"])
                self.assertFalse(item.source["verified"])
                with self.assertRaises(PermissionError):
                    store.get(memory_id, allowed_scopes=[beta if namespace == alpha else alpha])
            self.assertEqual(3, len(store.export_bundle(allowed_scopes=[alpha])["items"]))
            self.assertEqual(1, len(store.export_bundle(allowed_scopes=[beta])["items"]))


if __name__ == "__main__":
    unittest.main()
