from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping


SCHEMA_VERSION = 1
MEMORY_KINDS = {
    "preference",
    "fact",
    "decision",
    "lesson",
    "project",
    "task",
    "reflection",
}
MEMORY_STATUSES = {
    "candidate",
    "active",
    "rejected",
    "superseded",
    "forgotten",
    "expired",
}
SOURCE_TYPES = {"user", "task", "tool", "wiki", "import", "session"}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _optional_datetime(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be an ISO-8601 string or null")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"{field_name} must be an ISO-8601 string") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return value


@dataclass(slots=True)
class MemoryItem:
    id: str
    namespace: str
    kind: str
    text: str
    source: dict[str, Any]
    status: str = "candidate"
    scope: list[str] = field(default_factory=list)
    branch: str | None = None
    confidence: float | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    expires_at: str | None = None
    supersedes: str | None = None
    tags: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    schema_version: int = SCHEMA_VERSION

    def has_expired(self, now: datetime) -> bool:
        return any(
            value is not None and datetime.fromisoformat(value) <= now
            for value in (self.valid_until, self.expires_at)
        )

    def is_valid_at(self, now: datetime) -> bool:
        return (
            self.status == "active"
            and (not self.valid_from or datetime.fromisoformat(self.valid_from) <= now)
            and not self.has_expired(now)
        )

    def validate(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schemaVersion: {self.schema_version}")
        for name, value, limit in (
            ("id", self.id, 160),
            ("namespace", self.namespace, 240),
            ("text", self.text, 20_000),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
            if len(value) > limit:
                raise ValueError(f"{name} exceeds {limit} characters")
        if self.kind not in MEMORY_KINDS:
            raise ValueError(f"unsupported memory kind: {self.kind}")
        if self.status not in MEMORY_STATUSES:
            raise ValueError(f"unsupported memory status: {self.status}")
        if (
            not isinstance(self.source, dict)
            or not isinstance(self.source.get("type"), str)
            or self.source.get("type") not in SOURCE_TYPES
        ):
            raise ValueError("source.type must be one of the supported source types")
        if not isinstance(self.scope, list) or any(not isinstance(item, str) or not item for item in self.scope):
            raise ValueError("scope must be a list of non-empty strings")
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        self.valid_from = _optional_datetime(self.valid_from, "validFrom")
        self.valid_until = _optional_datetime(self.valid_until, "validUntil")
        self.expires_at = _optional_datetime(self.expires_at, "expiresAt")
        _optional_datetime(self.created_at, "createdAt")
        _optional_datetime(self.updated_at, "updatedAt")

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        value = asdict(self)
        value.update(
            {
                "schemaVersion": value.pop("schema_version"),
                "validFrom": value.pop("valid_from"),
                "validUntil": value.pop("valid_until"),
                "expiresAt": value.pop("expires_at"),
                "supersedes": value.pop("supersedes"),
                "createdAt": value.pop("created_at"),
                "updatedAt": value.pop("updated_at"),
            }
        )
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "MemoryItem":
        source = value.get("source", {})
        scope = value.get("scope", [])
        tags = value.get("tags", [])
        if not isinstance(source, dict):
            raise ValueError("source must be an object")
        if not isinstance(scope, list):
            raise ValueError("scope must be a list")
        if not isinstance(tags, list):
            raise ValueError("tags must be a list")
        item = cls(
            id=str(value.get("id", "")),
            namespace=str(value.get("namespace", "")),
            kind=str(value.get("kind", "")),
            text=str(value.get("text", "")),
            source=dict(source),
            status=str(value.get("status", "candidate")),
            scope=list(scope),
            branch=value.get("branch"),
            confidence=value.get("confidence"),
            valid_from=value.get("validFrom"),
            valid_until=value.get("validUntil"),
            expires_at=value.get("expiresAt"),
            supersedes=value.get("supersedes"),
            tags=list(tags),
            created_at=str(value.get("createdAt", utc_now())),
            updated_at=str(value.get("updatedAt", utc_now())),
            schema_version=int(value.get("schemaVersion", SCHEMA_VERSION)),
        )
        item.validate()
        return item


@dataclass(slots=True)
class RetrievalHit:
    memory: MemoryItem
    score: float
    matched_by: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "memId": self.memory.id,
            "text": self.memory.text,
            "score": round(self.score, 6),
            "matchedBy": self.matched_by,
            "source": self.memory.source,
            "namespace": self.memory.namespace,
            "scope": self.memory.scope,
            "validity": {
                "validFrom": self.memory.valid_from,
                "validUntil": self.memory.valid_until,
                "expiresAt": self.memory.expires_at,
            },
            "kind": self.memory.kind,
            "status": self.memory.status,
        }


@dataclass(slots=True)
class RetrievalResult:
    query: str
    hits: list[RetrievalHit]
    retrieval_status: str
    trace_id: str
    trace: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "hits": [hit.to_dict() for hit in self.hits],
            "retrievalStatus": self.retrieval_status,
            "traceId": self.trace_id,
            "trace": self.trace,
        }
