"""Status indicator widget for the Friday overlay."""

from __future__ import annotations

import math

try:
    from PyQt6.QtCore import QTimer, Qt
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget
except ModuleNotFoundError as exc:  # pragma: no cover - fallback for headless CI without PyQt6
    if exc.name != "PyQt6":
        raise

    class QWidget:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            pass

        def update(self):
            pass

        def setFixedSize(self, *args):
            pass

        def setStyleSheet(self, *args):
            pass

    class QLabel(QWidget):  # type: ignore[no-redef]
        def __init__(self, text=""):
            super().__init__()
            self.text = text

        def setText(self, text):
            self.text = text

        def setStyleSheet(self, *args):
            pass

    class QHBoxLayout:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

        def setContentsMargins(self, *args):
            pass

        def setSpacing(self, *args):
            pass

        def addWidget(self, *args):
            pass

    class QTimer:  # type: ignore[no-redef]
        def __init__(self, *args):
            self.timeout = self

        def connect(self, *args):
            pass

        def start(self, *args):
            pass

    class Qt:  # type: ignore[no-redef]
        class AlignmentFlag:
            AlignCenter = 0

    class QColor:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

        def setAlphaF(self, *args):
            pass

    class QPainter:  # type: ignore[no-redef]
        class RenderHint:
            Antialiasing = 0

        def __init__(self, *args):
            pass

        def setRenderHint(self, *args):
            pass

        def setPen(self, *args):
            pass

        def setBrush(self, *args):
            pass

        def drawEllipse(self, *args):
            pass

from . import theme
from .qt_utils import qcolor as _qcolor


_STATUS_COLORS = {
    "idle": theme.STATUS_IDLE,
    "listening": theme.STATUS_LISTENING,
    "thinking": theme.STATUS_THINKING,
    "speaking": theme.STATUS_SPEAKING,
    "muted": "#ff5f5f",
    "planning": theme.STATUS_THINKING,
    "controlling": theme.STATUS_SPEAKING,
    "background": theme.STATUS_LISTENING,
    "yielding": theme.STATUS_THINKING,
    "needs_attention": "#f8c97b",
    "waiting": theme.STATUS_THINKING,
    "blocked": "#ff5f5f",
    "paused": "#f8c97b",
    "reconnecting": "#f8c97b",
}


class StatusDot(QWidget):
    """Small pulsing colored dot used inside the status pill."""

    def __init__(self) -> None:
        super().__init__()
        self._status = "idle"
        self._phase = 0.0
        self.setFixedSize(12, 12)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        # Idle does not pulse, so the timer starts only when status becomes active.

    def set_status(self, status: str) -> None:
        self._status = status if status in _STATUS_COLORS else "idle"
        if self._status == "idle":
            if self._timer.isActive():
                self._timer.stop()
        else:
            if not self._timer.isActive():
                self._timer.start(60)  # ~16fps is plenty for a 12px pulsing dot.
        self.update()

    def _tick(self) -> None:
        if self._status == "idle":
            return
        self._phase = (self._phase + 0.12) % (math.tau)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = _qcolor(_STATUS_COLORS.get(self._status, theme.STATUS_IDLE))
        if self._status != "idle":
            color.setAlphaF(0.65 + 0.35 * ((math.sin(self._phase) + 1.0) / 2.0))
        painter.setPen(Qt.PenStyle.NoPen if hasattr(Qt, "PenStyle") else 0)
        painter.setBrush(color)
        painter.drawEllipse(2, 2, 8, 8)


_STATUS_LABELS = {
    "idle": "idle",
    "listening": "listening",
    "thinking": "thinking…",
    "speaking": "speaking",
    "muted": "muted",
    "planning": "planning…",
    "controlling": "controlling",
    "background": "background",
    "yielding": "yielding",
    "needs_attention": "needs attention",
    "waiting": "waiting",
    "blocked": "blocked",
    "paused": "paused",
    "reconnecting": "reconnecting…",
}


class StatusBarWidget(QWidget):
    """Compact status pill displaying Friday's current state."""

    def __init__(self) -> None:
        super().__init__()
        self._status = "idle"
        self.dot = StatusDot()
        self.label = QLabel(_STATUS_LABELS["idle"])
        self.label.setStyleSheet(
            f"color: rgba(255,255,255,0.7);"
            f"font-family: {theme.FONT_MONO};"
            f"font-size: {theme.FONT_SIZE_SM}px;"
            "letter-spacing: 0.5px;"
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 12, 4)
        layout.setSpacing(7)
        layout.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.label, 0, Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(
            "background: rgba(255,255,255,0.06);"
            "border: 1px solid rgba(255,255,255,0.10);"
            "border-radius: 11px;"
        )

    def set_status(self, status: str) -> None:
        """Update the pill label and dot color."""
        self._status = status if status in _STATUS_COLORS else "idle"
        self.dot.set_status(self._status)
        self.label.setText(_STATUS_LABELS.get(self._status, self._status))
