"""Main floating PyQt6 overlay window for Friday.

Run directly with ``python3 aria/ui/overlay.py`` from ``data/aria`` to launch a
self-contained mock demo mode.
"""

from __future__ import annotations

import itertools
import random
import sys
from pathlib import Path

if __package__ in {None, ""}:
    # Support direct execution: python3 aria/ui/overlay.py
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "aria.ui"

try:
    from PyQt6.QtCore import QPoint, QTimer, Qt, pyqtSignal
    from PyQt6.QtGui import QColor, QGuiApplication
    from PyQt6.QtWidgets import (
        QApplication,
        QGraphicsDropShadowEffect,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMainWindow,
        QPushButton,
        QSizeGrip,
        QVBoxLayout,
        QWidget,
    )
except ModuleNotFoundError as exc:  # pragma: no cover - fallback for headless CI without PyQt6
    if exc.name != "PyQt6":
        raise

    class _SignalInstance:
        def __init__(self):
            self._slots = []

        def connect(self, slot):
            self._slots.append(slot)

        def emit(self, *args):
            for slot in list(self._slots):
                slot(*args)

    class pyqtSignal:  # type: ignore[no-redef]
        def __init__(self, *args):
            self._name = ""

        def __set_name__(self, owner, name):
            self._name = f"_{name}_signal"

        def __get__(self, instance, owner):
            if instance is None:
                return self
            if not hasattr(instance, self._name):
                setattr(instance, self._name, _SignalInstance())
            return getattr(instance, self._name)

    class QWidget:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            pass

        def setObjectName(self, *args):
            pass

        def setStyleSheet(self, *args):
            pass

        def setAttribute(self, *args):
            pass

        def move(self, *args):
            pass

        def frameGeometry(self):
            return self

        def topLeft(self):
            return QPoint(0, 0)

    class QMainWindow(QWidget):  # type: ignore[no-redef]
        def setWindowFlags(self, *args):
            pass

        def setAttribute(self, *args):
            pass

        def setFixedSize(self, *args):
            pass

        def setCentralWidget(self, *args):
            pass

        def move(self, *args):
            pass

        def show(self):
            pass

    class QApplication:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

        def exec(self):
            return 0

    class QGuiApplication:  # type: ignore[no-redef]
        @staticmethod
        def primaryScreen():
            return None

    class QColor:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            pass

        def setAlphaF(self, *args):
            pass

    class QGraphicsDropShadowEffect:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            pass

        def setBlurRadius(self, *args):
            pass

        def setOffset(self, *args):
            pass

        def setColor(self, *args):
            pass

    class QSizeGrip(QWidget):  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            super().__init__()

    class QLineEdit(QWidget):  # type: ignore[no-redef]
        returnPressed = None  # patched in __init__

        def __init__(self, *args, **kwargs):
            super().__init__()
            self.returnPressed = _SignalInstance()
            self._text = ""

        def setPlaceholderText(self, *args):
            pass

        def setClearButtonEnabled(self, *args):
            pass

        def setMinimumHeight(self, *args):
            pass

        def text(self):
            return self._text

        def setText(self, value):
            self._text = value

        def clear(self):
            self._text = ""

        def setFocus(self):
            pass

    class QPushButton(QWidget):  # type: ignore[no-redef]
        clicked = None  # patched in __init__

        def __init__(self, *args, **kwargs):
            super().__init__()
            self.clicked = _SignalInstance()

        def setCursor(self, *args):
            pass

        def setFixedHeight(self, *args):
            pass

    class QLabel(QWidget):  # type: ignore[no-redef]
        def __init__(self, text=""):
            super().__init__()
            self.text = text

        def setStyleSheet(self, *args):
            pass

    class QVBoxLayout:  # type: ignore[no-redef]
        def __init__(self, *args):
            pass

        def setContentsMargins(self, *args):
            pass

        def setSpacing(self, *args):
            pass

        def addWidget(self, *args):
            pass

    class QHBoxLayout(QVBoxLayout):  # type: ignore[no-redef]
        def addStretch(self, *args):
            pass

    class QTimer:  # type: ignore[no-redef]
        def __init__(self, *args):
            self.timeout = self

        def connect(self, *args):
            pass

        def start(self, *args):
            pass

        @staticmethod
        def singleShot(*args):
            pass

    class QPoint:  # type: ignore[no-redef]
        def __init__(self, x=0, y=0):
            self.x = x
            self.y = y

    class Qt:  # type: ignore[no-redef]
        class WindowType:
            FramelessWindowHint = 1
            WindowStaysOnTopHint = 2
            Tool = 4

        class WidgetAttribute:
            WA_TranslucentBackground = 0
            WA_ShowWithoutActivating = 1

        class AlignmentFlag:
            AlignCenter = 0
            AlignVCenter = 0
            AlignLeft = 1
            AlignRight = 2
            AlignTop = 4
            AlignBottom = 8

        class MouseButton:
            LeftButton = 1

from . import theme
from .status_bar import StatusBarWidget
from .transcript import TranscriptWidget
from .waveform import WaveformWidget


def _activate_app_macos() -> None:
    """Promote the Python process to the frontmost macOS app.

    Qt's `activateWindow()` alone only marks our window as the key window inside
    Qt's bookkeeping. With `WA_ShowWithoutActivating` set on the overlay (so it
    doesn't steal focus at launch), the underlying NSApplication never becomes
    the foreground app on its own — keystrokes therefore continue to be
    delivered to whichever app *was* frontmost. We force NSApp activation here
    so the line edit can actually receive keyboard events when the user clicks
    or tabs into it.
    """
    if sys.platform != "darwin":
        return
    try:  # pyobjc is bundled with PyQt6 on most macs; degrade silently otherwise.
        from AppKit import NSApplication  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - optional, best-effort
        return
    try:
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:  # noqa: BLE001 - never crash UI for focus
        return


class _ActivatingLineEdit(QLineEdit):
    """QLineEdit that activates the app + window on focus / click.

    The overlay sets `WA_ShowWithoutActivating` so it doesn't steal focus when
    it appears at launch. The side-effect on macOS is that clicking inside the
    line edit can fail to promote our process to the frontmost app, so
    keystrokes are silently delivered to whichever app *was* focused. We call
    both `activateWindow()` (Qt) and `NSApp.activateIgnoringOtherApps_(True)`
    (Cocoa) so typing reliably reaches the field.
    """

    def __init__(self, parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)

    def _promote_to_front(self) -> None:
        _activate_app_macos()
        top = self.window() if hasattr(self, "window") else None
        if top is None:
            return
        try:
            top.activateWindow()
            if hasattr(top, "raise_"):
                top.raise_()
        except Exception:  # noqa: BLE001 - never crash on focus
            pass

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt API name
        self._promote_to_front()
        super().focusInEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API name
        # Clicking the field is the most common path: ensure the app becomes the
        # frontmost macOS app BEFORE Qt processes the click so the caret is
        # placed and subsequent keys are routed here.
        self._promote_to_front()
        super().mousePressEvent(event)


class ARIAOverlay(QMainWindow):
    """Floating always-on-top Friday status, waveform, and transcript window."""

    transcript_signal = pyqtSignal(str, str)  # streaming delta (text, speaker: "user"|"aria")
    transcript_done_signal = pyqtSignal(str)  # speaker whose utterance is finalized
    tool_signal = pyqtSignal(str)  # one-line tool-call summary (e.g. "open_app: Safari")
    status_signal = pyqtSignal(str)  # "idle"|"listening"|"thinking"|"speaking"
    audio_level_signal = pyqtSignal(float)  # 0.0-1.0 waveform amplitude
    user_text_submitted = pyqtSignal(str)  # user typed text and pressed Enter / Send
    mute_toggled = pyqtSignal(bool)  # True == muted (stop sending mic to model)
    # Cross-thread mute request — emit from any thread (e.g. the global
    # push-to-talk listener which runs on a pynput thread). Qt auto-queues
    # the connected slot onto the overlay's main thread.
    external_mute_request = pyqtSignal(bool)  # True == set muted, False == set unmuted
    cost_signal = pyqtSignal(str, float)  # ("model · $0.0042", usd_total)
    settings_requested = pyqtSignal()  # gear clicked — host opens the settings dialog
    history_requested = pyqtSignal()  # tools-history button clicked — host opens history dialog
    # Emergency stop — cancels every in-flight tool task and aborts the
    # current `delegate_ui_task` action loop. The host wires this to
    # `computer_use.cancel_all()` and `RealtimeClient.cancel_all_tool_tasks()`.
    stop_all_requested = pyqtSignal()
    # Capability prompt: emitted from the asyncio thread when the model calls
    # `request_capability`. Payload is (request_id, name, reason, suggested).
    # The overlay shows a banner; clicking Grant/Deny calls resolve_capability().
    capability_request_signal = pyqtSignal(str, str, str, str)
    # Live tool activity: emits a list of currently-running tool names so the
    # overlay can render "running 3 tools: search_web · fetch_url · …". Empty
    # list hides the indicator. Emitted from the asyncio thread.
    tools_inflight_signal = pyqtSignal(list)

    def __init__(self) -> None:
        super().__init__()
        self._drag_position: QPoint | None = None
        self._status = "idle"
        # Start MUTED by default so ambient noise at launch (TV, typing, fan hum)
        # cannot prime whisper into hallucinating a user turn before the user has
        # even said anything. The user clicks the mic pill to start listening.
        self._muted: bool = True

        # NOTE: deliberately no Qt.WindowType.Tool — on macOS that creates an NSPanel
        # utility window which hides whenever the owning app deactivates. We want this
        # overlay to stay visible across spaces and on top of other apps.
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # Resizable: minimum size keeps the layout usable; initial size matches theme.
        self.setMinimumSize(360, 280)
        self.resize(theme.WINDOW_W, theme.WINDOW_H)

        self._build_layout()
        self._position_bottom_right()
        self._apply_macos_overlay_behavior()

        self.transcript_signal.connect(self.append_transcript)
        self.transcript_done_signal.connect(self.finalize_transcript)
        self.tool_signal.connect(self.append_tool)
        self.status_signal.connect(self.set_status)
        self.audio_level_signal.connect(self.update_audio_level)
        self.cost_signal.connect(self._update_cost_pill)
        self.capability_request_signal.connect(self._show_capability_request)
        self.tools_inflight_signal.connect(self._update_tools_inflight)
        # Queued connection: emitter is the pynput thread, slot must run on Qt main.
        self.external_mute_request.connect(self._apply_mute_state)
        # In-flight capability request id → callback that fulfils the
        # blocking `request_capability` tool call. Filled when the tool's
        # prompt callback fires; popped when the user clicks Grant/Deny.
        self._pending_capability_resolvers: dict[str, Any] = {}

    def _build_layout(self) -> None:
        root = QWidget()
        root.setObjectName("ariaOverlayRoot")
        root.setStyleSheet(
            "#ariaOverlayRoot {"
            f"background: {theme.BG_COLOR};"
            f"border: 1px solid {theme.BORDER_COLOR};"
            f"border-radius: {theme.BORDER_RADIUS}px;"
            "}"
        )
        self.setCentralWidget(root)

        try:
            shadow = QGraphicsDropShadowEffect()
            shadow.setBlurRadius(48)
            shadow.setOffset(0, 12)
            shadow.setColor(QColor(0, 0, 0, 160))
            root.setGraphicsEffect(shadow)
        except Exception:  # noqa: BLE001 - cosmetic, never crash startup
            pass

        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget()
        if hasattr(header, "setFixedHeight"):
            header.setFixedHeight(theme.HEADER_H)
        header.setStyleSheet("background: transparent;")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 8, 12, 4)
        header_layout.setSpacing(10)

        brand = QLabel("FRIDAY")
        brand.setStyleSheet(
            "color: rgba(255,255,255,0.62);"
            f"font-family: {theme.FONT_MONO};"
            f"font-size: {theme.FONT_SIZE_SM}px;"
            "letter-spacing: 3px;"
            "font-weight: 600;"
        )
        self.status_bar = StatusBarWidget()
        self.mute_button = self._build_mute_button()
        self.stop_button = self._build_stop_button()
        self.history_button = self._build_history_button()
        self.settings_button = self._build_settings_button()
        header_layout.addWidget(brand, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addStretch(1)
        header_layout.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.mute_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.history_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.settings_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(self.status_bar, 0, Qt.AlignmentFlag.AlignVCenter)

        # Hairline divider between header and waveform.
        divider = QWidget()
        if hasattr(divider, "setFixedHeight"):
            divider.setFixedHeight(1)
        divider.setStyleSheet(f"background: {theme.BORDER_COLOR};")

        self.waveform = WaveformWidget()
        if hasattr(self.waveform, "setFixedHeight"):
            self.waveform.setFixedHeight(theme.WAVEFORM_H)
        self.transcript = TranscriptWidget()

        # Capability request banner — hidden until the model asks for access.
        self.capability_banner = self._build_capability_banner()

        # In-flight tool activity strip — shows live parallel tool calls.
        self.tools_inflight_strip = self._build_tools_inflight_strip()

        composer = self._build_composer()

        # Footer with a cost/model pill (left) and size grip (right).
        footer = QWidget()
        if hasattr(footer, "setFixedHeight"):
            footer.setFixedHeight(20)
        footer.setStyleSheet("background: transparent;")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(12, 0, 6, 4)
        footer_layout.setSpacing(8)
        self.cost_label = QLabel("")
        self.cost_label.setStyleSheet(
            "color: rgba(255,255,255,0.45);"
            f"font-family: {theme.FONT_MONO};"
            f"font-size: {theme.FONT_SIZE_SM}px;"
            "letter-spacing: 0.5px;"
        )
        # Initial text is filled by main.py via cost_signal once the realtime
        # client is constructed, but we set a sensible placeholder so the
        # footer never collapses to zero-height.
        self.cost_label.setText("…")
        footer_layout.addWidget(self.cost_label, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        footer_layout.addStretch(1)
        grip = QSizeGrip(footer)
        grip.setStyleSheet("background: transparent;")
        footer_layout.addWidget(grip, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)

        layout.addWidget(header)
        layout.addWidget(divider)
        layout.addWidget(self.waveform)
        layout.addWidget(self.tools_inflight_strip)
        layout.addWidget(self.transcript, 1)
        layout.addWidget(self.capability_banner)
        layout.addWidget(composer)
        layout.addWidget(footer)

    def _build_tools_inflight_strip(self) -> QWidget:
        """Compact strip that shows live parallel tool calls. Hidden when idle.

        Renders as a single line with a pulsing dot and a list of tool names:
        `● running 3 tools: search_web · fetch_url · search_web`.
        """
        strip = QWidget()
        strip.setObjectName("ariaToolsInflightStrip")
        strip.setStyleSheet(
            "#ariaToolsInflightStrip {"
            "  background: rgba(120,200,255,0.06);"
            "  border-top: 1px solid rgba(120,200,255,0.16);"
            "  border-bottom: 1px solid rgba(120,200,255,0.10);"
            "}"
        )
        row = QHBoxLayout(strip)
        row.setContentsMargins(14, 4, 12, 4)
        row.setSpacing(8)

        self._tools_inflight_label = QLabel("")
        self._tools_inflight_label.setStyleSheet(
            "color: rgba(180, 220, 255, 0.95);"
            f"font-family: {theme.FONT_MONO};"
            f"font-size: {theme.FONT_SIZE_SM}px;"
            "letter-spacing: 0.5px;"
        )
        if hasattr(self._tools_inflight_label, "setWordWrap"):
            self._tools_inflight_label.setWordWrap(False)
        row.addWidget(self._tools_inflight_label, 1, Qt.AlignmentFlag.AlignVCenter)

        strip.setVisible(False)
        return strip

    def _update_tools_inflight(self, names: list) -> None:
        """Slot for `tools_inflight_signal`. Show or hide the strip."""
        try:
            cleaned = [str(n) for n in (names or []) if n]
        except Exception:  # noqa: BLE001
            cleaned = []
        if not cleaned:
            self.tools_inflight_strip.setVisible(False)
            if hasattr(self._tools_inflight_label, "setText"):
                self._tools_inflight_label.setText("")
            return
        count = len(cleaned)
        # De-duplicate consecutive same names for readability but keep
        # multiplicity ("search_web ×3") so the user sees the parallelism.
        from collections import Counter

        counts = Counter(cleaned)
        parts = []
        for name in sorted(counts):
            c = counts[name]
            parts.append(f"{name}×{c}" if c > 1 else name)
        verb = "tool" if count == 1 else "tools"
        label = f"●  running {count} {verb} in parallel:  " + "   ·   ".join(parts)
        if hasattr(self._tools_inflight_label, "setText"):
            self._tools_inflight_label.setText(label)
        self.tools_inflight_strip.setVisible(True)

    def _build_capability_banner(self) -> QWidget:
        """Banner shown when the model calls `request_capability`. Hidden by default."""
        banner = QWidget()
        banner.setObjectName("ariaCapabilityBanner")
        banner.setStyleSheet(
            "#ariaCapabilityBanner {"
            "  background: rgba(248,201,123,0.10);"
            "  border-top: 1px solid rgba(248,201,123,0.40);"
            "  border-bottom: 1px solid rgba(248,201,123,0.20);"
            "}"
        )
        col = QVBoxLayout(banner)
        col.setContentsMargins(14, 8, 12, 10)
        col.setSpacing(6)

        self._capability_title_label = QLabel("")
        self._capability_title_label.setStyleSheet(
            f"color: #f8c97b; font-family: {theme.FONT_MONO};"
            f" font-size: {theme.FONT_SIZE_SM}px; letter-spacing: 1px;"
            " font-weight: 600;"
        )
        self._capability_body_label = QLabel("")
        self._capability_body_label.setWordWrap(True)
        self._capability_body_label.setStyleSheet(
            f"color: rgba(255,255,255,0.85); font-family: {theme.FONT_UI};"
            f" font-size: {theme.FONT_SIZE_SM}px;"
        )

        button_row = QHBoxLayout()
        button_row.setSpacing(6)
        button_row.addStretch(1)
        self._capability_deny_btn = QPushButton("Deny")
        self._capability_grant_btn = QPushButton("Grant access")
        for btn, accent in (
            (self._capability_deny_btn, "rgba(255,95,95,0.50)"),
            (self._capability_grant_btn, "rgba(120,200,140,0.50)"),
        ):
            btn.setStyleSheet(
                "QPushButton {"
                "  background: rgba(255,255,255,0.04);"
                "  color: rgba(255,255,255,0.92);"
                f"  border: 1px solid {accent};"
                "  border-radius: 6px;"
                "  padding: 3px 12px;"
                f"  font-family: {theme.FONT_UI};"
                f"  font-size: {theme.FONT_SIZE_SM}px;"
                "  font-weight: 600;"
                "}"
                "QPushButton:hover { background: rgba(255,255,255,0.10); }"
            )
            try:
                btn.setCursor(Qt.CursorShape.PointingHandCursor)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            button_row.addWidget(btn)
        self._capability_grant_btn.clicked.connect(lambda: self._resolve_active_capability(True))
        self._capability_deny_btn.clicked.connect(lambda: self._resolve_active_capability(False))

        col.addWidget(self._capability_title_label)
        col.addWidget(self._capability_body_label)
        col.addLayout(button_row)
        banner.setVisible(False)
        self._active_capability_id: str | None = None
        return banner

    def _show_capability_request(
        self, request_id: str, name: str, reason: str, suggested: str
    ) -> None:
        """Slot for `capability_request_signal`. Render the banner and remember
        which request the buttons should resolve."""
        self._active_capability_id = request_id
        self._capability_title_label.setText(f"ACCESS REQUEST  ·  {name}")
        body_parts: list[str] = []
        if reason:
            body_parts.append(reason)
        if suggested:
            body_parts.append(f"Suggested: {suggested}")
        if not body_parts:
            body_parts.append(f"Friday is requesting access to {name!r}.")
        self._capability_body_label.setText("  ·  ".join(body_parts))
        self.capability_banner.setVisible(True)

    def _resolve_active_capability(self, granted: bool) -> None:
        """Fire the resolver wired by `set_capability_prompt_handler` and hide the banner."""
        request_id = self._active_capability_id
        if not request_id:
            return
        resolver = self._pending_capability_resolvers.pop(request_id, None)
        self._active_capability_id = None
        self.capability_banner.setVisible(False)
        if callable(resolver):
            try:
                resolver(granted, "")
            except Exception:  # noqa: BLE001 - never crash on resolver failure
                import logging

                logging.getLogger("aria.overlay").exception(
                    "Capability resolver raised for %s", request_id
                )

    def register_capability_resolver(self, request_id: str, resolver: Any) -> None:
        """Called by the asyncio side when a tool prompt arrives, so the
        Qt-side click handler knows where to send the answer."""
        self._pending_capability_resolvers[request_id] = resolver

    def _build_history_button(self) -> QPushButton:
        """Header pill that opens the tool-history dialog.

        Uses a small "⌘" / clock-ish glyph plus the word "Tools" so it's obvious
        what the button does, even on a first look at the overlay.
        """
        button = QPushButton("⌥ Tools")
        if hasattr(button, "setFixedHeight"):
            button.setFixedHeight(22)
        try:
            button.setCursor(Qt.CursorShape.PointingHandCursor)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        try:
            button.setToolTip("Tool history — recent calls, parallel batches, status")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        button.setStyleSheet(
            "QPushButton {"
            "  background: rgba(255,255,255,0.04);"
            "  color: rgba(255,255,255,0.65);"
            "  border: 1px solid rgba(255,255,255,0.10);"
            "  border-radius: 11px;"
            "  padding: 0 10px;"
            f"  font-family: {theme.FONT_MONO};"
            f"  font-size: {theme.FONT_SIZE_SM}px;"
            "  letter-spacing: 0.5px;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(255,255,255,0.10);"
            "  color: rgba(255,255,255,0.90);"
            "}"
        )
        button.clicked.connect(self.history_requested.emit)
        return button

    def _build_stop_button(self) -> QPushButton:
        """Red STOP button — emergency cancel for all in-flight tool tasks.

        Most useful when `delegate_ui_task` (Computer Use) goes off the rails
        and starts driving mouse/keyboard in unexpected ways. The user can
        always reach for this button because the overlay stays on top of every
        other window. Clicking emits ``stop_all_requested`` which the host
        wires to ``computer_use.cancel_all()`` and tool-task cancellation.
        """
        button = QPushButton("STOP")
        if hasattr(button, "setFixedHeight"):
            button.setFixedHeight(22)
        if hasattr(button, "setFixedWidth"):
            button.setFixedWidth(54)
        try:
            button.setCursor(Qt.CursorShape.PointingHandCursor)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        try:
            button.setToolTip(  # type: ignore[attr-defined]
                "Cancel all in-flight tool tasks (Computer Use, scripted "
                "actions, web fetches). Use when Friday is doing something "
                "you didn't intend."
            )
        except Exception:  # noqa: BLE001
            pass
        button.setStyleSheet(
            "QPushButton {"
            "  background: rgba(220,38,38,0.18);"
            "  color: rgba(254,202,202,0.95);"
            "  border: 1px solid rgba(220,38,38,0.55);"
            "  border-radius: 11px;"
            "  padding: 0 8px;"
            f"  font-family: {theme.FONT_UI};"
            "  font-size: 11px;"
            "  font-weight: 700;"
            "  letter-spacing: 1px;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(220,38,38,0.32);"
            "  color: white;"
            "  border-color: rgba(252,165,165,0.85);"
            "}"
            "QPushButton:pressed {"
            "  background: rgba(185,28,28,0.55);"
            "}"
        )
        button.clicked.connect(self.stop_all_requested.emit)
        return button

    def _build_settings_button(self) -> QPushButton:
        """Gear-icon button. Click emits `settings_requested` for the host to handle."""
        button = QPushButton("⚙")
        if hasattr(button, "setFixedHeight"):
            button.setFixedHeight(22)
        if hasattr(button, "setFixedWidth"):
            button.setFixedWidth(28)
        try:
            button.setCursor(Qt.CursorShape.PointingHandCursor)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        try:
            button.setToolTip("Settings — voice activity, model, pricing")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        button.setStyleSheet(
            "QPushButton {"
            "  background: rgba(255,255,255,0.04);"
            "  color: rgba(255,255,255,0.65);"
            "  border: 1px solid rgba(255,255,255,0.10);"
            "  border-radius: 11px;"
            "  padding: 0;"
            f"  font-family: {theme.FONT_UI};"
            "  font-size: 14px;"
            "}"
            "QPushButton:hover {"
            "  background: rgba(255,255,255,0.10);"
            "  color: rgba(255,255,255,0.90);"
            "}"
        )
        button.clicked.connect(self.settings_requested.emit)
        return button

    def _build_mute_button(self) -> QPushButton:
        """Small toggle button in the header. Click to mute/unmute the mic stream."""
        button = QPushButton("● Mic")
        if hasattr(button, "setFixedHeight"):
            button.setFixedHeight(22)
        try:
            button.setCursor(Qt.CursorShape.PointingHandCursor)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - cursor enum varies in headless stubs
            pass
        try:
            button.setCheckable(True)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - stub fallback
            pass
        button.clicked.connect(self._on_mute_clicked)
        # Reflect the initial muted state so the visual pill matches reality.
        self._apply_mute_button_style(button, muted=self._muted)
        return button

    def _apply_mute_button_style(self, button: QPushButton, muted: bool) -> None:
        """Restyle the mute button so visual state reflects mic on/off."""
        if muted:
            label = "✕ Muted"
            bg = "rgba(255, 95, 95, 0.20)"
            border = "rgba(255, 95, 95, 0.55)"
            color = "#ff9a9a"
        else:
            label = "● Mic"
            bg = "rgba(120, 200, 140, 0.16)"
            border = "rgba(120, 200, 140, 0.45)"
            color = "#9fd8a9"
        if hasattr(button, "setText"):
            button.setText(label)
        button.setStyleSheet(
            "QPushButton {"
            f"  background: {bg};"
            f"  color: {color};"
            f"  border: 1px solid {border};"
            "  border-radius: 11px;"
            "  padding: 0 10px;"
            f"  font-family: {theme.FONT_MONO};"
            f"  font-size: {theme.FONT_SIZE_SM}px;"
            "  font-weight: 600;"
            "  letter-spacing: 1px;"
            "}"
            "QPushButton:hover { opacity: 0.85; }"
        )

    def _on_mute_clicked(self) -> None:
        """Toggle the mute state, update visuals, and notify listeners."""
        self._apply_mute_state(not self._muted)

    def _apply_mute_state(self, muted: bool) -> None:
        """Set the mute state to ``muted`` exactly; idempotent.

        Shared core for the click handler and the cross-thread PTT bridge so
        both paths end up with consistent visuals + signal emission.
        """
        if self._muted == muted:
            return
        self._muted = muted
        self._apply_mute_button_style(self.mute_button, muted=self._muted)
        if self._muted:
            self.status_bar.set_status("muted")
        else:
            self.status_bar.set_status(self._status)
        self.mute_toggled.emit(self._muted)

    def is_muted(self) -> bool:
        return self._muted

    def _build_composer(self) -> QWidget:
        """Bottom-aligned text composer so the user can chat by keyboard too.

        Pressing Enter (or clicking Send) emits `user_text_submitted` with the
        trimmed text and clears the field. The launcher wires this up to the
        realtime client so typed messages are sent over the same session as voice.
        """
        composer = QWidget()
        composer.setObjectName("ariaComposer")
        composer.setStyleSheet(
            "#ariaComposer { background: transparent; "
            f"border-top: 1px solid {theme.BORDER_COLOR}; }}"
        )
        row = QHBoxLayout(composer)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(8)

        self.text_input = _ActivatingLineEdit()
        self.text_input.setPlaceholderText("Type to chat with Friday…")
        self.text_input.setClearButtonEnabled(True)
        if hasattr(self.text_input, "setMinimumHeight"):
            self.text_input.setMinimumHeight(28)
        self.text_input.setStyleSheet(
            "QLineEdit {"
            "  background: rgba(255,255,255,0.04);"
            f"  color: {theme.ARIA_TEXT_COLOR};"
            "  border: 1px solid rgba(255,255,255,0.10);"
            "  border-radius: 8px;"
            "  padding: 4px 10px;"
            f"  font-family: {theme.FONT_UI};"
            f"  font-size: {theme.FONT_SIZE_MD}px;"
            "  selection-background-color: rgba(120, 160, 255, 0.35);"
            "}"
            "QLineEdit:focus {"
            "  border: 1px solid rgba(120, 160, 255, 0.55);"
            "  background: rgba(255,255,255,0.07);"
            "}"
            "QLineEdit::placeholder { color: rgba(255,255,255,0.32); }"
        )

        send_button = QPushButton("Send")
        if hasattr(send_button, "setFixedHeight"):
            send_button.setFixedHeight(28)
        try:
            send_button.setCursor(Qt.CursorShape.PointingHandCursor)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - cursor enum varies in headless stubs
            pass
        send_button.setStyleSheet(
            "QPushButton {"
            "  background: rgba(120, 160, 255, 0.18);"
            f"  color: {theme.ARIA_TEXT_COLOR};"
            "  border: 1px solid rgba(120, 160, 255, 0.40);"
            "  border-radius: 8px;"
            "  padding: 4px 14px;"
            f"  font-family: {theme.FONT_UI};"
            f"  font-size: {theme.FONT_SIZE_SM}px;"
            "  font-weight: 600;"
            "}"
            "QPushButton:hover { background: rgba(120, 160, 255, 0.28); }"
            "QPushButton:pressed { background: rgba(120, 160, 255, 0.40); }"
        )

        self.text_input.returnPressed.connect(self._submit_text_input)
        send_button.clicked.connect(self._submit_text_input)

        row.addWidget(self.text_input, 1)
        row.addWidget(send_button, 0)
        return composer

    def _submit_text_input(self) -> None:
        """Read the composer, emit `user_text_submitted`, and clear/refocus the field."""
        import logging
        logger = logging.getLogger("aria.overlay")
        try:
            raw = self.text_input.text()
        except Exception as exc:  # noqa: BLE001 - extremely defensive
            logger.warning("composer: text() failed: %s", exc)
            return
        text = (raw or "").strip()
        logger.info("composer.submit fired: raw=%r stripped=%r", raw, text)
        if not text:
            return
        self.text_input.clear()
        self.user_text_submitted.emit(text)
        try:
            self.text_input.setFocus()
        except Exception:  # noqa: BLE001 - non-fatal focus failure
            pass

    def _apply_macos_overlay_behavior(self) -> None:
        """Make the window sticky across Spaces and never hide on app deactivate (macOS only)."""
        if sys.platform != "darwin":
            return
        try:  # pyobjc is preinstalled with PyQt6 on most macs; degrade silently otherwise.
            import objc  # type: ignore[import-not-found]
            from AppKit import (  # type: ignore[import-not-found]
                NSFloatingWindowLevel,
                NSWindowCollectionBehaviorCanJoinAllSpaces,
                NSWindowCollectionBehaviorFullScreenAuxiliary,
                NSWindowCollectionBehaviorStationary,
                NSWindowStyleMaskFullSizeContentView,
                NSWindowStyleMaskResizable,
                NSWindowStyleMaskTitled,
                NSWindowTitleHidden,
            )
        except Exception:  # noqa: BLE001 - optional, best-effort
            return

        self.winId()  # ensure the native view exists
        handle = self.windowHandle()
        if handle is None:
            return
        try:
            view_ptr = int(self.winId())
            ns_view = objc.objc_object(c_void_p=view_ptr)  # type: ignore[attr-defined]
            ns_window = ns_view.window()
            if ns_window is None:
                return
            behavior = (
                NSWindowCollectionBehaviorCanJoinAllSpaces
                | NSWindowCollectionBehaviorStationary
                | NSWindowCollectionBehaviorFullScreenAuxiliary
            )
            ns_window.setCollectionBehavior_(behavior)
            ns_window.setLevel_(NSFloatingWindowLevel)
            if hasattr(ns_window, "setHidesOnDeactivate_"):
                ns_window.setHidesOnDeactivate_(False)

            # CRITICAL for keyboard input: a borderless NSWindow returns NO from
            # `canBecomeKeyWindow`, so QLineEdits inside it cannot receive
            # keystrokes no matter how many activateWindow() calls we make. We
            # add NSWindowStyleMaskTitled (which restores key-window eligibility)
            # and hide the title bar visually so the window still looks frameless.
            current_mask = int(ns_window.styleMask())
            new_mask = (
                current_mask
                | NSWindowStyleMaskTitled
                | NSWindowStyleMaskFullSizeContentView
                | NSWindowStyleMaskResizable
            )
            ns_window.setStyleMask_(new_mask)
            if hasattr(ns_window, "setTitlebarAppearsTransparent_"):
                ns_window.setTitlebarAppearsTransparent_(True)
            if hasattr(ns_window, "setTitleVisibility_"):
                ns_window.setTitleVisibility_(NSWindowTitleHidden)
            if hasattr(ns_window, "setMovableByWindowBackground_"):
                ns_window.setMovableByWindowBackground_(True)
            # Hide the standard window buttons (close / minimize / zoom) so the
            # window stays visually frameless.
            if hasattr(ns_window, "standardWindowButton_"):
                for button_idx in (0, 1, 2):  # NSWindowCloseButton/Min/Zoom
                    try:
                        btn = ns_window.standardWindowButton_(button_idx)
                        if btn is not None:
                            btn.setHidden_(True)
                    except Exception:  # noqa: BLE001 - best-effort cosmetic
                        pass
        except Exception:  # noqa: BLE001 - never crash UI for cosmetic persistence
            return

    def _position_bottom_right(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geometry = screen.availableGeometry()
        x = geometry.x() + geometry.width() - theme.WINDOW_W - theme.WINDOW_MARGIN
        y = geometry.y() + geometry.height() - theme.WINDOW_H - theme.WINDOW_MARGIN
        self.move(x, y)

    def append_transcript(self, text: str, speaker: str) -> None:
        """Thread-safe slot connected to transcript_signal (streaming delta)."""
        self.transcript.append_delta(text, speaker)

    def finalize_transcript(self, speaker: str) -> None:
        """Thread-safe slot connected to transcript_done_signal."""
        self.transcript.finalize_line(speaker or None)

    def append_tool(self, text: str) -> None:
        """Thread-safe slot connected to tool_signal: render an in-flight tool-call row."""
        self.transcript.append_tool_line(text)

    def set_status(self, status: str) -> None:
        """Thread-safe slot connected to status_signal."""
        normalized = status if status in {"idle", "listening", "thinking", "speaking"} else "idle"
        self._status = normalized
        # Mute always overrides the displayed state — the button is the source of truth
        # for "is the mic gated"; the underlying conversational state still updates so
        # we can restore the correct indicator the moment the user unmutes.
        display = "muted" if self._muted else normalized
        self.status_bar.set_status(display)
        if self._muted:
            waveform_mode = "idle"
        else:
            waveform_mode = (
                "speaking" if normalized == "speaking"
                else "listening" if normalized == "listening"
                else "idle"
            )
        self.waveform.set_mode(waveform_mode)

    def update_audio_level(self, level: float) -> None:
        """Thread-safe slot connected to audio_level_signal."""
        self.waveform.set_level(max(0.0, min(1.0, level)))

    def _update_cost_pill(self, label: str, _usd_total: float) -> None:
        """Thread-safe slot connected to cost_signal."""
        if hasattr(self.cost_label, "setText"):
            self.cost_label.setText(label)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API name
        """Re-apply macOS window behavior after first show.

        Qt sometimes overwrites the NSWindow style mask between construction and
        the first paint pass, dropping our key-window-eligibility tweaks. Calling
        the apply routine again here makes the change stick.
        """
        try:
            super().showEvent(event)
        except Exception:  # noqa: BLE001 - headless fallback
            pass
        self._apply_macos_overlay_behavior()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API name
        if hasattr(event, "button") and event.button() == Qt.MouseButton.LeftButton:
            global_pos = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
            self._drag_position = global_pos - self.frameGeometry().topLeft()
            if hasattr(event, "accept"):
                event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API name
        buttons = event.buttons() if hasattr(event, "buttons") else Qt.MouseButton.LeftButton
        if self._drag_position is not None and buttons & Qt.MouseButton.LeftButton:
            global_pos = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
            self.move(global_pos - self._drag_position)
            if hasattr(event, "accept"):
                event.accept()


def run_demo() -> int:
    """Launch a mock scripted overlay demo independent of the voice backend."""
    app = QApplication(sys.argv)
    overlay = ARIAOverlay()
    overlay.show()

    script = itertools.cycle(
        [
            ("listening", "user", "Hey Friday, what's on my desktop?", 1700),
            ("thinking", "", "", 1200),
            (
                "speaking",
                "aria",
                "You have 14 items on your desktop, including three screenshots and a project folder named Friday.",
                3200,
            ),
            ("listening", "", "", 1800),
        ]
    )

    rng = random.Random(7)
    audio_timer = QTimer()

    def pump_audio() -> None:
        status = overlay._status
        if status == "speaking":
            level = 0.55 + rng.random() * 0.4
        elif status == "listening":
            level = 0.12 + rng.random() * 0.3
        else:
            level = 0.02
        overlay.audio_level_signal.emit(level)

    audio_timer.timeout.connect(pump_audio)
    audio_timer.start(80)

    def advance() -> None:
        status, speaker, text, delay = next(script)
        overlay.status_signal.emit(status)
        if text:
            overlay.transcript_signal.emit(text, speaker)
        QTimer.singleShot(delay, advance)

    QTimer.singleShot(350, advance)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run_demo())
