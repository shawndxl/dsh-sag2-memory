from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

from .models import MemoryItem, utc_now
from .mcp_server import serve
from .store import MemoryStore


def default_db_path() -> str:
    configured = os.environ.get("DSH_SAG2_MEMORY_DB")
    if configured:
        return configured
    home = Path(os.environ.get("DSH_HOME", Path.home() / ".dsh"))
    return str(home / "data" / "dsh-sag2-memory.sqlite")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dsh-sag2-memory")
    parser.add_argument("--db", default=default_db_path(), help="SQLite database path")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init")

    propose = commands.add_parser("propose")
    propose.add_argument("--namespace", required=True)
    propose.add_argument("--kind", default="fact")
    propose.add_argument("--text", required=True)
    propose.add_argument("--source-type", default="user")
    propose.add_argument("--source-id")
    propose.add_argument("--scope", action="append", default=[])
    propose.add_argument("--allow-scope", action="append", required=True)
    propose.add_argument("--branch")
    propose.add_argument("--confidence", type=float)
    propose.add_argument("--expires-at")

    commit = commands.add_parser("commit")
    commit.add_argument("memory_id")
    commit.add_argument("--supersedes")
    commit.add_argument("--allow-scope", action="append", required=True)
    commit.add_argument("--admin", action="store_true")

    search = commands.add_parser("search")
    search.add_argument("--query", required=True)
    search.add_argument("--allow-scope", action="append", default=[])
    search.add_argument("--namespace")
    search.add_argument("--branch")
    search.add_argument("--top-k", type=int, default=8)

    get = commands.add_parser("get")
    get.add_argument("memory_id")
    get.add_argument("--allow-scope", action="append", required=True)
    get.add_argument("--admin", action="store_true")

    forget = commands.add_parser("forget")
    target = forget.add_mutually_exclusive_group(required=True)
    target.add_argument("--id")
    target.add_argument("--text")
    forget.add_argument("--namespace")
    forget.add_argument("--reason", default="user_request")
    forget.add_argument("--allow-scope", action="append", required=True)
    forget.add_argument("--admin", action="store_true")

    export = commands.add_parser("export")
    export.add_argument("--output")
    export.add_argument("--include-forgotten", action="store_true")
    export.add_argument("--allow-scope", action="append", required=True)
    export.add_argument("--namespace")
    export.add_argument("--admin", action="store_true")

    rebuild = commands.add_parser("rebuild")
    rebuild.add_argument("--admin", action="store_true")
    mcp = commands.add_parser("serve")
    mcp.add_argument("--scope", action="append", required=True)
    mcp.add_argument("--admin", action="store_true", help="enable commit, forget, and rebuild operations")
    return parser


def _print(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    db_path = Path(args.db)
    with MemoryStore(db_path) as store:
        try:
            if args.command == "init":
                _print({"status": "ok", "db": str(db_path)})
            elif args.command == "propose":
                source = {"type": args.source_type}
                if args.source_id:
                    source["id"] = args.source_id
                item = MemoryItem(
                    id=f"mem_{uuid.uuid4().hex[:12]}",
                    namespace=args.namespace,
                    kind=args.kind,
                    text=args.text,
                    source=source,
                    scope=args.scope,
                    branch=args.branch,
                    confidence=args.confidence,
                    expires_at=args.expires_at,
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
                _print(store.propose(item, allowed_scopes=args.allow_scope).to_dict())
            elif args.command == "commit":
                if not args.admin:
                    raise PermissionError("commit requires --admin")
                _print(store.commit(args.memory_id, allowed_scopes=args.allow_scope, supersedes=args.supersedes).to_dict())
            elif args.command == "search":
                _print(
                    store.search(
                        args.query,
                        allowed_scopes=args.allow_scope,
                        namespace=args.namespace,
                        branch=args.branch,
                        top_k=max(1, min(args.top_k, 100)),
                    ).to_dict()
                )
            elif args.command == "get":
                item = store.get(args.memory_id, allowed_scopes=args.allow_scope)
                if item is None:
                    raise KeyError(f"memory not found: {args.memory_id}")
                if item.status != "active" and not args.admin:
                    raise KeyError(f"memory not found: {args.memory_id}")
                _print(item.to_dict())
            elif args.command == "forget":
                if not args.admin:
                    raise PermissionError("forget requires --admin")
                if args.id:
                    _print(store.forget(args.id, allowed_scopes=args.allow_scope, reason=args.reason).to_dict())
                else:
                    _print({"forgotten": store.forget_text(args.text, allowed_scopes=args.allow_scope, namespace=args.namespace)})
            elif args.command == "export":
                if not args.admin:
                    raise PermissionError("export requires --admin")
                content = json.dumps(
                    store.export_bundle(
                        allowed_scopes=args.allow_scope,
                        namespace=args.namespace,
                        include_forgotten=args.include_forgotten,
                    ),
                    ensure_ascii=False,
                    indent=2,
                ) + "\n"
                if args.output:
                    Path(args.output).write_text(content, encoding="utf-8")
                    _print({"status": "ok", "output": args.output})
                else:
                    sys.stdout.write(content)
            elif args.command == "rebuild":
                if not args.admin:
                    raise PermissionError("rebuild requires --admin")
                _print(store.rebuild())
            elif args.command == "serve":
                serve(store, args.scope, admin=args.admin)
        except (KeyError, PermissionError, ValueError) as error:
            print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
            return 2
    return 0
