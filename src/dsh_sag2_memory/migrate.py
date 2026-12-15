"""Import memories from portable JSON, JSONL, and Markdown files.

Imported records always enter the candidate state. The caller still has to
commit them through the normal authorization path before they become visible
to retrieval.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import validate_name
from .models import MEMORY_STATUSES, SCHEMA_VERSION, MemoryItem, utc_now
from .store import MemoryStore


class ImportFormatError(ValueError):
    """Raised when an input file cannot be interpreted as memory records."""


_SKIPPED_STATUSES = {"forgotten", "expired", "rejected", "superseded"}
_BULLET_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)(.+?)\s*$")


def _format_for(path: Path, requested: str) -> str:
    if requested != "auto":
        return requested
    suffix = path.suffix.casefold()
    if suffix in {".md", ".markdown"}:
        return "markdown"
    if suffix in {".jsonl", ".ndjson"}:
        return "jsonl"
    return "json"


def _check_object(value: Any, location: str) -> None:
    if not isinstance(value, Mapping):
        raise ImportFormatError(f"{location} must be an object")
    version = value.get("schemaVersion", SCHEMA_VERSION)
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ImportFormatError(f"{location} has unsupported schemaVersion: {version!r}")


def _status(record: Mapping[str, Any], location: str) -> str:
    status = _required_text(record.get("status", "candidate"), f"{location}.status").casefold()
    if "is_deleted" in record and not isinstance(record["is_deleted"], bool):
        raise ImportFormatError(f"{location}.is_deleted must be a boolean")
    if status == "deleted" or record.get("is_deleted"):
        return "forgotten"
    if status not in MEMORY_STATUSES:
        raise ImportFormatError(f"{location} has unsupported status: {status}")
    return status


def _required_text(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ImportFormatError(f"{location} must be a non-empty string")
    return value.strip()


def _entity_records(entity: dict[str, Any], location: str) -> Iterator[dict[str, Any]]:
    name = _required_text(entity.get("name"), f"{location}.name")
    source = {"plugin": "@modelcontextprotocol/server-memory", "entity": name}
    if "entityType" in entity:
        source["entityType"] = _required_text(entity["entityType"], f"{location}.entityType")
    observations = entity.get("observations")
    if not isinstance(observations, list):
        raise ImportFormatError(f"{location}.observations must be an array")
    for index, observation in enumerate(observations):
        text = _required_text(observation, f"{location}.observations[{index}]")
        yield {
            **{key: entity[key] for key in ("namespace", "scope", "branch") if key in entity},
            "text": text,
            "source": source.copy(),
        }


def _tombstone_ids(entries: Any, location: str) -> set[str]:
    if not isinstance(entries, list):
        raise ImportFormatError(f"{location}.tombstones must be an array")
    targets = set()
    for index, entry in enumerate(entries):
        field = f"{location}.tombstones[{index}]"
        _check_object(entry, field)
        target = entry.get("target_id", entry.get("targetId"))
        targets.add(_required_text(target, f"{field}.target_id"))
    return targets


def _json_document(value: Any, location: str) -> Iterator[dict[str, Any]]:
    collection = None
    forgotten: set[str] = set()
    if isinstance(value, list):
        records = value
    else:
        _check_object(value, location)
        structured = value.get("structuredContent")
        if isinstance(structured, dict) and "entities" in structured:
            value = structured
            location = f"{location}.structuredContent"
            _check_object(value, location)
        forgotten = _tombstone_ids(value.get("tombstones", []), location)
        collection = next((key for key in ("items", "results", "memories", "entities") if key in value), None)
        if value.get("format") == "dsh-sag2-memory-export" and collection != "items":
            raise ImportFormatError(f"{location}.items must be an array")
        records = value[collection] if collection else [value]
        if collection:
            location = f"{location}.{collection}"
        if not isinstance(records, list):
            raise ImportFormatError(f"{location} must be an array")

    for index, record in enumerate(records):
        field = f"{location}[{index}]"
        _check_object(record, field)
        if record.get("type") == "relation":
            continue
        if type(record.get("id")) is int:
            record["id"] = str(record["id"])
        elif "id" in record:
            record["id"] = _required_text(record["id"], f"{field}.id")
        if "status" in record or "is_deleted" in record:
            record["status"] = _status(record, field)
        if record.get("id") in forgotten:
            record["status"] = "forgotten"
        if record.get("status") in _SKIPPED_STATUSES:
            yield record
        elif collection == "entities" or record.get("type") == "entity" or "observations" in record:
            yield from _entity_records(record, field)
        elif "memory" in record and "text" not in record:
            record["text"] = _required_text(record["memory"], f"{field}.memory")
            source = record.get("source")
            record["source"] = dict(source) if isinstance(source, dict) else {}
            record["source"].setdefault("plugin", "mem0")
            yield record
        else:
            yield record


def _json_records(content: str, fmt: str) -> Iterator[Mapping[str, Any]]:
    def unverified(record: dict[str, Any]) -> dict[str, Any]:
        record.pop("verified", None)
        return record

    documents = content.splitlines() if fmt == "jsonl" else [content]
    for line_number, document in enumerate(documents, 1):
        if fmt == "jsonl" and not document.strip():
            continue
        location = f"JSONL line {line_number}" if fmt == "jsonl" else "JSON"
        try:
            value = json.loads(document, object_hook=unverified)
        except json.JSONDecodeError as error:
            if fmt == "json":
                location += f" line {error.lineno}"
            raise ImportFormatError(f"invalid {location}, column {error.colno}: {error.msg}") from error
        if fmt == "jsonl" and not isinstance(value, dict):
            raise ImportFormatError(f"{location} must contain an object")
        yield from _json_document(value, location)


def _markdown_records(content: str) -> Iterator[Mapping[str, Any]]:
    heading: str | None = None
    paragraph: list[str] = []

    def emit_paragraph() -> Iterator[Mapping[str, Any]]:
        if paragraph:
            text = " ".join(part.strip() for part in paragraph).strip()
            if text:
                yield {"text": text, "heading": heading}
            paragraph.clear()

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped:
            yield from emit_paragraph()
            continue
        if stripped.startswith("```"):
            yield from emit_paragraph()
            continue
        if stripped.startswith("#"):
            yield from emit_paragraph()
            heading = stripped.lstrip("#").strip() or None
            continue
        bullet = _BULLET_RE.match(line)
        if bullet:
            yield from emit_paragraph()
            yield {"text": bullet.group(1), "heading": heading}
            continue
        paragraph.append(stripped)
    yield from emit_paragraph()


def read_records(path: str | Path, *, format: str = "auto") -> list[Mapping[str, Any]]:
    """Read records from a JSON bundle, JSONL file, or Markdown document."""

    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(source)
    resolved = _format_for(source, format)
    if resolved not in {"json", "jsonl", "markdown"}:
        raise ImportFormatError(f"unsupported import format: {resolved}")
    content = source.read_text(encoding="utf-8-sig")
    if resolved == "markdown":
        return list(_markdown_records(content))
    return list(_json_records(content, resolved))


def _record_text(record: Mapping[str, Any]) -> str:
    for key in ("text", "content", "memory", "value"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise ImportFormatError("memory record must contain non-empty text, content, memory, or value")


def _to_item(
    record: Mapping[str, Any],
    *,
    source_uri: str,
    namespace: str | None,
    default_namespace: str | None,
    scopes: list[str] | None,
    default_kind: str,
    owner: str | None,
    source_plugin: str | None,
) -> MemoryItem:
    target = namespace if namespace is not None else record.get("namespace", default_namespace)
    if target is None:
        raise ImportFormatError("provide --namespace, DSH_SAG2_MEMORY_NAMESPACE or a record namespace")
    selected_namespace = validate_name(target, "namespace")
    sharing = scopes if scopes is not None else record.get("scope", [selected_namespace])
    if not isinstance(sharing, list) or not sharing:
        raise ImportFormatError("scope must be a non-empty array of strings")
    selected_scope = list(dict.fromkeys(validate_name(scope, "scope") for scope in sharing))
    original_id = record.get("id")
    if original_id is not None:
        original_id = _required_text(original_id, "id")
    source_value = record.get("source", {})
    if not isinstance(source_value, Mapping):
        raise ImportFormatError("source must be an object")
    source = dict(source_value)
    source.pop("verified", None)
    if source:
        source.setdefault("original", dict(source))
    source["type"] = "import"
    source["verified"] = False
    source.setdefault("uri", source_uri)
    source.pop("owner", None)
    if owner is not None:
        source["owner"] = validate_name(owner, "owner")
    if source_plugin is not None:
        source["plugin"] = validate_name(source_plugin, "source-plugin")
    if original_id:
        source["originalId"] = original_id
    if record.get("heading"):
        source.setdefault("heading", record["heading"])
    tags = record.get("tags", [])
    if not isinstance(tags, list) or any(not isinstance(tag, str) or len(tag) > 80 for tag in tags):
        raise ImportFormatError("tags must be an array of strings up to 80 characters each")
    if record.get("branch") is not None and not isinstance(record["branch"], str):
        raise ImportFormatError("branch must be a string or null")
    confidence = record.get("confidence")
    if confidence is not None and type(confidence) not in (int, float):
        raise ImportFormatError("confidence must be a number or null")
    item = MemoryItem(
        id=original_id or f"mem_import_{uuid.uuid4().hex}",
        namespace=selected_namespace,
        kind=_required_text(record.get("kind", default_kind), "kind"),
        text=_record_text(record),
        source=source,
        status="candidate",
        scope=selected_scope,
        branch=record.get("branch"),
        confidence=confidence,
        valid_from=record.get("validFrom"),
        valid_until=record.get("validUntil"),
        expires_at=record.get("expiresAt"),
        tags=list(dict.fromkeys(tags)),
        created_at=_required_text(record.get("createdAt", utc_now()), "createdAt"),
    )
    item.validate()
    return item


def import_records(
    store: MemoryStore,
    records: Iterable[Mapping[str, Any]],
    *,
    allowed_scopes: Iterable[str],
    source_uri: str = "import",
    namespace: str | None = None,
    default_namespace: str | None = None,
    scopes: list[str] | None = None,
    default_kind: str = "fact",
    include_inactive: bool = False,
    owner: str | None = None,
    source_plugin: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import records as candidates through the store's write authorization."""

    allowed = {validate_name(scope, "allow-scope") for scope in allowed_scopes}
    if not allowed:
        raise PermissionError("import requires at least one allowed scope")
    prepared: list[MemoryItem] = []
    inactive = 0
    now = datetime.now(timezone.utc)
    for number, record in enumerate(records, 1):
        try:
            _check_object(record, "memory")
            status = _status(record, "memory")
            if status == "forgotten" or (not include_inactive and status in _SKIPPED_STATUSES):
                inactive += 1
                continue
            item = _to_item(
                record,
                source_uri=source_uri,
                namespace=namespace,
                default_namespace=default_namespace,
                scopes=scopes,
                default_kind=default_kind,
                owner=owner,
                source_plugin=source_plugin,
            )
        except ValueError as error:
            raise ImportFormatError(f"record {number}: {error}") from error
        if not include_inactive and item.has_expired(now):
            inactive += 1
            continue
        prepared.append(item)
    selected = store.propose_imports(prepared, allowed_scopes=allowed, dry_run=dry_run)
    duplicates = len(prepared) - len(selected)
    result = {
        "dryRun": dry_run,
        "imported": 0 if dry_run else len(selected),
        "skipped": inactive + duplicates,
        "inactive": inactive,
        "duplicates": duplicates,
        "candidateIds": [] if dry_run else [item.id for item in selected],
    }
    if dry_run:
        result["wouldImport"] = len(selected)
        result["preview"] = [
            {"namespace": item.namespace, "scope": item.scope, "kind": item.kind, "text": item.text[:160]}
            for item in selected[:10]
        ]
    return result
