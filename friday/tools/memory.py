"""Generic local context and memory primitives."""

from __future__ import annotations

import json

from friday.core.context_service import get_context_service
from friday.core.memory_consolidator import remember_explicit
from friday.core.memory_store import get_store
from friday.core.memory_types import MemoryKind


def recall_context(query: str, limit: int = 8) -> str:
    service = get_context_service()
    results = service.retrieve(query, max(1, min(int(limit), 20)))
    for item in results:
        service.store.mark_used(item.record.memory_id, False)
    return json.dumps(
        [
            {
                "id": item.record.memory_id,
                "kind": item.record.kind.value,
                "summary": item.record.summary,
                "confidence": item.record.confidence,
                "score": round(item.score, 4),
                "updated_at": item.record.updated_at,
            }
            for item in results
        ],
        ensure_ascii=False,
    )


def remember_context(
    summary: str,
    kind: str = "preference",
    canonical_key: str = "",
    entities: list[str] | None = None,
    injectable: bool = True,
) -> str:
    try:
        memory_kind = MemoryKind(kind)
    except ValueError:
        return f"Error: unsupported memory kind {kind!r}."
    if memory_kind == MemoryKind.EPISODE:
        return "Error: episodes are created automatically after tasks."
    record = remember_explicit(
        get_store(),
        summary,
        memory_kind,
        canonical_key,
        tuple(entities or []),
        injectable,
    )
    return json.dumps({"status": "remembered", "id": record.memory_id, "kind": record.kind.value})


def forget_context(memory_id: str = "", query: str = "") -> str:
    store = get_store()
    if memory_id:
        if store.get(memory_id) is None:
            return f"Error: memory {memory_id!r} was not found."
        store.delete(memory_id)
        return json.dumps({"status": "forgotten", "id": memory_id})
    matches = get_context_service().retrieve(query, 3)
    if len(matches) != 1:
        return json.dumps(
            {
                "status": "ambiguous",
                "matches": [
                    {"id": item.record.memory_id, "summary": item.record.summary}
                    for item in matches
                ],
            }
        )
    store.delete(matches[0].record.memory_id)
    return json.dumps({"status": "forgotten", "id": matches[0].record.memory_id})


def inspect_context(include_running_apps: bool = True) -> str:
    return json.dumps(
        get_context_service().inspect(include_running_apps),
        ensure_ascii=False,
        default=str,
    )


__all__ = ["recall_context", "remember_context", "forget_context", "inspect_context"]
