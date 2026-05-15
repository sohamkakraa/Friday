"""Animated waveform visualizer widget for the Friday overlay."""

from __future__ import annotations

import math
import random

try:
    from PyQt6.QtCore import QTimer, Qt
    from PyQt6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPen
    from PyQt6.QtWidgets import QWidget
except ModuleNotFoundError as exc:  # pragma: no cover - fallback for headless CI without PyQt6
    if exc.name != "PyQt6":
        raise

    class QWidget:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            pass

        def setMinimumHeight(self, *args):
            pass

        def height(self):
            return 70

        def width(self):
            return 380

        def update(self):
            pass

    class QTimer:  # type: ignore[no-redef]
        def __init__(self, *args):
            self.timeout = self

        def connect(self, *args):
            pass

        def start(self, *args):
            pass

    class Qt:  # type: ignore[no-redef]
        class PenCapStyle:
            RoundCap = 0

    class QBrush:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

    class QColor:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

    class QLinearGradient:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

        def setColorAt(self, *args):
            pass

    class QPen:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

        def setCapStyle(self, *args):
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

        def drawLine(self, *args):
            pass

from . import theme
from .qt_utils import qcolor as _qcolor


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


class WaveformWidget(QWidget):
    """Draws a smooth, mode-aware realtime waveform."""

    def __init__(self) -> None:
        super().__init__()
        self._bars = [0.0] * theme.WAVEFORM_BARS
        self._target_bars = [0.0] * theme.WAVEFORM_BARS
        self._mode = "idle"
        self._level = 0.0
        self._phase = 0.0
        self._rng = random.Random(42)
        self.setMinimumHeight(theme.WAVEFORM_H)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        # 20fps is smooth enough for a bar visualizer and a third the redraw cost of 30fps.
        self._timer.start(50)

    def set_mode(self, mode: str) -> None:
        """Set visual mode: idle, listening, thinking, or speaking."""
        if mode == "thinking":
            mode = "idle"
        self._mode = mode if mode in {"idle", "listening", "speaking"} else "idle"

    def set_level(self, level: float) -> None:
        """Accept an external audio amplitude in the 0.0-1.0 range."""
        self._level = _clamp(level)
        if self._mode == "listening":
            center = (theme.WAVEFORM_BARS - 1) / 2.0
            for index in range(theme.WAVEFORM_BARS):
                distance = abs(index - center) / center
                envelope = 1.0 - 0.75 * distance
                jitter = 0.75 + self._rng.random() * 0.25
                self._target_bars[index] = _clamp(self._level * envelope * jitter)

    def _tick(self) -> None:
        self._phase = (self._phase + 0.09) % math.tau

        if self._mode == "speaking":
            self._generate_speaking_targets()
        elif self._mode == "listening":
            self._generate_listening_targets()
        else:
            self._generate_idle_targets()

        changed = False
        for index, current in enumerate(self._bars):
            target = self._target_bars[index]
            next_value = current + (target - current) * 0.22
            if abs(next_value - current) > 0.001:
                changed = True
            self._bars[index] = next_value
        # Skip repaint if essentially nothing moved (idle steady-state).
        if changed or self._mode != "idle":
            self.update()

    def _generate_speaking_targets(self) -> None:
        for index in range(theme.WAVEFORM_BARS):
            x = index / max(1, theme.WAVEFORM_BARS - 1)
            wave_a = (math.sin(self._phase * 2.3 + x * math.tau * 2.0) + 1.0) / 2.0
            wave_b = (math.sin(self._phase * 1.2 - x * math.tau * 3.0) + 1.0) / 2.0
            variation = 0.85 + self._rng.random() * 0.3
            self._target_bars[index] = _clamp((0.18 + 0.62 * wave_a * wave_b) * variation)

    def _generate_listening_targets(self) -> None:
        base = max(0.04, self._level * 0.55)
        for index in range(theme.WAVEFORM_BARS):
            wobble = (math.sin(self._phase + index * 0.55) + 1.0) / 2.0
            noise = self._rng.random() * 0.08
            self._target_bars[index] = _clamp(base * (0.45 + wobble * 0.5) + noise)

    def _generate_idle_targets(self) -> None:
        breath = 0.025 + 0.025 * ((math.sin(self._phase * 0.65) + 1.0) / 2.0)
        for index in range(theme.WAVEFORM_BARS):
            ripple = (math.sin(self._phase + index * 0.25) + 1.0) / 2.0
            self._target_bars[index] = breath * (0.55 + ripple * 0.45)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API name
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        width = max(1, self.width())
        height = max(1, self.height())
        center_y = height / 2.0
        side_padding = 16
        available_width = max(1, width - side_padding * 2)
        spacing = available_width / theme.WAVEFORM_BARS
        bar_width = max(2.0, spacing * 0.42)
        max_bar_half_height = height * 0.38

        if self._mode == "speaking":
            gradient = QLinearGradient(0, 0, width, 0)
            gradient.setColorAt(0.0, _qcolor(theme.STATUS_SPEAKING))
            gradient.setColorAt(1.0, _qcolor("#6366f1"))
            pen = QPen(QBrush(gradient), bar_width)
        elif self._mode == "listening":
            pen = QPen(_qcolor(theme.STATUS_LISTENING), bar_width)
        else:
            pen = QPen(_qcolor(theme.STATUS_IDLE), bar_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)

        for index, amplitude in enumerate(self._bars):
            x = side_padding + spacing * index + spacing / 2.0
            half_height = max(1.0, amplitude * max_bar_half_height)
            painter.drawLine(int(x), int(center_y - half_height), int(x), int(center_y + half_height))
