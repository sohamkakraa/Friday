"""Tool history dialog for Friday.

Shows every tool call Friday has made this session, grouped into parallel
batches (one batch per Realtime `response_id`). Each batch renders as a
collapsible card with status icons, durations, and short result previews. The
dialog subscribes to `friday.core.tool_history.LOG` and repaints live as new
calls land — open it once and leave it open during a research turn to watch
parallel work happen in real time.
"""

from __future__ import annotations

import logging
from typing import Optional

try:
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import (
        QDialog,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QScrollArea,
        QVBoxLayout,
        QWidget,
    )
except ModuleNotFoundError:  # pragma: no cover - headless fallback
    QDialog = object  # type: ignore[assignment, misc]
    pyqtSignal = None  # type: ignore[assignment]

from friday.core import tool_history
from friday.ui import theme

LOGGER = logging.getLogger(__name__)


_STATUS_GLYPHS: dict[str, tuple[str, str]] = {
    # status → (glyph, color)
    "running": ("◐", "#f59e0b"),
    "ok": ("✓", "#22c55e"),
    "blocked": ("⚠", "#fbbf24"),
    "error": ("✗", "#ef4444"),
}


class ToolHistoryDialog(QDialog):  # type: ignore[misc]
    """Non-modal dialog. Repaints live as tool history mutates."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:  # type: ignore[name-defined]
        super().__init__(parent)
        self.setWindowTitle("Friday — Tool History")
        try:
            self.setModal(False)
            self.resize(560, 520)
        except Exception:  # noqa: BLE001
            pass

        # Repaint is throttled with a single-shot timer so a burst of N
        # parallel tool finishes doesn't trigger N full rebuilds back-to-back.
        self._repaint_timer = QTimer(self)
        self._repaint_timer.setSingleShot(True)
        self._repaint_timer.setInterval(60)
        self._repaint_timer.timeout.connect(self._rebuild)

        self._build_ui()

        # Subscribe to the in-process log. The callback runs on whatever thread
        # mutates the log (usually the asyncio thread); using QTimer.singleShot
        # with 0 marshals back onto the Qt main thread.
        tool_history.LOG.subscribe(self._schedule_rebuild)
        self._rebuild()

    # ----- UI scaffolding -------------------------------------------------

    def _build_ui(self) -> None:
        self.setStyleSheet(
            f"QDialog {{ background: {theme.BG_COLOR}; }}"
            f"QLabel {{ color: rgba(245,245,250,0.92); font-family: {theme.FONT_UI}; }}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("Tool history")
        title.setStyleSheet(
            f"color: rgba(255,255,255,0.92); font-family: {theme.FONT_UI};"
            f"font-size: {theme.FONT_SIZE_LG}px; font-weight: 600;"
        )
        self.subtitle = QLabel("No tool calls yet.")
        self.subtitle.setStyleSheet(
            f"color: rgba(255,255,255,0.48); font-family: {theme.FONT_MONO};"
            f"font-size: {theme.FONT_SIZE_SM}px;"
        )
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.subtitle)

        clear_btn = QPushButton("Clear")
        clear_btn.setStyleSheet(
            "QPushButton {"
            "  background: rgba(255,255,255,0.06); color: rgba(255,255,255,0.75);"
            "  border: 1px solid rgba(255,255,255,0.10); border-radius: 6px;"
            "  padding: 3px 10px; }"
            "QPushButton:hover { background: rgba(255,255,255,0.12); }"
        )
        clear_btn.clicked.connect(self._on_clear)
        header.addWidget(clear_btn)

        root.addLayout(header)

        # Scrollable list of batch cards.
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { background: rgba(0,0,0,0); width: 8px; }"
            "QScrollBar::handle:vertical {"
            "  background: rgba(255,255,255,0.18); border-radius: 4px;"
            "}"
        )
        self._content = QWidget()
        self._content.setStyleSheet("background: transparent;")
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(8)
        self._content_layout.addStretch(1)
        self._scroll.setWidget(self._content)

        root.addWidget(self._scroll, 1)

    # ----- live update plumbing -------------------------------------------

    def _schedule_rebuild(self) -> None:
        # Hop onto the Qt main thread; this callback can fire from asyncio.
        try:
            QTimer.singleShot(0, self._repaint_timer.start)
        except Exception:  # noqa: BLE001
            self._repaint_timer.start()

    def _on_clear(self) -> None:
        tool_history.LOG.clear()

    def closeEvent(self, event) -> None:  # noqa: N802
        tool_history.LOG.unsubscribe(self._schedule_rebuild)
        super().closeEvent(event)

    def _rebuild(self) -> None:
        entries = tool_history.LOG.snapshot()

        # Wipe existing rows (everything except the trailing stretch).
        while self._content_layout.count() > 1:
            item = self._content_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        if not entries:
            self.subtitle.setText("No tool calls yet.")
            empty = QLabel(
                "Tools will appear here as Friday calls them. Parallel calls\n"
                "(same response) are grouped into one batch."
            )
            empty.setStyleSheet(
                f"color: rgba(255,255,255,0.40); font-family: {theme.FONT_UI};"
                f"font-size: {theme.FONT_SIZE_MD}px; padding: 30px 6px;"
            )
            try:
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            self._content_layout.insertWidget(0, empty)
            return

        # Group entries by response_id, preserving order of first appearance.
        batches: list[tuple[str, list[tool_history.ToolEntry]]] = []
        index: dict[str, int] = {}
        for e in entries:
            key = e.response_id or e.entry_id  # ungrouped entries stand alone
            if key not in index:
                index[key] = len(batches)
                batches.append((key, []))
            batches[index[key]][1].append(e)

        total = len(entries)
        parallel_batches = sum(1 for _, items in batches if len(items) > 1)
        self.subtitle.setText(
            f"{total} call{'s' if total != 1 else ''}  ·  "
            f"{len(batches)} batch{'es' if len(batches) != 1 else ''}  ·  "
            f"{parallel_batches} parallel"
        )

        # Newest batch on top — easier to watch live work without scrolling.
        for _key, items in reversed(batches):
            self._content_layout.insertWidget(0, self._build_batch_card(items))

    # ----- per-batch rendering -------------------------------------------

    def _build_batch_card(self, items: list[tool_history.ToolEntry]) -> QWidget:
        card = QWidget()
        is_parallel = len(items) > 1
        accent = "rgba(59, 130, 246, 0.32)" if is_parallel else "rgba(255,255,255,0.08)"
        card.setStyleSheet(
            "QWidget {"
            "  background: rgba(255,255,255,0.03);"
            f"  border: 1px solid {accent};"
            "  border-radius: 10px;"
            "}"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        # Header row: timestamp · "parallel batch (N)" or "single call" · total ms
        first = items[0]
        last_done = max((e.finished_at or e.started_at) for e in items)
        batch_ms = int((last_done - first.started_at) * 1000)
        try:
            import time as _t

            ts = _t.strftime("%H:%M:%S", _t.localtime(first.started_at))
        except Exception:  # noqa: BLE001
            ts = "--:--:--"

        kind = (
            f"parallel batch ({len(items)} tools)" if is_parallel else "single call"
        )
        header = QLabel(f"{ts}   ·   {kind}   ·   {batch_ms} ms")
        header.setStyleSheet(
            f"color: rgba(255,255,255,0.68); font-family: {theme.FONT_MONO};"
            f"font-size: {theme.FONT_SIZE_SM}px; letter-spacing: 0.5px;"
            "background: transparent; border: none;"
        )
        layout.addWidget(header)

        for e in items:
            layout.addWidget(self._build_entry_row(e))

        return card

    def _build_entry_row(self, e: tool_history.ToolEntry) -> QWidget:
        row = QWidget()
        row.setStyleSheet("QWidget { background: transparent; border: none; }")
        outer = QVBoxLayout(row)
        outer.setContentsMargins(8, 4, 4, 4)
        outer.setSpacing(2)

        glyph, color = _STATUS_GLYPHS.get(e.status, _STATUS_GLYPHS["running"])
        duration = (
            f"{e.duration_ms} ms" if e.duration_ms is not None else "running…"
        )
        title = QLabel(
            f"<span style='color:{color}; font-weight:600;'>{glyph}</span>  "
            f"<span style='color:rgba(245,245,250,0.92); font-weight:600;'>"
            f"{_escape(e.name)}</span>"
            f"<span style='color:rgba(255,255,255,0.45);'>"
            f"({_escape(e.args_preview)})</span>"
            f"<span style='color:rgba(255,255,255,0.35); float:right;'>"
            f"  {duration}</span>"
        )
        try:
            title.setTextFormat(Qt.TextFormat.RichText)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        title.setStyleSheet(
            f"font-family: {theme.FONT_UI}; font-size: {theme.FONT_SIZE_MD}px;"
        )
        outer.addWidget(title)

        if e.result_preview:
            preview = QLabel(_escape(e.result_preview))
            preview.setStyleSheet(
                f"color: rgba(255,255,255,0.55); font-family: {theme.FONT_MONO};"
                f"font-size: {theme.FONT_SIZE_SM}px; padding-left: 18px;"
            )
            try:
                preview.setWordWrap(True)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            outer.addWidget(preview)

        return row


def _escape(text: str) -> str:
    """Minimal HTML-escape so user/model strings can't break the rich label."""
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


__all__ = ["ToolHistoryDialog"]
