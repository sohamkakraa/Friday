"""Local runtime/context composition with bounded memory retrieval."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from friday.tools import apps, browser

from . import context as runtime_context
from .execution import STORE as EXECUTION_STORE
from .memory_retrieval import render_memory_block, retrieve
from .memory_store import MemoryStore, get_store
from .memory_types import MemoryKind, RetrievedMemory
from .privacy import sanitize_provider_url


@dataclass(frozen=True)
class ContextSnapshot:
    runtime: dict[str, Any]
    frontmost_app: str
    current_tab: str
    running_apps: str
    active_goal: str = ""
    active_target: str = ""


class ContextService:
    def __init__(self, store: MemoryStore | None = None, prompt_budget: int = 4_000) -> None:
        self.store = store or get_store()
        self.prompt_budget = prompt_budget

    def snapshot(self, include_running_apps: bool = False) -> ContextSnapshot:
        run = EXECUTION_STORE.active_run()
        raw_tab = browser.get_current_tab()
        match = re.search(r"(?i)https?://[^\s<>\"]+", raw_tab)
        current_tab = sanitize_provider_url(match.group(0)) if match else ""
        return ContextSnapshot(
            runtime=runtime_context.build_runtime_context(),
            frontmost_app=apps.get_frontmost_app(),
            current_tab=current_tab or "Unavailable",
            running_apps=apps.get_running_apps() if include_running_apps else "",
            active_goal=run.goal if run else "",
            active_target=run.target_context if run else "",
        )

    @staticmethod
    def _memory_policy() -> Any | None:
        try:
            from friday.core import settings

            return settings.get()
        except Exception:
            return None

    @staticmethod
    def _allowed_sensitivity(record: Any, inject_personal: bool) -> bool:
        if record.sensitivity == "normal":
            return True
        return record.sensitivity == "personal" and inject_personal

    def _current_prompt_budget(self) -> int:
        policy = self._memory_policy()
        try:
            return max(
                500,
                min(
                    int(getattr(policy, "memory_prompt_budget", self.prompt_budget)),
                    16_000,
                ),
            )
        except (TypeError, ValueError):
            return self.prompt_budget

    def retrieve(
        self, query: str, limit: int = 8, *, automatic: bool = False
    ) -> list[RetrievedMemory]:
        policy = self._memory_policy()
        if policy is None or not getattr(policy, "memory_enabled", False):
            return []
        if automatic and not getattr(policy, "memory_auto_retrieve", False):
            return []
        results = retrieve(self.store, query, limit)
        return [
            item
            for item in results
            if self._allowed_sensitivity(
                item.record, bool(getattr(policy, "memory_inject_personal", False))
            )
        ]

    def context_for_query(self, query: str) -> str:
        snap = self.snapshot()
        lines = [
            "CURRENT LOCAL CONTEXT:",
            f"- Frontmost app: {snap.frontmost_app}",
            f"- Current browser tab: {snap.current_tab}",
        ]
        if snap.active_goal:
            lines.append(f"- Active task: {snap.active_goal} ({snap.active_target})")
        memory = render_memory_block(
            self.retrieve(query, automatic=True), self._current_prompt_budget()
        )
        if memory:
            lines.extend(["", memory])
        return "\n".join(lines)

    def hot_memory_block(self, limit: int = 12) -> str:
        policy = self._memory_policy()
        if (
            policy is None
            or not getattr(policy, "memory_enabled", False)
            or not getattr(policy, "memory_auto_retrieve", False)
        ):
            return ""
        records = [
            record for record in self.store.list()
            if record.kind in {
                MemoryKind.PREFERENCE, MemoryKind.ACCOUNT_MAPPING, MemoryKind.ROUTINE
            }
            and record.injectable
            and self._allowed_sensitivity(
                record, bool(getattr(policy, "memory_inject_personal", False))
            )
            and (record.pinned or record.use_count >= 2)
        ][:limit]
        return render_memory_block(
            [RetrievedMemory(record, 1.0, ("hot",)) for record in records],
            self._current_prompt_budget(),
        )

    def inspect(self, include_running_apps: bool = True) -> dict[str, Any]:
        return asdict(self.snapshot(include_running_apps=include_running_apps))


_SERVICE: ContextService | None = None


def get_context_service() -> ContextService:
    global _SERVICE
    if _SERVICE is None:
        try:
            from friday.core import settings
            budget = settings.get().memory_prompt_budget
        except Exception:
            budget = 4000
        _SERVICE = ContextService(prompt_budget=budget)
    return _SERVICE


__all__ = ["ContextService", "ContextSnapshot", "get_context_service"]
