"""Main floating PyQt6 overlay window for Friday.

Run directly with ``python3 friday/ui/overlay.py`` from the repo root to
launch a self-contained mock demo mode.
"""

from __future__ import annotations

# Production default: launch muted and require an explicit click or push-to-talk
# action before microphone capture starts.
MUTE_UI_ENABLED = True

import itertools
import logging
import random
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    # Support direct execution: python3 friday/ui/overlay.py
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "friday.ui"

try:
    from PyQt6.QtCore import (
        QEasingCurve, QPoint, QPropertyAnimation, QRect, QTimer, Qt, pyqtSignal
    )
    from PyQt6.QtGui import QColor, QCursor, QGuiApplication
    from PyQt6.QtWidgets import (
        QApplication,
        QGraphicsDropShadowEffect,
        QGraphicsOpacityEffect,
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

        @staticmethod
        def screenAt(*args):
            return None

    class QCursor:  # type: ignore[no-redef]
        @staticmethod
        def pos():
            return QPoint(0, 0)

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

    class QGraphicsOpacityEffect:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            self._opacity = 1.0

        def setOpacity(self, value):
            self._opacity = value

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
from .capsule import CapsuleWidget
from .execution_sheet import ExecutionSheetWidget
from .status_bar import StatusBarWidget
from .transcript import TranscriptWidget
from .waveform import WaveformWidget

LOGGER = logging.getLogger(__name__)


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


class FridayOverlay(QMainWindow):
    """Floating always-on-top Friday status, waveform, and transcript window."""

    transcript_signal = pyqtSignal(str, str)  # streaming delta (text, speaker: "user"|"friday")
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
    external_expand_request = pyqtSignal(bool)
    cost_signal = pyqtSignal(str, float)  # ("model · $0.0042", usd_total)
    settings_requested = pyqtSignal()  # gear clicked — host opens the settings dialog
    history_requested = pyqtSignal()  # tools-history button clicked — host opens history dialog
    memory_requested = pyqtSignal()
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
    execution_approval_request_signal = pyqtSignal(str, str, str, str, str)
    execution_refresh_signal = pyqtSignal()
    e2e_screenshot_signal = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Friday")
        self._drag_position: QPoint | None = None
        self._status = "idle"
        # When mute UI is enabled, boot muted so ambient noise cannot prime a turn.
        self._muted: bool = MUTE_UI_ENABLED

        # NOTE: deliberately no Qt.WindowType.Tool — on macOS that creates an NSPanel
        # utility window which hides whenever the owning app deactivates. We want this
        # overlay to stay visible across spaces and on top of other apps.
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMinimumSize(220, theme.CAPSULE_H)
        self.resize(theme.CAPSULE_W, theme.CAPSULE_H)
        self._expanded = False

        self._build_layout()
        self._capsule_opacity = QGraphicsOpacityEffect(self.capsule)
        self._capsule_opacity.setOpacity(1.0)
        self.capsule.setGraphicsEffect(self._capsule_opacity)
        self._sheet_opacity = QGraphicsOpacityEffect(self.execution_sheet)
        self._sheet_opacity.setOpacity(1.0)
        self.execution_sheet.setGraphicsEffect(self._sheet_opacity)
        self._position_top_center()
        self._apply_macos_overlay_behavior()

        self.transcript_signal.connect(self.append_transcript)
        self.transcript_done_signal.connect(self.finalize_transcript)
        self.tool_signal.connect(self.append_tool)
        self.status_signal.connect(self.set_status)
        self.audio_level_signal.connect(self.update_audio_level)
        self.cost_signal.connect(self._update_cost_pill)
        self.capability_request_signal.connect(self._show_capability_request)
        self.tools_inflight_signal.connect(self._update_tools_inflight)
        self.execution_approval_request_signal.connect(self._show_execution_approval)
        self.execution_refresh_signal.connect(self._refresh_capsule_from_store)
        self.e2e_screenshot_signal.connect(self._save_e2e_screenshot)
        # Queued connection: emitter is the pynput thread, slot must run on Qt main.
        self.external_mute_request.connect(self._apply_mute_state)
        self.external_expand_request.connect(self.set_expanded)
        # In-flight capability request id → callback that fulfils the
        # blocking `request_capability` tool call. Filled when the tool's
        # prompt callback fires; popped when the user clicks Grant/Deny.
        self._pending_capability_resolvers: dict[str, Any] = {}
        self._pending_execution_resolvers: dict[str, Any] = {}
        self._emergency_stop_handler: Any | None = None
        self._mute_apply_handler: Any | None = None
        self._active_capability_id: str | None = None

        from friday.core import execution

        self._execution_store_callback = self.execution_refresh_signal.emit
        execution.STORE.subscribe(self._execution_store_callback)
        self._refresh_capsule_from_store()

    def set_emergency_stop_handler(self, handler: Any | None) -> None:
        self._emergency_stop_handler = handler

    def emergency_stop_handler(self) -> Any | None:
        return self._emergency_stop_handler

    def set_mute_apply_handler(self, handler: Any | None) -> None:
        self._mute_apply_handler = handler

    def mute_apply_handler(self) -> Any | None:
        return self._mute_apply_handler

    def _build_layout(self) -> None:
        root = QWidget()
        root.setObjectName("fridayOverlayRoot")
        root.setStyleSheet("#fridayOverlayRoot { background: transparent; }")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.execution_sheet = ExecutionSheetWidget()
        self.capsule = CapsuleWidget()
        self.status_bar = self.capsule
        self.waveform = self.capsule.waveform
        self.transcript = self.execution_sheet.transcript
        self.text_input = self.execution_sheet.text_input
        self.cost_label = self.execution_sheet.cost_label
        self.stop_button = self.capsule.stop_button
        self.mute_button = self._build_mute_button() if MUTE_UI_ENABLED else None
        if self.mute_button is not None:
            self.capsule.add_trailing_control(self.mute_button)
        self.cost_label.setText("…")

        self.capsule.expand_requested.connect(lambda: self.set_expanded(True))
        self.capsule.stop_requested.connect(self.stop_all_requested.emit)
        self.execution_sheet.collapse_requested.connect(
            lambda: self.set_expanded(False)
        )
        self.execution_sheet.stop_requested.connect(self.stop_all_requested.emit)
        self.execution_sheet.pause_requested.connect(self._pause_execution)
        self.execution_sheet.resume_requested.connect(self._resume_execution)
        self.execution_sheet.takeover_requested.connect(self._take_over_execution)
        self.execution_sheet.user_text_submitted.connect(
            self.user_text_submitted.emit
        )
        self.execution_sheet.settings_requested.connect(self.settings_requested.emit)
        self.execution_sheet.history_requested.connect(self.history_requested.emit)
        self.execution_sheet.memory_requested.connect(self.memory_requested.emit)
        self.execution_sheet.approval_resolved.connect(
            self._resolve_sheet_approval
        )

        layout.addWidget(self.execution_sheet, 1)
        layout.addWidget(self.capsule, 0)
        self.execution_sheet.setVisible(False)

    def set_expanded(self, expanded: bool, *, attention: bool = False) -> None:
        """Morph the single native window between capsule and execution sheet."""
        requested = bool(expanded)
        target_height = (
            theme.SHEET_ATTENTION_H
            if requested and attention
            else theme.SHEET_H
            if requested
            else theme.CAPSULE_H
        )
        if (
            requested == self._expanded
            and self.height() == target_height
        ):
            return
        self._expanded = requested
        self.execution_sheet.setVisible(self._expanded)
        self.capsule.setVisible(not self._expanded)
        incoming_effect = (
            self._sheet_opacity if self._expanded else self._capsule_opacity
        )
        incoming_effect.setOpacity(0.0)
        width = theme.SHEET_W if self._expanded else theme.CAPSULE_W
        height = target_height
        self.setMinimumSize(220, theme.CAPSULE_H)
        target = self._anchored_geometry(width, height)
        LOGGER.info(
            "Overlay morph requested: %s (%dx%d)",
            "expanded" if self._expanded else "collapsed",
            width,
            height,
        )
        try:
            if self.isVisible() and QGuiApplication.platformName() != "offscreen":
                self._geometry_animation = QPropertyAnimation(self, b"geometry")
                self._geometry_animation.setDuration(240)
                self._geometry_animation.setStartValue(self.geometry())
                self._geometry_animation.setEndValue(target)
                self._geometry_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
                self._opacity_animation = QPropertyAnimation(
                    incoming_effect, b"opacity"
                )
                self._opacity_animation.setDuration(180)
                self._opacity_animation.setStartValue(0.0)
                self._opacity_animation.setEndValue(1.0)
                self._opacity_animation.setEasingCurve(
                    QEasingCurve.Type.OutCubic
                )
                self._geometry_animation.start()
                self._opacity_animation.start()
            else:
                self.setGeometry(target)
                incoming_effect.setOpacity(1.0)
        except Exception:
            self.setGeometry(target)
            incoming_effect.setOpacity(1.0)
        if self._expanded:
            self.execution_sheet.refresh_from_store()
            if not attention:
                _activate_app_macos()
                self.raise_()
                self.activateWindow()

    def _pause_execution(self) -> None:
        from friday.core import execution

        execution.CONTROLLER.pause()
        self.capsule.set_status("paused")

    def _resume_execution(self) -> None:
        from friday.core import execution

        execution.CONTROLLER.resume()
        self._refresh_capsule_from_store()

    def _take_over_execution(self) -> None:
        from friday.core import execution

        execution.CONTROLLER.take_over()
        self.capsule.set_status("waiting")

    def _refresh_capsule_from_store(self) -> None:
        from friday.core import execution

        run = execution.STORE.active_run()
        if run is None:
            self.capsule.set_activity()
            return
        current = next(
            (
                step
                for step in run.steps
                if step.step_id == run.current_step_id
                and step.status not in execution.TERMINAL_STEP_STATUSES
            ),
            None,
        )
        if current is None:
            current = next(
                (
                    step
                    for step in run.steps
                    if step.status not in execution.TERMINAL_STEP_STATUSES
                ),
                run.steps[-1] if run.steps else None,
            )
        self.capsule.set_activity(
            title=current.title if current else run.goal,
            target=(current.target if current else "") or run.target_context,
            completed=run.completed_steps,
            total=len(run.steps),
        )
        state = {
            execution.RunStatus.PLANNING: "planning",
            execution.RunStatus.AWAITING_APPROVAL: "waiting",
            execution.RunStatus.RUNNING: "controlling",
            execution.RunStatus.PAUSED: "paused",
            execution.RunStatus.WAITING_USER: "waiting",
            execution.RunStatus.BLOCKED: "blocked",
            execution.RunStatus.FAILED: "blocked",
        }.get(run.status)
        if state:
            self.capsule.set_status(state)

    def _show_execution_approval(
        self,
        request_id: str,
        title: str,
        reason: str,
        risk: str,
        target: str,
    ) -> None:
        self.set_expanded(True, attention=True)
        self.execution_sheet.enqueue_approval(
            request_id, title, reason, risk, target
        )

    def register_execution_approval_resolver(
        self, request_id: str, resolver: Any
    ) -> None:
        self._pending_execution_resolvers[request_id] = resolver

    def _resolve_sheet_approval(
        self, request_id: str, approved: bool, note: str
    ) -> None:
        resolver = self._pending_execution_resolvers.pop(request_id, None)
        if resolver is None:
            resolver = self._pending_capability_resolvers.pop(request_id, None)
        if callable(resolver):
            resolver(approved, note)
        QTimer.singleShot(
            0, lambda: self.set_expanded(True, attention=False)
        )

    def _build_tools_inflight_strip(self) -> QWidget:
        """Compact strip that shows live parallel tool calls. Hidden when idle.

        Renders as a single line with a pulsing dot and a list of tool names:
        `● running 3 tools: search_web · fetch_url · search_web`.
        """
        strip = QWidget()
        strip.setObjectName("fridayToolsInflightStrip")
        strip.setStyleSheet(
            "#fridayToolsInflightStrip {"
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
        """Fold raw in-flight tools into the capsule's human activity summary."""
        try:
            cleaned = [str(n) for n in (names or []) if n]
        except Exception:  # noqa: BLE001
            cleaned = []
        if not cleaned:
            self._refresh_capsule_from_store()
            return
        count = len(cleaned)
        if "delegate_ui_task" in cleaned:
            self.capsule.set_status("controlling")
            self.capsule.set_activity(title="Using the Mac", total=count)
        else:
            self.capsule.set_status("thinking")
            self.capsule.set_activity(
                title=f"Running {count} tool{'s' if count != 1 else ''}"
            )

    def _build_capability_banner(self) -> QWidget:
        """Banner shown when the model calls `request_capability`. Hidden by default."""
        banner = QWidget()
        banner.setObjectName("fridayCapabilityBanner")
        banner.setStyleSheet(
            "#fridayCapabilityBanner {"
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
        """Queue capability requests in the execution sheet approval surface."""
        body = reason or f"Friday is requesting access to {name!r}."
        if suggested:
            body = f"{body}\nSuggested: {suggested}"
        self._show_execution_approval(
            request_id,
            f"Allow {name.replace('_', ' ')}?",
            body,
            "capability",
            suggested,
        )

    def _resolve_active_capability(self, granted: bool) -> None:
        """Fire the resolver wired by `set_capability_prompt_handler` and hide the banner."""
        request_id = self._active_capability_id
        if not request_id:
            return
        resolver = self._pending_capability_resolvers.pop(request_id, None)
        self._active_capability_id = None
        if callable(resolver):
            try:
                resolver(granted, "")
            except Exception:  # noqa: BLE001 - never crash on resolver failure
                import logging

                logging.getLogger("friday.overlay").exception(
                    "Capability resolver raised for %s", request_id
                )

    def register_capability_resolver(self, request_id: str, resolver: Any) -> None:
        """Called by the asyncio side when a tool prompt arrives, so the
        Qt-side click handler knows where to send the answer."""
        self._pending_capability_resolvers[request_id] = resolver

    def cancel_pending_prompts(self, note: str = "Cancelled by STOP") -> None:
        """Deny and remove every stale capability/action prompt."""
        resolvers = [
            *self._pending_execution_resolvers.values(),
            *self._pending_capability_resolvers.values(),
        ]
        self._pending_execution_resolvers.clear()
        self._pending_capability_resolvers.clear()
        self._active_capability_id = None
        self.execution_sheet.clear_approvals()
        for resolver in resolvers:
            if callable(resolver):
                try:
                    resolver(False, note)
                except Exception:  # noqa: BLE001 - STOP remains best-effort
                    continue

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
                "Stop Friday — cancel speech, tool tasks, and Computer Use. "
                "Also use this to interrupt a long answer."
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
        button.setAccessibleName("Toggle microphone")
        if hasattr(button, "setFixedHeight"):
            button.setFixedHeight(28)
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
            label = "● Off"
            bg = "rgb(48,29,35)"
            border = "rgb(104,49,61)"
            color = "rgb(255,139,149)"
        else:
            label = "● Live"
            bg = "rgb(25,49,40)"
            border = "rgb(49,104,79)"
            color = "rgb(126,226,172)"
        if hasattr(button, "setText"):
            button.setText(label)
        button.setStyleSheet(
            "QPushButton {"
            f"  background: {bg};"
            f"  color: {color};"
            f"  border: 1px solid {border};"
            "  border-radius: 14px;"
            "  padding: 0 9px;"
            f"  font-family: {theme.FONT_UI};"
            "  font-size: 11px;"
            "  font-weight: 600;"
            "}"
            "QPushButton:hover { color: white; }"
        )

    def _on_mute_clicked(self) -> None:
        """Toggle the mute state, update visuals, and notify listeners."""
        LOGGER.info("Mic control clicked: muted=%s -> %s", self._muted, not self._muted)
        self._apply_mute_state(not self._muted)

    def _apply_mute_state(self, muted: bool) -> None:
        """Set the mute state to ``muted`` exactly; idempotent.

        Shared core for the click handler and the cross-thread PTT bridge so
        both paths end up with consistent visuals + signal emission.
        """
        if not MUTE_UI_ENABLED:
            return
        if self._muted == muted:
            return
        self._muted = muted
        self._apply_mute_button_style(self.mute_button, muted=self._muted)
        if self._muted and self._status in {"idle", "listening"}:
            self.status_bar.set_status("muted")
            self._set_idle_sheet_status("mic off")
        else:
            self.status_bar.set_status(self._status)
            self._set_idle_sheet_status("listening")
        self.mute_toggled.emit(self._muted)

    def is_muted(self) -> bool:
        if not MUTE_UI_ENABLED:
            return False
        return self._muted

    def _build_composer(self) -> QWidget:
        """Bottom-aligned text composer so the user can chat by keyboard too.

        Pressing Enter (or clicking Send) emits `user_text_submitted` with the
        trimmed text and clears the field. The launcher wires this up to the
        realtime client so typed messages are sent over the same session as voice.
        """
        composer = QWidget()
        composer.setObjectName("fridayComposer")
        composer.setStyleSheet(
            "#fridayComposer { background: transparent; "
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
            f"  color: {theme.FRIDAY_TEXT_COLOR};"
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
            f"  color: {theme.FRIDAY_TEXT_COLOR};"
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
        logger = logging.getLogger("friday.overlay")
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
        try:
            if QGuiApplication.platformName() == "offscreen":
                return
        except Exception:
            pass
        try:  # pyobjc is preinstalled with PyQt6 on most macs; degrade silently otherwise.
            import objc  # type: ignore[import-not-found]
            from AppKit import (  # type: ignore[import-not-found]
                NSFloatingWindowLevel,
                NSWindowCollectionBehaviorCanJoinAllSpaces,
                NSWindowCollectionBehaviorFullScreenAuxiliary,
                NSWindowSharingNone,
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
                | NSWindowCollectionBehaviorFullScreenAuxiliary
            )
            ns_window.setCollectionBehavior_(behavior)
            ns_window.setLevel_(NSFloatingWindowLevel)
            if hasattr(ns_window, "setSharingType_"):
                ns_window.setSharingType_(NSWindowSharingNone)
            if hasattr(ns_window, "setHidesOnDeactivate_"):
                ns_window.setHidesOnDeactivate_(False)

            if hasattr(ns_window, "setMovableByWindowBackground_"):
                ns_window.setMovableByWindowBackground_(False)
        except Exception:  # noqa: BLE001 - never crash UI for cosmetic persistence
            return

    @staticmethod
    def _active_screen():
        # Keep the island on the designated main display. Cursor-based
        # placement was unstable on multi-display desks and could launch
        # Friday over another Space/wallpaper.
        return QGuiApplication.primaryScreen()

    def _position_top_center(self) -> None:
        screen = self._active_screen()
        if screen is None:
            return
        geometry = screen.availableGeometry()
        width = self.width() if hasattr(self, "width") else theme.CAPSULE_W
        x = geometry.x() + (geometry.width() - width) // 2
        y = geometry.y() + theme.WINDOW_MARGIN
        self.move(x, y)

    def _anchored_geometry(self, width: int, height: int) -> QRect:
        screen = self._active_screen()
        if screen is None:
            return QRect(self.x(), self.y(), width, height)
        geometry = screen.availableGeometry()
        x = geometry.x() + (geometry.width() - width) // 2
        y = geometry.y() + theme.WINDOW_MARGIN
        return QRect(x, y, width, height)

    def append_transcript(self, text: str, speaker: str) -> None:
        """Thread-safe slot connected to transcript_signal (streaming delta)."""
        if self._expanded:
            self.execution_sheet.show_conversation_mode()
        self.transcript.append_delta(text, speaker)

    def finalize_transcript(self, speaker: str) -> None:
        """Thread-safe slot connected to transcript_done_signal."""
        self.transcript.finalize_line(speaker or None)

    def append_tool(self, text: str) -> None:
        """Thread-safe slot connected to tool_signal: render an in-flight tool-call row."""
        self.transcript.append_tool_line(text)

    def set_status(self, status: str) -> None:
        """Thread-safe slot connected to status_signal."""
        allowed = {
            "idle",
            "listening",
            "thinking",
            "planning",
            "speaking",
            "controlling",
            "background",
            "yielding",
            "needs_attention",
            "waiting",
            "blocked",
            "paused",
            "reconnecting",
        }
        normalized = status if status in allowed else "idle"
        self._status = normalized
        self.capsule.set_status(normalized)
        display = (
            "muted"
            if (
                MUTE_UI_ENABLED
                and self._muted
                and normalized in {"idle", "listening"}
            )
            else normalized
        )
        self.status_bar.set_status(display)
        self._set_idle_sheet_status(display.replace("_", " "))
        if MUTE_UI_ENABLED and self._muted:
            waveform_mode = "idle"
        else:
            waveform_mode = normalized
        self.waveform.set_mode(waveform_mode)

    def _set_idle_sheet_status(self, label: str) -> None:
        try:
            from friday.core import execution

            run = execution.STORE.active_run()
            if run is None or run.status in {
                execution.RunStatus.COMPLETED,
                execution.RunStatus.FAILED,
                execution.RunStatus.CANCELLED,
            }:
                self.execution_sheet.run_status.setText(label)
        except Exception:
            pass

    def update_audio_level(self, level: float) -> None:
        """Thread-safe slot connected to audio_level_signal."""
        self.waveform.set_level(max(0.0, min(1.0, level)))

    def _update_cost_pill(self, label: str, _usd_total: float) -> None:
        """Thread-safe slot connected to cost_signal."""
        if hasattr(self.cost_label, "setText"):
            compact = label.split("·")[-1].strip() if "·" in label else label
            self.cost_label.setText(compact)

    def _save_e2e_screenshot(self, path: str) -> None:
        """Opt-in synthetic-test screenshot captured on the Qt UI thread."""
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.grab().save(str(destination))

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

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            from friday.core import execution
            execution.STORE.unsubscribe(self._execution_store_callback)
        except Exception:
            pass
        try:
            self.execution_sheet.dispose()
        except Exception:
            pass
        try:
            super().closeEvent(event)
        except Exception:
            pass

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
    overlay = FridayOverlay()
    overlay.show()

    script = itertools.cycle(
        [
            ("listening", "user", "Hey Friday, what's on my desktop?", 1700),
            ("thinking", "", "", 1200),
            (
                "speaking",
                "friday",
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
