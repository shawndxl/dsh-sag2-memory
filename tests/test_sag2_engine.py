from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from dsh_sag2_memory.models import MemoryItem
from dsh_sag2_memory.sag2_engine import Sag2Engine, Sag2UnavailableError


class Sag2EngineTests(unittest.TestCase):
    def test_snapshot_round_trip_when_optional_dependency_is_installed(self) -> None:
        if not Sag2Engine.available():
            self.skipTest("optional SAG2 dependency is not installed")
        with tempfile.TemporaryDirectory() as temp_dir:
            item = MemoryItem(
                id="sag2-001",
                namespace="project:dafeiyu",
                kind="fact",
                text="项目使用本地控制面",
                source={"type": "user", "id": "test"},
                scope=["project:dafeiyu"],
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


if __name__ == "__main__":
    unittest.main()
