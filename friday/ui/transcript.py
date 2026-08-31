"""Scrolling transcript panel for Friday conversations."""

from __future__ import annotations

try:
    from PyQt6.QtCore import QTimer, Qt
    from PyQt6.QtWidgets import (
        QFrame,
        QHBoxLayout,
        QLabel,
        QScrollArea,
        QVBoxLayout,
        QWidget,
    )
except ModuleNotFoundError as exc:  # pragma: no cover - fallback for headless CI without PyQt6
    if exc.name != "PyQt6":
        raise

    class QWidget:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            pass

        def setStyleSheet(self, *args):
            pass

        def setGraphicsEffect(self, *args):
            pass

        def deleteLater(self):
            pass

    class QLabel(QWidget):  # type: ignore[no-redef]
        def __init__(self, text=""):
            super().__init__()
            self.text = text

        def setWordWrap(self, *args):
            pass

        def setTextInteractionFlags(self, *args):
            pass

        def setStyleSheet(self, *args):
            pass

    class QScrollArea(QWidget):  # type: ignore[no-redef]
        def setWidgetResizable(self, *args):
            pass

        def setFrameShape(self, *args):
            pass

        def setHorizontalScrollBarPolicy(self, *args):
            pass

        def setVerticalScrollBarPolicy(self, *args):
            pass

        def setWidget(self, *args):
            pass

        def verticalScrollBar(self):
            return self

        def setValue(self, *args):
            pass

        def maximum(self):
            return 0

    class QVBoxLayout:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

        def setContentsMargins(self, *args):
            pass

        def setSpacing(self, *args):
            pass

        def addWidget(self, *args):
            pass

        def addStretch(self, *args):
            pass

        def insertWidget(self, *args):
            pass

        def removeWidget(self, *args):
            pass

    class QHBoxLayout(QVBoxLayout):  # type: ignore[no-redef]
        pass

    class QFrame:  # type: ignore[no-redef]
        class Shape:
            NoFrame = 0

    class QTimer:  # type: ignore[no-redef]
        @staticmethod
        def singleShot(_ms, slot):
            slot()

    class Qt:  # type: ignore[no-redef]
        class AlignmentFlag:
            AlignCenter = 0
            AlignRight = 1
            AlignLeft = 2

        class ScrollBarPolicy:
            ScrollBarAlwaysOff = 0
            ScrollBarAsNeeded = 1

        class TextInteractionFlag:
            TextSelectableByMouse = 0


from . import theme


class TranscriptWidget(QScrollArea):
    """Auto-scrolling chat transcript with speaker-tinted rounded bubbles.

    Streaming model: a single utterance is built up across many delta chunks. Deltas for the
    same speaker append to one bubble; a new bubble starts only when the speaker switches or
    when `finalize_line` is called (e.g. on `response.audio_transcript.done`). Tool calls are
    rendered as ephemeral muted "system" rows so the user sees what Friday is doing.
    """

    MAX_LINES = 50

    def __init__(self) -> None:
        super().__init__()
        self._rows: list[QWidget] = []
        self._bubble_labels: list[QLabel] = []
        self._active_speaker: str | None = None
        self._active_label: QLabel | None = None
        self._active_text: str = ""
        self._stick_to_bottom: bool = True

        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical {"
            "  background: transparent; width: 8px; margin: 4px 2px;"
            "}"
            "QScrollBar::handle:vertical {"
            "  background: rgba(255,255,255,0.18); border-radius: 4px; min-height: 24px;"
            "}"
            "QScrollBar::handle:vertical:hover { background: rgba(255,255,255,0.32); }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

        self._content = QWidget()
        self._content.setStyleSheet("background: transparent;")
        self._layout = QVBoxLayout(self._content)
        # Right margin is intentionally larger to keep bubbles clear of the scrollbar.
        self._layout.setContentsMargins(14, 6, 18, 12)
        self._layout.setSpacing(8)
        self._layout.addStretch(1)
        self.setWidget(self._content)

        # Track whether the user manually scrolled up; only auto-scroll if at bottom.
        scroll_bar = self.verticalScrollBar() if hasattr(self, "verticalScrollBar") else None
        if scroll_bar is not None and hasattr(scroll_bar, "valueChanged"):
            scroll_bar.valueChanged.connect(self._on_scroll_changed)

    def append_delta(self, text: str, speaker: str) -> None:
        """Append a streaming delta to the active bubble for `speaker`, creating one if needed."""
        if not text:
            return
        normalized_speaker = "user" if speaker == "user" else "friday"
        if self._active_label is None or self._active_speaker != normalized_speaker:
            self._start_new_bubble(normalized_speaker)
        self._active_text += text
        if self._active_label is not None:
            self._active_label.setText(self._active_text.strip())
        self._maybe_scroll_to_bottom()

    @property
    def has_content(self) -> bool:
        return bool(self._rows or self._active_text)

    def finalize_line(self, speaker: str | None = None) -> None:
        """Mark the active bubble as complete so the next delta starts a fresh one."""
        if speaker is not None:
            normalized = "user" if speaker == "user" else "friday"
            if self._active_speaker is not None and self._active_speaker != normalized:
                return
        # Drop empty bubbles that never received text.
        if self._active_label is not None and not self._active_text.strip():
            self._remove_active_bubble()
        self._active_label = None
        self._active_speaker = None
        self._active_text = ""

    def append_line(self, text: str, speaker: str) -> None:
        """Append a single complete message (e.g. error toast) as its own finalized bubble."""
        self.finalize_line()
        self.append_delta(text, speaker)
        self.finalize_line(speaker)

    def append_tool_line(self, text: str) -> None:
        """Append a muted, centered system row describing an in-flight tool call."""
        self.finalize_line()
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        label = QLabel(f"⟡ {text}")
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setStyleSheet(
            "background: rgb(24,26,34);"
            "border: 1px solid rgb(55,59,72);"
            f"color: {theme.TOOL_TEXT_COLOR};"
            f"font-family: {theme.FONT_MONO};"
            f"font-size: {theme.FONT_SIZE_SM}px;"
            "padding: 4px 10px;"
            f"border-radius: {theme.BUBBLE_RADIUS - 4}px;"
        )

        row_layout.addStretch(1)
        row_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignCenter)
        row_layout.addStretch(1)

        self._insert_row(row)
        self._fade_in(row)
        self._maybe_scroll_to_bottom()

    def _start_new_bubble(self, normalized_speaker: str) -> None:
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        if normalized_speaker == "user":
            text_color = theme.USER_TEXT_COLOR
            bubble_bg = theme.USER_BUBBLE_BG
            bubble_border = theme.USER_BUBBLE_BORDER
        else:
            text_color = theme.FRIDAY_TEXT_COLOR
            bubble_bg = theme.FRIDAY_BUBBLE_BG
            bubble_border = theme.FRIDAY_BUBBLE_BORDER

        label = QLabel("")
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if hasattr(label, "setMaximumWidth"):
            label.setMaximumWidth(self._current_bubble_max_width())
        label.setStyleSheet(
            f"background: {bubble_bg};"
            f"border: 1px solid {bubble_border};"
            f"color: {text_color};"
            f"font-family: {theme.FONT_UI};"
            f"font-size: {theme.FONT_SIZE_MD}px;"
            "padding: 8px 12px;"
            f"border-radius: {theme.BUBBLE_RADIUS}px;"
        )

        if normalized_speaker == "user":
            row_layout.addStretch(1)
            row_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignRight)
        else:
            row_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignLeft)
            row_layout.addStretch(1)

        self._insert_row(row)
        self._bubble_labels.append(label)
        self._fade_in(row)
        # Defer a reflow so the new label picks up the real viewport width after Qt
        # finishes the next layout pass (avoids first-bubble overflow before paint).
        QTimer.singleShot(0, self._reflow_bubbles)

        self._active_speaker = normalized_speaker
        self._active_label = label
        self._active_text = ""

    def _insert_row(self, row: QWidget) -> None:
        insert_at = max(0, self._layout.count() - 1) if hasattr(self._layout, "count") else 0
        self._layout.insertWidget(insert_at, row)
        self._rows.append(row)
        self._trim_old_rows()

    def _remove_active_bubble(self) -> None:
        if not self._rows:
            return
        row = self._rows.pop()
        if self._active_label is not None and self._active_label in self._bubble_labels:
            self._bubble_labels.remove(self._active_label)
        if hasattr(self._layout, "removeWidget"):
            self._layout.removeWidget(row)
        if hasattr(row, "deleteLater"):
            row.deleteLater()

    def _current_bubble_max_width(self) -> int:
        viewport_width = 0
        if hasattr(self, "viewport") and self.viewport() is not None:
            viewport_width = self.viewport().width()
        if viewport_width <= 0 and hasattr(self, "width"):
            viewport_width = self.width()
        if viewport_width <= 0:
            viewport_width = theme.WINDOW_W
        # Subtract layout side margins (14 each side) and reserve room for the scrollbar
        # gutter so a bubble never slides under the scrollbar when it appears.
        usable = max(140, viewport_width - 28 - theme.SCROLLBAR_RESERVE)
        return max(140, int(usable * theme.BUBBLE_MAX_WIDTH_RATIO))

    def _reflow_bubbles(self) -> None:
        max_width = self._current_bubble_max_width()
        for label in self._bubble_labels:
            if hasattr(label, "setMaximumWidth"):
                label.setMaximumWidth(max_width)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event) if hasattr(super(), "resizeEvent") else None
        self._reflow_bubbles()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().showEvent(event) if hasattr(super(), "showEvent") else None
        QTimer.singleShot(0, self._reflow_bubbles)

    def _on_scroll_changed(self, _value: int) -> None:
        scroll_bar = self.verticalScrollBar()
        if scroll_bar is None:
            return
        # Treat "within 4 pixels of bottom" as bottom (handle resize / fractional layouts).
        self._stick_to_bottom = scroll_bar.value() >= scroll_bar.maximum() - 4

    def _maybe_scroll_to_bottom(self) -> None:
        if not self._stick_to_bottom:
            return
        # Defer to next event loop tick so the freshly inserted widget contributes
        # to scrollBar.maximum() before we read it.
        QTimer.singleShot(0, self._scroll_to_bottom)

    def _fade_in(self, row: QWidget) -> None:
        """No-op placeholder.

        The previous implementation used `QGraphicsOpacityEffect` + `QPropertyAnimation`
        to fade rows in, but on macOS with translucent frameless windows the effect
        occasionally flashed bubbles out shortly after creation (animation target
        ownership ambiguity between the effect and the row). Instant render is fine —
        we keep the method so callers don't break.
        """
        return

    def _trim_old_rows(self) -> None:
        while len(self._rows) > self.MAX_LINES:
            old = self._rows.pop(0)
            self._layout.removeWidget(old)
            # Drop tracked bubble labels that lived inside the trimmed row.
            self._bubble_labels = [
                label for label in self._bubble_labels if label is not None and label.parent() is not old
            ]
            old.deleteLater()

    def _scroll_to_bottom(self) -> None:
        scroll_bar = self.verticalScrollBar()
        if scroll_bar is None:
            return
        scroll_bar.setValue(scroll_bar.maximum())
