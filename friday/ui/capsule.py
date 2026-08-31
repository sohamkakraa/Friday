"""Compact, persistent status surface for Friday."""

from __future__ import annotations

import math

from PyQt6.QtCore import QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import theme


class CapsuleWaveform(QWidget):
    """Five animated bars that communicate state in very little space."""

    def __init__(self) -> None:
        super().__init__()
        self._mode = "idle"
        self._level = 0.0
        self._phase = 0.0
        self.setFixedSize(32, 26)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(70)

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self.update()

    def set_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def _tick(self) -> None:
        self._phase = (self._phase + 0.22) % math.tau
        if self._mode != "idle":
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color_value = {
            "listening": theme.STATUS_LISTENING,
            "thinking": theme.STATUS_THINKING,
            "planning": theme.STATUS_THINKING,
            "speaking": theme.STATUS_SPEAKING,
            "controlling": theme.STATUS_CONTROLLING,
            "background": theme.STATUS_CONTROLLING,
            "yielding": theme.STATUS_WAITING,
            "needs_attention": theme.STATUS_BLOCKED,
            "waiting": theme.STATUS_WAITING,
            "blocked": theme.STATUS_BLOCKED,
        }.get(self._mode)
        color = QColor(color_value) if color_value else QColor(255, 255, 255, 125)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        for index in range(5):
            activity = (math.sin(self._phase + index * 0.9) + 1.0) / 2.0
            if self._mode == "idle":
                activity = 0.12
            elif self._mode == "listening":
                activity = max(activity * 0.55, self._level)
            height = 4 + int(activity * 17)
            painter.drawRoundedRect(2 + index * 6, (26 - height) // 2, 4, height, 2, 2)


class CapsuleWidget(QWidget):
    """Always-visible identity, status, progress, and emergency control."""

    expand_requested = pyqtSignal()
    stop_requested = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self._status_text = "Ready"
        self._activity_detail = ""
        self._press_position = None
        self.setObjectName("fridayCapsule")
        self.setAccessibleName("Friday capsule")
        self.setFixedHeight(theme.CAPSULE_H)
        self.setStyleSheet(
            "#fridayCapsule {"
            f"background: {theme.BG_COLOR};"
            f"border: 1px solid {theme.BORDER_COLOR};"
            f"border-radius: {theme.CAPSULE_RADIUS}px;"
            "}"
        )

        outer = QHBoxLayout(self)
        self._layout = outer
        outer.setContentsMargins(14, 6, 8, 6)
        outer.setSpacing(9)

        self.waveform = CapsuleWaveform()
        outer.addWidget(self.waveform, 0, Qt.AlignmentFlag.AlignVCenter)

        self.primary_label = QLabel("Ready")
        self.primary_label.setStyleSheet(
            f"color: {theme.FRIDAY_TEXT_COLOR}; font-family: {theme.FONT_UI};"
            "font-size: 14px; font-weight: 600;"
            "background: transparent; border: none;"
        )
        self.primary_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.secondary_label = QLabel("")
        self.secondary_label.setStyleSheet(
            "color: rgba(255,255,255,0.36);"
            f"font-family: {theme.FONT_MONO}; font-size: 9px;"
            "background: transparent; border: none;"
        )
        self.secondary_label.setVisible(False)
        outer.addWidget(self.primary_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self.stop_button = QPushButton("STOP")
        self.stop_button.setAccessibleName("Stop Friday")
        self.stop_button.setToolTip("Stop speech, tools, and Computer Use")
        self.stop_button.setStyleSheet(theme.DANGER_BUTTON_QSS)
        self.stop_button.setFixedHeight(28)
        self.stop_button.setVisible(False)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        outer.addWidget(self.stop_button)

        self.expand_button = QPushButton("⌄")
        self.expand_button.setAccessibleName("Open execution sheet")
        self.expand_button.setToolTip("Open execution sheet")
        self.expand_button.setFixedSize(24, 28)
        self.expand_button.setStyleSheet(
            "QPushButton{background:transparent;border:none;color:rgb(139,147,164);font-size:14px;}"
            "QPushButton:hover{color:white;background:rgb(29,33,43);border-radius:10px;}"
        )
        self.expand_button.clicked.connect(self.expand_requested.emit)
        outer.addWidget(self.expand_button)

    def add_trailing_control(self, widget: QWidget) -> None:
        """Insert a compact control immediately before STOP/expand."""
        index = max(0, self._layout.count() - 2)
        self._layout.insertWidget(index, widget)

    def set_status(self, status: str) -> None:
        normalized = status or "idle"
        self.waveform.set_mode(normalized)
        label = {
            "idle": "Ready",
            "listening": "Listening",
            "thinking": "Thinking",
            "planning": "Planning",
            "speaking": "Speaking",
            "controlling": "Controlling Mac",
            "background": "Working in background",
            "yielding": "Yielding to you",
            "needs_attention": "Needs attention",
            "waiting": "Waiting for you",
            "blocked": "Blocked",
            "paused": "Paused",
            "reconnecting": "Reconnecting",
        }.get(normalized, normalized.replace("_", " ").title())
        self._status_text = label
        if not self._activity_detail:
            self.primary_label.setText(label)
        self.stop_button.setVisible(
            normalized in {"controlling", "background", "thinking", "planning", "speaking"}
        )
        self._render_secondary()

    def set_audio_level(self, level: float) -> None:
        self.waveform.set_level(level)

    def set_activity(
        self,
        *,
        title: str = "",
        target: str = "",
        completed: int = 0,
        total: int = 0,
    ) -> None:
        if title.strip():
            self.primary_label.setText(title.strip())
        else:
            self.primary_label.setText(self._status_text)
        details: list[str] = []
        if total:
            details.append(f"{completed}/{total} steps")
        if target:
            details.append(target)
        self._activity_detail = " · ".join(details)
        self._render_secondary()

    def _render_secondary(self) -> None:
        parts = [part for part in (self._status_text, self._activity_detail) if part]
        self.secondary_label.setText(" · ".join(parts))

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.expand_requested.emit()
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_position = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._press_position is not None
        ):
            distance = (
                event.position().toPoint() - self._press_position
            ).manhattanLength()
            self._press_position = None
            if distance <= 5:
                self.expand_requested.emit()
        super().mouseReleaseEvent(event)


__all__ = ["CapsuleWaveform", "CapsuleWidget"]
