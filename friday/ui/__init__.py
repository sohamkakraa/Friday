"""PyQt6 overlay UI components for Friday."""

__all__ = [
    "FridayOverlay",
    "TranscriptWidget",
    "StatusBarWidget",
    "WaveformWidget",
]

try:
    from .overlay import FridayOverlay
    from .status_bar import StatusBarWidget
    from .transcript import TranscriptWidget
    from .waveform import WaveformWidget
except ModuleNotFoundError as exc:
    # Keep package metadata importable in environments where PyQt6 is not
    # installed. Import concrete modules/classes directly once PyQt6 is present.
    if exc.name != "PyQt6":
        raise
