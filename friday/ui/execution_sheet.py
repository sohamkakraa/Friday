"""Inspectable execution plan and conversation sheet."""

from __future__ import annotations

import html
from collections import deque
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QMenu,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from friday.core import execution

from . import theme
from .transcript import TranscriptWidget


_STEP_GLYPHS = {
    execution.StepStatus.PENDING: "○",
    execution.StepStatus.AWAITING_APPROVAL: "◇",
    execution.StepStatus.RUNNING: "◐",
    execution.StepStatus.COMPLETED: "✓",
    execution.StepStatus.FAILED: "!",
    execution.StepStatus.SKIPPED: "–",
    execution.StepStatus.CANCELLED: "×",
}


class ExecutionSheetWidget(QWidget):
    """Expanded plan, evidence, approvals, transcript, and execution controls."""

    collapse_requested = pyqtSignal()
    pause_requested = pyqtSignal()
    resume_requested = pyqtSignal()
    takeover_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    user_text_submitted = pyqtSignal(str)
    approval_resolved = pyqtSignal(str, bool, str)
    refresh_requested = pyqtSignal()
    settings_requested = pyqtSignal()
    history_requested = pyqtSignal()
    memory_requested = pyqtSignal()

    def __init__(self, store: execution.ExecutionStore | None = None) -> None:
        super().__init__()
        self._store = store or execution.STORE
        self._approval_queue: deque[dict[str, str]] = deque()
        self._active_approval: dict[str, str] | None = None
        self.setObjectName("fridayExecutionSheet")
        self.setStyleSheet(
            "#fridayExecutionSheet {"
            f"background: {theme.BG_COLOR};"
            f"border: 1px solid {theme.BORDER_COLOR};"
            "border-radius: 18px;"
            "}"
        )
        self._build_ui()
        self.refresh_requested.connect(self.refresh_from_store)
        self._store_callback = self.refresh_requested.emit
        self._store.subscribe(self._store_callback)
        self._store_subscribed = True
        self.refresh_from_store()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(11)

        header = QHBoxLayout()
        title = QLabel("Friday")
        title.setStyleSheet(
            "color: rgb(247,249,255);"
            f"font-family: {theme.FONT_UI}; font-size: 15px; font-weight:600;"
        )
        self.run_status = QLabel("ready")
        self.run_status.setStyleSheet(
            "color: rgb(174,183,201); background: rgb(29,33,43);"
            " border: 1px solid rgb(58,64,79); border-radius: 9px;"
            " padding: 3px 8px;"
            f"font-family: {theme.FONT_UI}; font-size: 10px;"
        )
        self.cost_label = QLabel("")
        self.cost_label.setStyleSheet(
            "color: rgba(255,255,255,0.38);"
            f"font-family: {theme.FONT_MONO}; font-size: {theme.FONT_SIZE_SM}px;"
        )
        collapse = QPushButton("⌃")
        collapse.setAccessibleName("Collapse execution sheet")
        collapse.setFixedSize(28, 26)
        collapse.setStyleSheet(theme.ICON_BUTTON_QSS)
        collapse.clicked.connect(self.collapse_requested.emit)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.cost_label)
        header.addWidget(self.run_status)
        header.addWidget(collapse)
        root.addLayout(header)

        self.goal_label = QLabel("Friday is ready.")
        self.goal_label.setWordWrap(True)
        self.goal_label.setStyleSheet(
            f"color: {theme.FRIDAY_TEXT_COLOR}; font-family: {theme.FONT_UI};"
            "font-size: 18px; font-weight: 600; padding-top:3px;"
        )
        self.target_label = QLabel("")
        self.target_label.setWordWrap(True)
        self.target_label.setStyleSheet(
            "color: rgba(255,255,255,0.46);"
            f"font-family: {theme.FONT_MONO}; font-size: {theme.FONT_SIZE_SM}px;"
        )
        root.addWidget(self.goal_label)
        root.addWidget(self.target_label)

        self._steps_scroll = QScrollArea()
        self._steps_scroll.setWidgetResizable(True)
        self._steps_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._steps_scroll.setMaximumHeight(145)
        self._steps_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { background: transparent; width: 7px; }"
            "QScrollBar::handle:vertical { background: rgba(255,255,255,0.16);"
            " border-radius: 3px; }"
        )
        self._steps_scroll.viewport().setStyleSheet("background: transparent;")
        self._steps_host = QWidget()
        self._steps_host.setStyleSheet("background: transparent;")
        self._steps_layout = QVBoxLayout(self._steps_host)
        self._steps_layout.setContentsMargins(0, 0, 0, 0)
        self._steps_layout.setSpacing(5)
        self._steps_scroll.setWidget(self._steps_host)
        root.addWidget(self._steps_scroll)

        self._approval_panel = QWidget()
        self._approval_panel.setObjectName("executionApprovalPanel")
        self._approval_panel.setStyleSheet(
            "#executionApprovalPanel { background: rgb(48,38,24);"
            " border: 1px solid rgb(126,94,48); border-radius: 12px; }"
        )
        approval_layout = QVBoxLayout(self._approval_panel)
        approval_layout.setContentsMargins(10, 8, 10, 8)
        approval_layout.setSpacing(5)
        self._approval_title = QLabel("")
        self._approval_title.setWordWrap(True)
        self._approval_title.setStyleSheet(
            "color: rgb(255,213,138); font-weight: 600;"
            f"font-family: {theme.FONT_UI}; font-size: {theme.FONT_SIZE_MD}px;"
        )
        self._approval_reason = QLabel("")
        self._approval_reason.setWordWrap(True)
        self._approval_reason.setStyleSheet(
            "color: rgb(238,224,197);"
            f"font-family: {theme.FONT_UI}; font-size: {theme.FONT_SIZE_SM}px;"
        )
        approval_actions = QHBoxLayout()
        deny = QPushButton("Deny")
        approve = QPushButton("Approve once")
        self.deny_button = deny
        self.approve_button = approve
        deny.setStyleSheet(theme.ICON_BUTTON_QSS)
        approve.setStyleSheet(
            "QPushButton { background: rgb(126,85,28); color: white;"
            " border: 1px solid rgb(190,132,47); border-radius: 9px;"
            " padding: 5px 10px; font-weight: 600; }"
            "QPushButton:hover { background: rgb(156,106,34); }"
        )
        deny.clicked.connect(lambda: self._resolve_approval(False))
        approve.clicked.connect(lambda: self._resolve_approval(True))
        approval_actions.addStretch(1)
        approval_actions.addWidget(deny)
        approval_actions.addWidget(approve)
        approval_layout.addWidget(self._approval_title)
        approval_layout.addWidget(self._approval_reason)
        approval_layout.addLayout(approval_actions)
        self._approval_panel.setVisible(False)
        root.insertWidget(3, self._approval_panel)

        self.transcript = TranscriptWidget()
        self.transcript.viewport().setStyleSheet("background: transparent;")
        self.transcript.setMaximumHeight(180)
        self.transcript.setVisible(False)
        root.addWidget(self.transcript, 1)

        composer_row = QHBoxLayout()
        self.text_input = QLineEdit()
        self.text_input.setPlaceholderText("Correct the plan or ask Friday…")
        self.text_input.setClearButtonEnabled(True)
        self.text_input.setStyleSheet(
            f"QLineEdit {{ background: {theme.INPUT_BG_COLOR};"
            " color: rgb(245,247,252); border: 1px solid rgb(58,64,79);"
            " border-radius: 10px; padding: 8px 11px;"
            f" font-family: {theme.FONT_UI}; font-size: {theme.FONT_SIZE_MD}px; }}"
            "QLineEdit:focus { border-color: rgb(91,139,238); }"
        )
        send = QPushButton("Send")
        send.setStyleSheet(theme.ICON_BUTTON_QSS)
        send.setFixedHeight(36)
        self.text_input.returnPressed.connect(self._submit_text)
        send.clicked.connect(self._submit_text)
        composer_row.addWidget(self.text_input, 1)
        composer_row.addWidget(send)
        root.addLayout(composer_row)

        controls = QHBoxLayout()
        controls.setSpacing(7)
        self.pause_button = QPushButton("Pause")
        self.takeover_button = QPushButton("Take over")
        activity = QPushButton("Activity")
        settings = QPushButton("Settings")
        memory = QPushButton("Memory")
        stop = QPushButton("STOP")
        self.sheet_stop_button = stop
        for button in (
            self.pause_button,
            self.takeover_button,
            activity,
            settings,
            memory,
        ):
            button.setStyleSheet(theme.ICON_BUTTON_QSS)
        stop.setStyleSheet(theme.DANGER_BUTTON_QSS)
        self.pause_button.clicked.connect(self._toggle_pause)
        self.takeover_button.clicked.connect(self.takeover_requested.emit)
        activity.clicked.connect(self.history_requested.emit)
        settings.clicked.connect(self.settings_requested.emit)
        memory.clicked.connect(self.memory_requested.emit)
        stop.clicked.connect(self.stop_requested.emit)
        controls.addWidget(self.pause_button)
        controls.addWidget(self.takeover_button)
        controls.addWidget(activity)
        controls.addWidget(settings)
        controls.addWidget(memory)
        controls.addStretch(1)
        controls.addWidget(stop)
        root.addLayout(controls)

    def _submit_text(self) -> None:
        text = self.text_input.text().strip()
        if not text:
            return
        self.text_input.clear()
        self.user_text_submitted.emit(text)

    def _toggle_pause(self) -> None:
        active = self._store.active_run()
        if active and active.status in {
            execution.RunStatus.PAUSED,
            execution.RunStatus.WAITING_USER,
        }:
            self.resume_requested.emit()
        else:
            self.pause_requested.emit()

    def enqueue_approval(
        self,
        request_id: str,
        title: str,
        reason: str,
        risk: str,
        target: str,
    ) -> None:
        self._approval_queue.append(
            {
                "id": request_id,
                "title": title,
                "reason": reason,
                "risk": risk,
                "target": target,
            }
        )
        self.goal_label.setVisible(True)
        self.target_label.setVisible(True)
        self._steps_scroll.setVisible(False)
        self.transcript.setVisible(False)
        if self._active_approval is None:
            self._show_next_approval()

    def _show_next_approval(self) -> None:
        if not self._approval_queue:
            self._active_approval = None
            self._approval_panel.setVisible(False)
            self.refresh_from_store()
            return
        self._active_approval = self._approval_queue.popleft()
        item = self._active_approval
        self._approval_title.setText(item["title"] or "Friday needs approval")
        details = [item["reason"]]
        if item["target"]:
            details.append(f"Target: {item['target']}")
        if item["risk"]:
            details.append(f"Risk: {item['risk'].replace('_', ' ')}")
        if self._approval_queue:
            details.append(f"{len(self._approval_queue)} more request(s) queued")
        self._approval_reason.setText("\n".join(part for part in details if part))
        self._approval_panel.setVisible(True)

    def _resolve_approval(self, approved: bool) -> None:
        if self._active_approval is None:
            return
        request_id = self._active_approval["id"]
        self.approval_resolved.emit(request_id, approved, "")
        self._active_approval = None
        self._show_next_approval()

    def clear_approvals(self) -> None:
        """Remove stale approval cards after STOP or turn supersession."""
        self._approval_queue.clear()
        self._active_approval = None
        self._approval_title.clear()
        self._approval_reason.clear()
        self._approval_panel.setVisible(False)

    def show_conversation_mode(self) -> None:
        """Give transcript content the panel instead of retaining idle filler."""
        if self._store.active_run() is None:
            self.goal_label.setVisible(False)
            self.target_label.setVisible(False)
            self._steps_scroll.setVisible(False)
        self.transcript.setVisible(True)

    def refresh_from_store(self) -> None:
        run = self._store.active_run()
        while self._steps_layout.count():
            item = self._steps_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        if run is None:
            self.goal_label.setText("Friday is ready.")
            self.target_label.setText(
                "Hold Right Option to talk, or type a request below."
            )
            self.run_status.setText("ready")
            self.pause_button.setText("Pause")
            self.pause_button.setVisible(False)
            self.takeover_button.setVisible(False)
            self.sheet_stop_button.setVisible(False)
            conversation_mode = self.transcript.has_content
            self.goal_label.setVisible(not conversation_mode)
            self.target_label.setVisible(not conversation_mode)
            self._steps_scroll.setVisible(not conversation_mode)
            self.transcript.setVisible(conversation_mode)
            placeholder = QLabel("Plans and verified outcomes appear here.")
            placeholder.setStyleSheet(
                "color: rgba(255,255,255,0.34); padding: 12px 2px;"
                f"font-family: {theme.FONT_UI}; font-size: {theme.FONT_SIZE_SM}px;"
            )
            self._steps_layout.addWidget(placeholder)
            return

        self.goal_label.setVisible(True)
        self.target_label.setVisible(True)
        self._steps_scroll.setVisible(True)
        self.goal_label.setText(run.goal)
        self.target_label.setText(
            f"Target · {run.target_context}" if run.target_context else ""
        )
        self.run_status.setText(run.status.value.replace("_", " "))
        self.pause_button.setText(
            "Resume"
            if run.status
            in {execution.RunStatus.PAUSED, execution.RunStatus.WAITING_USER}
            else "Pause"
        )
        active_controls = run.status not in {
            execution.RunStatus.COMPLETED,
            execution.RunStatus.FAILED,
            execution.RunStatus.CANCELLED,
        }
        self.pause_button.setVisible(active_controls)
        self.takeover_button.setVisible(active_controls)
        self.sheet_stop_button.setVisible(active_controls)
        for step in run.steps:
            self._steps_layout.addWidget(self._build_step_row(step))
        self._steps_layout.addStretch(1)

    def _build_step_row(self, step: execution.ExecutionStep) -> QWidget:
        row = QWidget()
        row.setStyleSheet(
            f"QWidget {{ background: {theme.INPUT_BG_COLOR};"
            " border: 1px solid rgba(255,255,255,0.06); border-radius: 8px; }"
        )
        layout = QVBoxLayout(row)
        layout.setContentsMargins(9, 7, 9, 7)
        layout.setSpacing(3)
        glyph = _STEP_GLYPHS.get(step.status, "○")
        target = f" · {html.escape(step.target)}" if step.target else ""
        title = QLabel(
            f"<b>{glyph} {html.escape(step.title)}</b>"
            f"<span style='color:rgba(255,255,255,0.38)'>{target}</span>"
        )
        title.setWordWrap(True)
        title.setStyleSheet(
            "background: transparent; border: none; color: rgba(255,255,255,0.88);"
            f"font-family: {theme.FONT_UI}; font-size: {theme.FONT_SIZE_MD}px;"
        )
        layout.addWidget(title)
        meta_parts = [
            step.status.value.replace("_", " "),
            step.risk.value.replace("_", " "),
        ]
        if step.verification != execution.VerificationStatus.PENDING:
            meta_parts.append(step.verification.value.replace("_", " "))
        if step.summary:
            meta_parts.append(step.summary)
        if step.evidence:
            meta_parts.append(f"{len(step.evidence)} evidence item(s)")
        meta = QLabel(" · ".join(meta_parts))
        meta.setWordWrap(True)
        meta.setStyleSheet(
            "background: transparent; border: none; color: rgba(255,255,255,0.45);"
            f"font-family: {theme.FONT_MONO}; font-size: {theme.FONT_SIZE_SM}px;"
        )
        layout.addWidget(meta)
        return row

    def dispose(self) -> None:
        if self._store_subscribed:
            self._store.unsubscribe(self._store_callback)
            self._store_subscribed = False

    def closeEvent(self, event) -> None:  # noqa: N802
        self.dispose()
        super().closeEvent(event)


__all__ = ["ExecutionSheetWidget"]
