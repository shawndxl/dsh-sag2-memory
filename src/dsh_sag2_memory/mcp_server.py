from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .models import MemoryItem, utc_now
from .store import MemoryStore


PROTOCOL_VERSION = "2024-11-05"


class InvalidParamsError(ValueError):
    """Raised when a JSON-RPC tool argument has the wrong shape or type."""


def default_db_path() -> str:
    configured = os.environ.get("DSH_SAG2_MEMORY_DB")
    if configured:
        return configured
    home = Path(os.environ.get("DSH_HOME", Path.home() / ".dsh"))
    return str(home / "data" / "dsh-sag2-memory.sqlite")


def _json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


TOOLS = [
    _tool(
        "memory_search",
        "Search visible DSH memories and return source-backed hits.",
        {
            "query": {"type": "string"},
            "namespace": {"type": ["string", "null"]},
            "branch": {"type": ["string", "null"]},
            "topK": {"type": "integer", "minimum": 1, "maximum": 100},
        },
        ["query"],
    ),
    _tool(
        "memory_propose",
        "Create a candidate memory that is excluded from search until committed.",
        {
            "namespace": {"type": "string"},
            "kind": {"type": "string"},
            "text": {"type": "string"},
            "source": {"type": "object"},
            "scope": {"type": "array", "items": {"type": "string"}},
            "branch": {"type": ["string", "null"]},
            "confidence": {"type": ["number", "null"]},
            "expiresAt": {"type": ["string", "null"]},
        },
        ["namespace", "kind", "text", "source", "scope"],
    ),
    _tool(
        "memory_commit",
        "Commit a candidate memory and optionally supersede a memory in the same namespace.",
        {
            "memoryId": {"type": "string"},
            "supersedes": {"type": ["string", "null"]},
        },
        ["memoryId"],
    ),
    _tool(
        "memory_get",
        "Read one memory after scope authorization.",
        {
            "memoryId": {"type": "string"},
        },
        ["memoryId"],
    ),
    _tool(
        "memory_forget",
        "Forget one memory and create a tombstone.",
        {
            "memoryId": {"type": "string"},
            "reason": {"type": "string"},
        },
        ["memoryId"],
    ),
    _tool(
        "memory_rebuild",
        "Rebuild the local search index from the fact store.",
        {},
        [],
    ),
]


class McpServer:
    def __init__(self, store: MemoryStore, server_scopes: Iterable[str], *, admin: bool = False):
        self.store = store
        self.server_scopes = {scope for scope in server_scopes if scope}
        self.admin = admin

    def _scopes(self) -> list[str]:
        if not self.server_scopes:
            raise PermissionError("server has no configured scopes")
        return sorted(self.server_scopes)

    def _require_admin(self, name: str) -> None:
        if not self.admin:
            raise PermissionError(f"{name} requires administrator mode")

    @staticmethod
    def _text(arguments: dict[str, Any], name: str) -> str:
        value = arguments.get(name)
        if not isinstance(value, str) or not value.strip():
            raise InvalidParamsError(f"{name} must be a non-empty string")
        return value

    @staticmethod
    def _optional_text(arguments: dict[str, Any], name: str) -> str | None:
        value = arguments.get(name)
        if value is not None and not isinstance(value, str):
            raise InvalidParamsError(f"{name} must be a string or null")
        return value

    def _call(self, name: str, arguments: dict[str, Any]) -> object:
        scopes = self._scopes()
        if name == "memory_search":
            query = self._text(arguments, "query")
            namespace = self._optional_text(arguments, "namespace")
            branch = self._optional_text(arguments, "branch")
            top_k = arguments.get("topK", 8)
            if isinstance(top_k, bool) or not isinstance(top_k, int):
                raise InvalidParamsError("topK must be an integer")
            if not 1 <= top_k <= 100:
                raise InvalidParamsError("topK must be between 1 and 100")
            return self.store.search(
                query,
                allowed_scopes=scopes,
                namespace=namespace,
                branch=branch,
                top_k=top_k,
            ).to_dict()
        if name == "memory_propose":
            source = arguments.get("source")
            if not isinstance(source, dict):
                raise InvalidParamsError("source must be an object")
            if not isinstance(source.get("type"), str):
                raise InvalidParamsError("source.type must be a string")
            namespace = self._text(arguments, "namespace")
            kind = self._text(arguments, "kind")
            text = self._text(arguments, "text")
            requested_scope = arguments.get("scope")
            if (
                not isinstance(requested_scope, list)
                or not requested_scope
                or any(not isinstance(value, str) or not value.strip() for value in requested_scope)
            ):
                raise InvalidParamsError("scope must be a non-empty array of strings")
            if namespace not in self.server_scopes:
                raise PermissionError("namespace is outside server scope")
            if not requested_scope or not set(requested_scope).issubset(self.server_scopes):
                raise PermissionError("memory scope exceeds server scope")
            confidence = arguments.get("confidence")
            if confidence is not None and (isinstance(confidence, bool) or not isinstance(confidence, (int, float))):
                raise InvalidParamsError("confidence must be a number or null")
            source = {**source, "verified": False}
            item = MemoryItem(
                id=f"mem_{uuid.uuid4().hex[:12]}",
                namespace=namespace,
                kind=kind,
                text=text,
                source=dict(source),
                scope=requested_scope,
                branch=self._optional_text(arguments, "branch"),
                confidence=confidence,
                expires_at=self._optional_text(arguments, "expiresAt"),
                created_at=utc_now(),
                updated_at=utc_now(),
            )
            return self.store.propose(item, allowed_scopes=scopes).to_dict()
        if name == "memory_commit":
            self._require_admin(name)
            memory_id = self._text(arguments, "memoryId")
            return self.store.commit(
                memory_id,
                allowed_scopes=scopes,
                supersedes=self._optional_text(arguments, "supersedes"),
            ).to_dict()
        if name == "memory_get":
            item = self.store.get(self._text(arguments, "memoryId"), allowed_scopes=scopes)
            if item is None:
                raise KeyError("memory not found")
            if item.status != "active" and not self.admin:
                raise KeyError("memory not found")
            return item.to_dict()
        if name == "memory_forget":
            self._require_admin(name)
            reason = arguments.get("reason", "mcp_request")
            if not isinstance(reason, str):
                raise InvalidParamsError("reason must be a string")
            return self.store.forget(
                self._text(arguments, "memoryId"),
                allowed_scopes=scopes,
                reason=reason,
            ).to_dict()
        if name == "memory_rebuild":
            self._require_admin(name)
            return self.store.rebuild()
        raise KeyError(f"unknown tool: {name}")

    def _tools(self) -> list[dict[str, Any]]:
        if self.admin:
            return TOOLS
        return [tool for tool in TOOLS if tool["name"] in {"memory_search", "memory_propose", "memory_get"}]

    def handle(self, request: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(request, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "invalid request"},
            }
        method = request.get("method")
        request_id = request.get("id")
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "dsh-sag2-memory", "version": "0.1.1"},
                },
            }
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": self._tools()}}
        if method == "tools/call":
            params = request.get("params")
            if not isinstance(params, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32602, "message": "tools/call params must be an object"},
                }
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or not isinstance(arguments, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32602, "message": "tools/call requires a tool name and object arguments"},
                }
            try:
                result = self._call(name, arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"content": [{"type": "text", "text": _json_text(result)}], "structuredContent": result},
                }
            except InvalidParamsError as error:
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32602, "message": str(error)},
                }
            except (KeyError, PermissionError, ValueError, TypeError) as error:
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32000, "message": str(error)},
                }
            except sqlite3.Error:
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32603, "message": "memory storage failure"},
                }
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        }


def serve(store: MemoryStore, server_scopes: Iterable[str], *, admin: bool = False) -> None:
    server = McpServer(store, server_scopes, admin=admin)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            response = server.handle(request)
        except (json.JSONDecodeError, TypeError) as error:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(error)}}
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dsh-sag2-memory-mcp")
    parser.add_argument("--db", default=default_db_path())
    parser.add_argument("--scope", action="append", required=True)
    parser.add_argument("--admin", action="store_true", help="enable commit, forget, and rebuild operations")
    args = parser.parse_args(argv)
    with MemoryStore(args.db) as store:
        serve(store, args.scope, admin=args.admin)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
