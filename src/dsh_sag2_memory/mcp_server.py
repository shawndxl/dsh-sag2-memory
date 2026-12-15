from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ConfigError, MemoryConfig, validate_name
from .models import MemoryItem, utc_now
from .sag2_engine import Sag2Engine
from .store import MemoryStore


PROTOCOL_VERSION = "2024-11-05"


class InvalidParamsError(ValueError):
    """Raised when a JSON-RPC tool argument has the wrong shape or type."""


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
        ["namespace", "kind", "text", "source"],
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
    def __init__(
        self,
        store: MemoryStore,
        server_scopes: Iterable[str],
        *,
        admin: bool = False,
        owner: str | None = None,
        namespace: str | None = None,
        sag2_index: str | Path | None = None,
    ):
        self.store = store
        self.server_scopes = frozenset(validate_name(scope, "scope") for scope in server_scopes)
        if not self.server_scopes:
            raise ConfigError("at least one scope is required")
        self.admin = admin
        self.owner = validate_name(owner, "owner") if owner is not None else None
        self.namespace = validate_name(namespace, "namespace") if namespace is not None else None
        self.sag2 = Sag2Engine(sag2_index) if sag2_index else None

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
        scopes = self.server_scopes
        if name == "memory_search":
            query = self._text(arguments, "query")
            namespace = self._optional_text(arguments, "namespace") or self.namespace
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
                sag2=self.sag2,
            ).to_dict()
        if name == "memory_propose":
            source = arguments.get("source")
            if not isinstance(source, dict):
                raise InvalidParamsError("source must be an object")
            if not isinstance(source.get("type"), str):
                raise InvalidParamsError("source.type must be a string")
            namespace = self.namespace
            if "namespace" in arguments or namespace is None:
                namespace = self._text(arguments, "namespace")
            kind = self._text(arguments, "kind")
            text = self._text(arguments, "text")
            requested_scope = arguments.get("scope", [namespace])
            if (
                not isinstance(requested_scope, list)
                or not requested_scope
                or any(not isinstance(value, str) or not value.strip() for value in requested_scope)
            ):
                raise InvalidParamsError("scope must be a non-empty array of strings")
            if namespace not in self.server_scopes:
                raise PermissionError("namespace is outside server scope")
            if not set(requested_scope).issubset(self.server_scopes):
                raise PermissionError("memory scope exceeds server scope")
            confidence = arguments.get("confidence")
            if confidence is not None and (isinstance(confidence, bool) or not isinstance(confidence, (int, float))):
                raise InvalidParamsError("confidence must be a number or null")
            source = {**source, "verified": False}
            source.pop("owner", None)
            if self.owner:
                source["owner"] = self.owner
            item = MemoryItem(
                id=f"mem_{uuid.uuid4().hex[:12]}",
                namespace=namespace,
                kind=kind,
                text=text,
                source=dict(source),
                scope=list(dict.fromkeys(requested_scope)),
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
            if not self.admin and not item.is_valid_at(datetime.now(timezone.utc)):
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
        regular = {"memory_search", "memory_propose", "memory_get"}
        tools = [tool for tool in TOOLS if self.admin or tool["name"] in regular]
        if self.namespace:
            for index, tool in enumerate(tools):
                if tool["name"] == "memory_propose":
                    schema = {**tool["inputSchema"], "required": ["kind", "text", "source"]}
                    tools[index] = {**tool, "inputSchema": schema}
        return tools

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
                    "serverInfo": {"name": "dsh-sag2-memory", "version": "0.2.0"},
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


def serve(
    store: MemoryStore,
    server_scopes: Iterable[str],
    *,
    admin: bool = False,
    owner: str | None = None,
    namespace: str | None = None,
    sag2_index: str | Path | None = None,
) -> None:
    server = McpServer(store, server_scopes, admin=admin, owner=owner, namespace=namespace, sag2_index=sag2_index)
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
    parser.add_argument("--db")
    parser.add_argument("--scope", action="append")
    parser.add_argument("--owner")
    parser.add_argument("--namespace")
    parser.add_argument("--sag2-index")
    parser.add_argument("--admin", action="store_true", help="enable commit, forget, and rebuild operations")
    args = parser.parse_args(argv)
    try:
        config = MemoryConfig.from_env(db=args.db)
        scopes = config.authorized_scopes(args.scope, admin=args.admin)
        owner = config.owner if args.owner is None else validate_name(args.owner, "owner")
        with MemoryStore(config.db) as store:
            serve(store, scopes, admin=args.admin, owner=owner, namespace=args.namespace or config.namespace,
                  sag2_index=args.sag2_index or config.sag2_index)
    except (ConfigError, OSError, sqlite3.Error) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
