"""Environment-backed configuration shared by CLI and MCP entry points.

The configuration object keeps deployment concerns separate from memory data.
Namespace identifies data ownership, scope is the authorization allowlist, and
owner records the host principal that created a candidate.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


DEFAULT_TIMEOUT_MS = 30_000
MIN_TIMEOUT_MS = 1_000
MAX_TIMEOUT_MS = 300_000
MAX_NAME_LENGTH = 240


class ConfigError(ValueError):
    """Raised when deployment configuration is invalid."""


def _split_scopes(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    scopes: list[str] = []
    for raw in value.split(","):
        scope = raw.strip()
        if scope and scope not in scopes:
            scopes.append(scope)
    return tuple(scopes)


def validate_name(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{field_name} must be a string")
    value = value.strip()
    if not value:
        raise ConfigError(f"{field_name} must not be empty")
    if len(value) > MAX_NAME_LENGTH:
        raise ConfigError(f"{field_name} exceeds {MAX_NAME_LENGTH} characters")
    if any(ord(character) < 32 for character in value):
        raise ConfigError(f"{field_name} contains a control character")
    return value


def _optional_name(value: str | None, field_name: str) -> str | None:
    return None if value is None else validate_name(value, field_name)


@dataclass(frozen=True, slots=True)
class MemoryConfig:
    """Validated settings for one local memory service instance."""

    db: Path
    scopes: tuple[str, ...] = ()
    admin_scopes: tuple[str, ...] = ()
    namespace: str | None = None
    owner: str | None = None
    python_command: str = "python"
    timeout_ms: int = DEFAULT_TIMEOUT_MS
    sag2_index: Path | None = None

    def authorized_scopes(self, explicit: Iterable[str] | None = None, *, admin: bool = False) -> list[str]:
        defaults = self.admin_scopes if admin and self.admin_scopes else self.scopes
        selected = defaults if explicit is None else explicit
        scopes = list(dict.fromkeys(validate_name(scope, "scope") for scope in selected))
        if not scopes:
            raise ConfigError("at least one scope is required via --allow-scope, server --scope or DSH_SAG2_MEMORY_SCOPES")
        return scopes

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, *, db: str | None = None) -> "MemoryConfig":
        values = os.environ if environ is None else environ
        scopes = _split_scopes(values.get("DSH_SAG2_MEMORY_SCOPES"))
        if not scopes:
            scopes = _split_scopes(values.get("DSH_SAG2_MEMORY_SCOPE"))
        admin_scopes = _split_scopes(values.get("DSH_SAG2_MEMORY_ADMIN_SCOPES"))
        python_command = values.get("DSH_SAG2_MEMORY_PYTHON")
        if python_command is None:
            python_command = "python" if sys.platform == "win32" else "python3"
        timeout_text = values.get("DSH_SAG2_MEMORY_TIMEOUT_MS")
        timeout_ms = DEFAULT_TIMEOUT_MS
        if timeout_text:
            timeout_text = timeout_text.strip()
            if not timeout_text.isascii() or not timeout_text.isdecimal():
                raise ConfigError("DSH_SAG2_MEMORY_TIMEOUT_MS must be an integer")
            timeout_ms = int(timeout_text)
        index = values.get("DSH_SAG2_MEMORY_INDEX")
        return cls(
            db=Path(db or default_db_path(values)),
            scopes=scopes,
            admin_scopes=admin_scopes,
            namespace=values.get("DSH_SAG2_MEMORY_NAMESPACE"),
            owner=values.get("DSH_SAG2_MEMORY_OWNER"),
            python_command=python_command,
            timeout_ms=timeout_ms,
            sag2_index=Path(index) if index else None,
        ).validated()

    def validated(self, *, require_scopes: bool = False) -> "MemoryConfig":
        if not isinstance(self.db, Path) or not str(self.db).strip():
            raise ConfigError("db must be a non-empty path")
        scopes = tuple(dict.fromkeys(validate_name(scope, "scope") for scope in self.scopes))
        admin_scopes = tuple(dict.fromkeys(validate_name(scope, "admin scope") for scope in self.admin_scopes))
        if require_scopes and not scopes:
            raise ConfigError("at least one scope must be configured")
        namespace = _optional_name(self.namespace, "namespace")
        owner = _optional_name(self.owner, "owner")
        if not isinstance(self.python_command, str) or not self.python_command.strip():
            raise ConfigError("python command must not be empty")
        if type(self.timeout_ms) is not int or not MIN_TIMEOUT_MS <= self.timeout_ms <= MAX_TIMEOUT_MS:
            raise ConfigError(f"timeout must be between {MIN_TIMEOUT_MS} and {MAX_TIMEOUT_MS} milliseconds")
        return MemoryConfig(
            db=self.db,
            scopes=scopes,
            admin_scopes=admin_scopes,
            namespace=namespace,
            owner=owner,
            python_command=self.python_command.strip(),
            timeout_ms=self.timeout_ms,
            sag2_index=self.sag2_index,
        )


def default_db_path(environ: Mapping[str, str] | None = None) -> str:
    """Return the database path without requiring scope configuration."""

    values = os.environ if environ is None else environ
    configured = values.get("DSH_SAG2_MEMORY_DB")
    if configured:
        return configured
    home = Path(values.get("DSH_HOME") or Path.home() / ".dsh")
    return str(home / "data" / "dsh-sag2-memory.sqlite")
