from __future__ import annotations

import json
import unittest
from pathlib import Path

from dsh_sag2_memory.models import MEMORY_KINDS, MEMORY_STATUSES, SOURCE_TYPES


class SchemaTests(unittest.TestCase):
    def test_schema_declares_runtime_enums(self) -> None:
        path = Path(__file__).parents[1] / "schema" / "memory-item.schema.json"
        schema = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("urn:dsh-sag2-memory:memory-item:1", schema["$id"])
        properties = schema["properties"]
        self.assertEqual(MEMORY_KINDS, set(properties["kind"]["enum"]))
        self.assertEqual(MEMORY_STATUSES, set(properties["status"]["enum"]))
        self.assertEqual(SOURCE_TYPES, set(properties["source"]["properties"]["type"]["enum"]))
        self.assertTrue(set(schema["required"]).issubset(properties))


if __name__ == "__main__":
    unittest.main()
