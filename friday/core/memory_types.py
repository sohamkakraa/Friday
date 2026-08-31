"""Typed records for Friday's local cognitive state."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum


class MemoryKind(str, Enum):
    EPISODE = "episode"
    PREFERENCE = "preference"
    ROUTINE = "routine"
    ACCOUNT_MAPPING = "account_mapping"
    FACT = "fact"


class MemoryStatus(str, Enum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    DELETED = "deleted"


@dataclass(frozen=True)
class MemoryRecord:
    memory_id: str
    kind: MemoryKind
    summary: str
    search_text: str
    canonical_key: str = ""
    entities: tuple[str, ...] = ()
    confidence: float = 0.6
    salience: float = 0.5
    use_count: int = 0
    success_count: int = 0
    pinned: bool = False
    injectable: bool = True
    sensitivity: str = "normal"
    provenance: str = ""
    status: MemoryStatus = MemoryStatus.ACTIVE
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_accessed_at: float = 0.0
    expires_at: float | None = None

    @classmethod
    def create(
        cls,
        kind: MemoryKind,
        summary: str,
        *,
        search_text: str = "",
        **kwargs: object,
    ) -> "MemoryRecord":
        return cls(
            memory_id=uuid.uuid4().hex,
            kind=kind,
            summary=summary,
            search_text=search_text or summary,
            **kwargs,
        )


@dataclass(frozen=True)
class RetrievedMemory:
    record: MemoryRecord
    score: float
    reasons: tuple[str, ...] = ()


__all__ = ["MemoryKind", "MemoryRecord", "MemoryStatus", "RetrievedMemory"]
