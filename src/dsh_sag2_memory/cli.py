from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import ConfigError, MemoryConfig, validate_name
from .mcp_server import serve
from .migrate import import_records, read_records
from .models import MemoryItem
from .sag2_engine import Sag2Engine, Sag2UnavailableError
from .store import MemoryStore


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dsh-sag2-memory")
    parser.add_argument("--db", help="SQLite database path")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init")

    propose = commands.add_parser("propose")
    propose.add_argument("--namespace")
    propose.add_argument("--kind", default="fact")
    propose.add_argument("--text", required=True)
    propose.add_argument("--source-type", default="user")
    propose.add_argument("--source-id")
    propose.add_argument("--owner")
    propose.add_argument("--scope", action="append", help="share with a scope (defaults to the namespace)")
    propose.add_argument("--branch")
    propose.add_argument("--confidence", type=float)
    propose.add_argument("--expires-at")

    commit = commands.add_parser("commit")
    commit.add_argument("memory_id")
    commit.add_argument("--supersedes")
    commit.add_argument("--admin", action="store_true")

    search = commands.add_parser("search")
    search.add_argument("--query", required=True)
    search.add_argument("--namespace")
    search.add_argument("--sag2-index", help="try a matching authorized SAG2 snapshot, falling back to SQLite")
    search.add_argument("--branch")
    search.add_argument("--top-k", type=int, default=8)

    get = commands.add_parser("get")
    get.add_argument("memory_id")
    get.add_argument("--admin", action="store_true")

    forget = commands.add_parser("forget")
    target = forget.add_mutually_exclusive_group(required=True)
    target.add_argument("--id")
    target.add_argument("--text")
    forget.add_argument("--namespace")
    forget.add_argument("--reason")
    forget.add_argument("--admin", action="store_true")

    export = commands.add_parser("export")
    export.add_argument("--output")
    export.add_argument("--include-forgotten", action="store_true")
    export.add_argument("--namespace")
    export.add_argument("--admin", action="store_true")

    import_command = commands.add_parser("import", help="import JSON, JSONL, or Markdown as candidates")
    import_command.add_argument("--input", required=True)
    import_command.add_argument("--format", choices=["auto", "json", "jsonl", "markdown"], default="auto")
    import_command.add_argument("--namespace", help="explicitly remap all records to this namespace")
    import_command.add_argument("--scope", action="append", help="explicitly replace each record's sharing scopes")
    import_command.add_argument("--dry-run", action="store_true", help="preview validation and duplicates without writing")
    import_command.add_argument("--kind", default="fact")
    import_command.add_argument("--include-inactive", action="store_true",
                                help="include rejected, superseded and expired records, always skip forgotten records")
    import_command.add_argument("--owner")
    import_command.add_argument("--source-plugin", help="name of the source memory plugin")

    rebuild = commands.add_parser("rebuild")
    rebuild.add_argument("--admin", action="store_true")
    rebuild.add_argument("--sag2-index", help="build a separate snapshot for the authorized active memories")
    rebuild.add_argument("--namespace")
    rebuild.add_argument("--branch")
    for command in (propose, commit, search, get, forget, export, import_command, rebuild):
        command.add_argument("--allow-scope", action="append", help="caller authorization (repeatable)")
    mcp = commands.add_parser("serve")
    mcp.add_argument("--scope", action="append")
    mcp.add_argument("--owner")
    mcp.add_argument("--namespace")
    mcp.add_argument("--sag2-index")
    mcp.add_argument("--admin", action="store_true", help="enable commit, forget, and rebuild operations")
    return parser


def _print(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _write_export(output: Path, content: str, db_path: Path) -> None:
    if output.exists() and output.samefile(db_path):
        raise ValueError("export output must be separate from the memory database")
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(output)
    finally:
        temp_path.unlink(missing_ok=True)


def _configure(args: argparse.Namespace, config: MemoryConfig) -> None:
    if args.command == "init":
        return
    if args.command == "rebuild" and not args.sag2_index:
        if args.namespace or args.branch or args.allow_scope:
            raise ConfigError("scoped rebuild requires --sag2-index")
        return
    if hasattr(args, "owner"):
        args.owner = config.owner if args.owner is None else validate_name(args.owner, "owner")
    if hasattr(args, "namespace") and args.command != "import":
        args.namespace = config.namespace if args.namespace is None else validate_name(args.namespace, "namespace")
    if args.command in {"serve", "search"}:
        args.sag2_index = args.sag2_index or config.sag2_index
    if args.command == "serve":
        args.scope = config.authorized_scopes(args.scope, admin=args.admin)
        return
    args.allow_scope = config.authorized_scopes(args.allow_scope, admin=getattr(args, "admin", False))
    if args.command == "propose":
        if not args.namespace:
            raise ConfigError("namespace is required via --namespace or DSH_SAG2_MEMORY_NAMESPACE")
        args.scope = list(dict.fromkeys(validate_name(s, "scope") for s in args.scope or [args.namespace]))


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        config = MemoryConfig.from_env(db=args.db)
        _configure(args, config)
        db_path = config.db
        if args.command == "import":
            records = read_records(args.input, format=args.format)
        with MemoryStore(db_path, read_only=getattr(args, "dry_run", False)) as store:
            if args.command == "init":
                _print({"status": "ok", "db": str(db_path)})
            elif args.command == "propose":
                source = {"type": args.source_type}
                if args.source_id:
                    source["id"] = args.source_id
                if args.owner:
                    source["owner"] = args.owner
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
                        sag2=Sag2Engine(args.sag2_index) if args.sag2_index else None,
                    ).to_dict()
                )
            elif args.command == "get":
                item = store.get(args.memory_id, allowed_scopes=args.allow_scope)
                if item is None:
                    raise KeyError(f"memory not found: {args.memory_id}")
                if not args.admin and not item.is_valid_at(datetime.now(timezone.utc)):
                    raise KeyError(f"memory not found: {args.memory_id}")
                _print(item.to_dict())
            elif args.command == "forget":
                if not args.admin:
                    raise PermissionError("forget requires --admin")
                if args.id:
                    _print(store.forget(args.id, allowed_scopes=args.allow_scope, reason=args.reason or "user_request").to_dict())
                else:
                    count = store.forget_text(
                        args.text, allowed_scopes=args.allow_scope, namespace=args.namespace,
                        reason=args.reason or "exact_text_request",
                    )
                    _print({"forgotten": count})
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
                    _write_export(Path(args.output), content, db_path)
                    _print({"status": "ok", "output": args.output})
                else:
                    sys.stdout.write(content)
            elif args.command == "import":
                _print(
                    import_records(
                        store,
                        records,
                        allowed_scopes=args.allow_scope,
                        source_uri=str(Path(args.input)),
                        namespace=args.namespace,
                        default_namespace=config.namespace,
                        scopes=args.scope,
                        dry_run=args.dry_run,
                        default_kind=args.kind,
                        include_inactive=args.include_inactive,
                        owner=args.owner,
                        source_plugin=args.source_plugin,
                    )
                )
            elif args.command == "rebuild":
                if not args.admin:
                    raise PermissionError("rebuild requires --admin")
                if args.sag2_index:
                    _print(store.rebuild_sag2(
                        Sag2Engine(args.sag2_index), allowed_scopes=args.allow_scope,
                        namespace=args.namespace, branch=args.branch,
                    ))
                else:
                    _print(store.rebuild())
            elif args.command == "serve":
                serve(store, args.scope, admin=args.admin, owner=args.owner,
                      namespace=args.namespace, sag2_index=args.sag2_index)
    except (KeyError, OSError, ValueError, sqlite3.Error, Sag2UnavailableError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0
