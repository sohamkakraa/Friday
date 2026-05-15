"""Tiny Qt helpers shared by Friday's overlay widgets."""

from __future__ import annotations

try:
    from PyQt6.QtGui import QColor
except ModuleNotFoundError as exc:  # pragma: no cover - headless CI fallback
    if exc.name != "PyQt6":
        raise

    class QColor:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

        def setAlphaF(self, *args):
            pass


def qcolor(value: str) -> QColor:
    """Parse a CSS-style color (`#rrggbb`, named color, or `rgba(r,g,b,a)`) into a QColor."""
    compact = value.replace(" ", "")
    if compact.startswith("rgba(") and compact.endswith(")"):
        parts = compact[5:-1].split(",")
        if len(parts) == 4:
            try:
                red, green, blue = (int(parts[0]), int(parts[1]), int(parts[2]))
                alpha = float(parts[3])
            except ValueError:
                return QColor(value)
            color = QColor(red, green, blue)
            color.setAlphaF(alpha)
            return color
    if compact.startswith("rgb(") and compact.endswith(")"):
        parts = compact[4:-1].split(",")
        if len(parts) == 3:
            try:
                return QColor(int(parts[0]), int(parts[1]), int(parts[2]))
            except ValueError:
                return QColor(value)
    return QColor(value)
