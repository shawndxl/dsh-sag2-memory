from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from dsh_sag2_memory.mcp_server import McpServer
from dsh_sag2_memory.store import MemoryStore


class McpServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.temp_dir.name) / "memory.sqlite")
        self.server = McpServer(self.store, ["workspace:alpha"], owner="user-1")
        self.admin = McpServer(self.store, ["workspace:alpha"], admin=True, owner="user-1")

    def tearDown(self) -> None:
        self.store.close()
        self.temp_dir.cleanup()

    def test_initialize_and_tools_list(self) -> None:
        initialized = self.server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual("2024-11-05", initialized["result"]["protocolVersion"])
        listed = self.server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(3, len(listed["result"]["tools"]))
        for tool in listed["result"]["tools"]:
            self.assertNotIn("actorScopes", tool["inputSchema"].get("properties", {}))
        admin_listed = self.admin.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        self.assertEqual(6, len(admin_listed["result"]["tools"]))

    def test_configured_namespace_and_owner_cannot_expand_access(self) -> None:
        alpha = "workspace:alpha"
        server = McpServer(self.store, [alpha, "team"], namespace=alpha, owner="host")
        arguments = {"kind": "fact", "text": "note", "source": {"type": "user", "owner": "spoof", "verified": True}}
        item = server._call("memory_propose", arguments)
        self.assertEqual([alpha], item["scope"])
        self.assertEqual({"type": "user", "owner": "host", "verified": False}, item["source"])
        with self.assertRaises(PermissionError):
            server._call("memory_propose", {**arguments, "scope": ["other"]})
        with self.assertRaises(ValueError):
            server._call("memory_propose", {**arguments, "scope": []})
        with self.assertRaises(ValueError):
            McpServer(self.store, [" "])
        unowned = McpServer(self.store, [alpha])
        other = unowned._call("memory_propose", {**arguments, "namespace": alpha})
        self.assertNotIn("owner", other["source"])
        self.assertIn("namespace", unowned._tools()[1]["inputSchema"]["required"])
        self.assertNotIn("namespace", server._tools()[1]["inputSchema"]["required"])

    def test_invalid_tool_arguments_return_invalid_params(self) -> None:
        response = self.server.handle(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "memory_search", "arguments": "bad"}}
        )
        self.assertEqual(-32602, response["error"]["code"])
        self.assertEqual(-32600, self.server.handle([])["error"]["code"])
        response = self.server.handle(
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "memory_search", "arguments": {"query": None}}}
        )
        self.assertEqual(-32602, response["error"]["code"])

    def test_scope_cap_and_search_flow(self) -> None:
        denied = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "memory_search",
                    "arguments": {"query": "secret"},
                },
            }
        )
        self.assertEqual([], denied["result"]["structuredContent"]["hits"])
        proposed = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "memory_propose",
                    "arguments": {
                        "namespace": "workspace:alpha",
                        "kind": "fact",
                        "text": "MCP scope must be checked",
                        "source": {"type": "user", "id": "test"},
                        "scope": ["workspace:alpha"],
                    },
                },
            }
        )
        memory_id = proposed["result"]["structuredContent"]["id"]
        self.assertEqual("user-1", proposed["result"]["structuredContent"]["source"]["owner"])
        denied_commit = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "memory_commit",
                    "arguments": {"memoryId": memory_id},
                },
            }
        )
        self.assertEqual(-32000, denied_commit["error"]["code"])
        self.admin.handle(
            {
                "jsonrpc": "2.0",
                "id": 31,
                "method": "tools/call",
                "params": {"name": "memory_commit", "arguments": {"memoryId": memory_id}},
            }
        )
        searched = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "memory_search",
                    "arguments": {"query": "scope checked"},
                },
            }
        )
        self.assertEqual(memory_id, searched["result"]["structuredContent"]["hits"][0]["memId"])

    def test_propose_cannot_escape_server_scope(self) -> None:
        denied = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "memory_propose",
                    "arguments": {
                        "namespace": "owner",
                        "kind": "fact",
                        "text": "private",
                        "source": {"type": "user"},
                        "scope": ["owner"],
                    },
                },
            }
        )
        self.assertEqual(-32000, denied["error"]["code"])

    def test_regular_get_hides_forgotten_memory(self) -> None:
        proposed = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "memory_propose",
                    "arguments": {
                        "namespace": "workspace:alpha",
                        "kind": "fact",
                        "text": "temporary memory",
                        "source": {"type": "user"},
                        "scope": ["workspace:alpha"],
                    },
                },
            }
        )
        memory_id = proposed["result"]["structuredContent"]["id"]
        self.admin.handle(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "memory_commit", "arguments": {"memoryId": memory_id}},
            }
        )
        self.admin.handle(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "memory_forget", "arguments": {"memoryId": memory_id}},
            }
        )
        hidden = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": "memory_get", "arguments": {"memoryId": memory_id}},
            }
        )
        self.assertEqual(-32000, hidden["error"]["code"])


if __name__ == "__main__":
    unittest.main()
