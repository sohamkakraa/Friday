"""Floating settings dialog for Friday.

Mutates `friday.core.settings.STORE` through the public `update()` API. Anything
that requires a live `session.update` (VAD knobs, transcription model, voice)
is applied on click; the conversational model change shows a hint that a
reconnect is needed.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

try:
    from PyQt6.QtCore import Qt, pyqtSignal
    from PyQt6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QDoubleSpinBox,
        QFormLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPushButton,
        QSlider,
        QSpinBox,
        QTabWidget,
        QVBoxLayout,
        QWidget,
    )
except ModuleNotFoundError:  # pragma: no cover - headless CI fallback
    QDialog = object  # type: ignore[assignment, misc]
    pyqtSignal = None  # type: ignore[assignment]

from friday.core import settings as _settings
from friday.ui import theme

LOGGER = logging.getLogger(__name__)


_VOICES = ["alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse"]
_REALTIME_MODELS = ["gpt-realtime-2.1", "gpt-realtime-2", "gpt-realtime-mini"]
_TRANSCRIPTION_MODELS = [
    "gpt-realtime-whisper",
    "gpt-4o-mini-transcribe",
    "gpt-4o-transcribe",
    "whisper-1",
]
_VAD_TYPES = ["server_vad", "semantic_vad"]
_EAGERNESS_LEVELS = ["low", "medium", "high", "auto"]
_LANGUAGE_HINTS = ["en", "es", "fr", "de", "it", "ja", "ko", "zh", "hi", ""]


class SettingsDialog(QDialog):  # type: ignore[misc]
    """Modal-ish dialog (non-blocking) for editing every runtime knob.

    Emits `applied(changed_field_names)` after a successful apply so the host
    can decide whether to push a `session.update` to the live realtime client.
    """

    applied = pyqtSignal(set)  # type: ignore[assignment]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Friday settings")
        self.setObjectName("fridaySettingsDialog")
        self.setModal(False)
        self.setMinimumWidth(440)
        self._build()
        self._populate_from_settings()
        self._apply_styles()

    # ----- layout -----------------------------------------------------------

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        title = QLabel("Settings")
        title.setObjectName("fridaySettingsTitle")
        root.addWidget(title)

        tabs = QTabWidget()
        tabs.addTab(self._build_voice_tab(), "Voice")
        tabs.addTab(self._build_model_tab(), "Model")
        tabs.addTab(self._build_computer_tab(), "Computer")
        tabs.addTab(self._build_memory_tab(), "Memory")
        tabs.addTab(self._build_pricing_tab(), "Pricing")
        root.addWidget(tabs, 1)

        # Reconnect-needed hint (hidden by default).
        self.reconnect_hint = QLabel(
            "Changing the conversational model requires restarting Friday."
        )
        self.reconnect_hint.setObjectName("fridayReconnectHint")
        self.reconnect_hint.setWordWrap(True)
        self.reconnect_hint.setVisible(False)
        root.addWidget(self.reconnect_hint)

        # Buttons: Reset · Cancel · Apply
        button_row = QHBoxLayout()
        reset_btn = QPushButton("Reset to defaults")
        reset_btn.clicked.connect(self._on_reset)
        button_row.addWidget(reset_btn)
        button_row.addStretch(1)
        cancel_btn = QPushButton("Close")
        cancel_btn.clicked.connect(self.reject)
        button_row.addWidget(cancel_btn)
        apply_btn = QPushButton("Apply")
        apply_btn.setObjectName("fridayApplyButton")
        apply_btn.setDefault(True)
        apply_btn.clicked.connect(self._on_apply)
        button_row.addWidget(apply_btn)
        root.addLayout(button_row)

    def _build_voice_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(8)

        self.vad_type_combo = QComboBox()
        self.vad_type_combo.addItems(_VAD_TYPES)
        self.vad_type_combo.currentTextChanged.connect(self._refresh_vad_visibility)
        form.addRow("VAD type", self.vad_type_combo)

        # server_vad rows
        self.vad_threshold_spin = QDoubleSpinBox()
        self.vad_threshold_spin.setRange(0.0, 1.0)
        self.vad_threshold_spin.setSingleStep(0.05)
        self.vad_threshold_spin.setDecimals(2)
        form.addRow("Threshold (0–1)", self.vad_threshold_spin)

        self.vad_silence_spin = QSpinBox()
        self.vad_silence_spin.setRange(100, 3000)
        self.vad_silence_spin.setSingleStep(50)
        self.vad_silence_spin.setSuffix(" ms")
        form.addRow("Silence duration", self.vad_silence_spin)

        self.vad_prefix_spin = QSpinBox()
        self.vad_prefix_spin.setRange(0, 2000)
        self.vad_prefix_spin.setSingleStep(50)
        self.vad_prefix_spin.setSuffix(" ms")
        form.addRow("Prefix padding", self.vad_prefix_spin)

        # semantic_vad rows
        self.vad_eagerness_combo = QComboBox()
        self.vad_eagerness_combo.addItems(_EAGERNESS_LEVELS)
        form.addRow("Eagerness", self.vad_eagerness_combo)

        # Track visibility per row so we can show/hide the right block.
        self._vad_server_rows = [
            self.vad_threshold_spin,
            self.vad_silence_spin,
            self.vad_prefix_spin,
        ]
        self._vad_semantic_rows = [self.vad_eagerness_combo]

        # Self-echo suppression — gate the mic for N ms after Friday's TTS
        # so the laptop speakers don't get re-captured and trigger barge-in.
        self.echo_suppression_spin = QSpinBox()
        self.echo_suppression_spin.setRange(0, 2000)
        self.echo_suppression_spin.setSingleStep(50)
        self.echo_suppression_spin.setSuffix(" ms")
        self.echo_suppression_spin.setToolTip(
            "Gate the mic while Friday is speaking (and briefly after) so the "
            "laptop speakers don't feed back into the mic. Set to 0 if you use "
            "headphones or a mic with hardware echo cancellation."
        )
        form.addRow("Echo suppression", self.echo_suppression_spin)
        return w

    def _build_model_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(8)

        self.realtime_model_combo = QComboBox()
        self.realtime_model_combo.setEditable(True)
        self.realtime_model_combo.addItems(_REALTIME_MODELS)
        self.realtime_model_combo.currentTextChanged.connect(
            self._maybe_show_reconnect_hint
        )
        form.addRow("Conversation model", self.realtime_model_combo)

        self.voice_combo = QComboBox()
        self.voice_combo.setEditable(True)
        self.voice_combo.addItems(_VOICES)
        form.addRow("Output voice", self.voice_combo)

        self.transcription_model_combo = QComboBox()
        self.transcription_model_combo.setEditable(True)
        self.transcription_model_combo.addItems(_TRANSCRIPTION_MODELS)
        form.addRow("Transcription model", self.transcription_model_combo)

        self.transcription_language_combo = QComboBox()
        self.transcription_language_combo.setEditable(True)
        self.transcription_language_combo.addItems(_LANGUAGE_HINTS)
        form.addRow("Transcription language", self.transcription_language_combo)

        # Runtime context preferences — sent in the prompt context block.
        self.share_ip_location_check = QCheckBox(
            "Share approximate city via IP (off = timezone only)"
        )
        form.addRow("Location source", self.share_ip_location_check)

        # Browser mirroring — when on, search_web also opens the matching SERP
        # in the user's default browser as a visual mirror of Friday's research.
        self.mirror_search_check = QCheckBox(
            "Mirror search_web to default browser"
        )
        form.addRow("Browser mirror", self.mirror_search_check)

        return w

    def _build_memory_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        self.memory_enabled_check = QCheckBox("Enable encrypted local memory")
        self.memory_summary_check = QCheckBox("Keep redacted content summaries")
        self.memory_personal_check = QCheckBox("Allow selected personal summaries in model context")
        self.memory_auto_check = QCheckBox("Retrieve relevant context before each response")
        self.allow_all_capabilities_check = QCheckBox(
            "Trusted mode: grant capability requests automatically"
        )
        self.auto_approve_actions_check = QCheckBox(
            "Trusted mode: auto-approve non-destructive actions"
        )
        self.auto_approve_actions_check.setToolTip(
            "Skips Friday approval prompts for reversible, external, visual, "
            "and sensitive actions. Destructive actions still require approval."
        )
        self.memory_retention_spin = QSpinBox()
        self.memory_retention_spin.setRange(1, 365)
        self.memory_retention_spin.setSuffix(" days")
        self.memory_budget_spin = QSpinBox()
        self.memory_budget_spin.setRange(500, 16000)
        self.memory_budget_spin.setSuffix(" chars")
        form.addRow(self.memory_enabled_check)
        form.addRow("Episode retention", self.memory_retention_spin)
        form.addRow("Per-turn memory budget", self.memory_budget_spin)
        form.addRow(self.memory_summary_check)
        form.addRow(self.memory_personal_check)
        form.addRow(self.memory_auto_check)
        form.addRow(self.allow_all_capabilities_check)
        form.addRow(self.auto_approve_actions_check)
        return w

    def _build_computer_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(8)
        warning = QLabel(
            "Background mode uses a pinned private SkyLight backend and is "
            "intended only for managed internal pilots. Unverified actions "
            "fall back to supervised foreground control."
        )
        warning.setWordWrap(True)
        form.addRow(warning)
        self.computer_model_edit = QLineEdit()
        form.addRow("Computer-use model", self.computer_model_edit)
        self.computer_mode_combo = QComboBox()
        self.computer_mode_combo.addItems(["foreground", "background"])
        form.addRow("Default mode", self.computer_mode_combo)
        self.computer_steps_spin = QSpinBox()
        self.computer_steps_spin.setRange(1, 50)
        form.addRow("Maximum steps", self.computer_steps_spin)
        self.computer_width_spin = QSpinBox()
        self.computer_width_spin.setRange(640, 2048)
        self.computer_width_spin.setSingleStep(64)
        self.computer_width_spin.setSuffix(" px")
        form.addRow("Screenshot width cap", self.computer_width_spin)
        return w

    def _build_pricing_tab(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(8)

        note = QLabel(
            "USD per 1M tokens (whisper is per-second).  Updates the in-app cost "
            "meter only — it does not change what OpenAI bills you."
        )
        note.setWordWrap(True)
        note.setObjectName("fridayPricingNote")
        form.addRow(note)

        def _make_price_spin(maximum: float, decimals: int = 2) -> QDoubleSpinBox:
            spin = QDoubleSpinBox()
            spin.setRange(0.0, maximum)
            spin.setDecimals(decimals)
            spin.setSingleStep(0.5 if maximum > 5 else 0.05)
            return spin

        self.price_audio_in_spin = _make_price_spin(500.0)
        self.price_audio_in_cached_spin = _make_price_spin(50.0)
        self.price_audio_out_spin = _make_price_spin(500.0)
        self.price_text_in_spin = _make_price_spin(100.0)
        self.price_text_in_cached_spin = _make_price_spin(50.0)
        self.price_text_out_spin = _make_price_spin(500.0)
        self.price_whisper_spin = _make_price_spin(1.0, decimals=6)
        self.audio_tokens_spin = QDoubleSpinBox()
        self.audio_tokens_spin.setRange(1.0, 1000.0)
        self.audio_tokens_spin.setDecimals(1)
        self.audio_tokens_spin.setSingleStep(5.0)

        form.addRow("Audio in", self.price_audio_in_spin)
        form.addRow("Audio in (cached)", self.price_audio_in_cached_spin)
        form.addRow("Audio out", self.price_audio_out_spin)
        form.addRow("Text in", self.price_text_in_spin)
        form.addRow("Text in (cached)", self.price_text_in_cached_spin)
        form.addRow("Text out", self.price_text_out_spin)
        form.addRow("Whisper $/sec", self.price_whisper_spin)
        form.addRow("Audio tokens/sec", self.audio_tokens_spin)
        return w

    # ----- helpers ----------------------------------------------------------

    def _populate_from_settings(self) -> None:
        s = _settings.get()
        self._initial_realtime_model = s.realtime_model

        # Voice tab
        self.vad_type_combo.setCurrentText(s.vad_type)
        self.vad_threshold_spin.setValue(float(s.vad_threshold))
        self.vad_silence_spin.setValue(int(s.vad_silence_duration_ms))
        self.vad_prefix_spin.setValue(int(s.vad_prefix_padding_ms))
        self.vad_eagerness_combo.setCurrentText(s.vad_eagerness)
        self.echo_suppression_spin.setValue(int(s.echo_suppression_tail_ms))
        self._refresh_vad_visibility(s.vad_type)

        # Model tab
        self.realtime_model_combo.setCurrentText(s.realtime_model)
        self.voice_combo.setCurrentText(s.voice)
        self.transcription_model_combo.setCurrentText(s.transcription_model)
        self.transcription_language_combo.setCurrentText(s.transcription_language)
        self.share_ip_location_check.setChecked(bool(s.share_ip_location))
        self.mirror_search_check.setChecked(bool(s.mirror_search_to_browser))
        self.computer_model_edit.setText(s.computer_use_model)
        self.computer_mode_combo.setCurrentText(s.computer_use_mode)
        self.computer_steps_spin.setValue(int(s.computer_use_max_steps))
        self.computer_width_spin.setValue(int(s.computer_use_screenshot_width))
        self.memory_enabled_check.setChecked(bool(s.memory_enabled))
        self.memory_retention_spin.setValue(int(s.memory_retention_days))
        self.memory_budget_spin.setValue(int(s.memory_prompt_budget))
        self.memory_summary_check.setChecked(bool(s.memory_capture_summaries))
        self.memory_personal_check.setChecked(bool(s.memory_inject_personal))
        self.memory_auto_check.setChecked(bool(s.memory_auto_retrieve))
        self.allow_all_capabilities_check.setChecked(
            bool(s.allow_all_capabilities)
        )
        self.auto_approve_actions_check.setChecked(
            bool(s.auto_approve_actions)
        )

        # Pricing tab
        self.price_audio_in_spin.setValue(s.price_audio_in)
        self.price_audio_in_cached_spin.setValue(s.price_audio_in_cached)
        self.price_audio_out_spin.setValue(s.price_audio_out)
        self.price_text_in_spin.setValue(s.price_text_in)
        self.price_text_in_cached_spin.setValue(s.price_text_in_cached)
        self.price_text_out_spin.setValue(s.price_text_out)
        self.price_whisper_spin.setValue(s.price_whisper_per_second)
        self.audio_tokens_spin.setValue(s.audio_tokens_per_second)

    def _refresh_vad_visibility(self, vad_type: str) -> None:
        is_server = vad_type == "server_vad"
        for row in self._vad_server_rows:
            self._set_row_visible(row, is_server)
        for row in self._vad_semantic_rows:
            self._set_row_visible(row, not is_server)

    @staticmethod
    def _set_row_visible(widget: QWidget, visible: bool) -> None:
        widget.setVisible(visible)
        # QFormLayout labels are paired with the field; toggle the buddy too.
        try:
            parent_layout = widget.parent().layout()
            if hasattr(parent_layout, "labelForField"):
                label = parent_layout.labelForField(widget)
                if label is not None:
                    label.setVisible(visible)
        except Exception:  # noqa: BLE001
            pass

    def _maybe_show_reconnect_hint(self, _value: str) -> None:
        try:
            current = self.realtime_model_combo.currentText().strip()
        except Exception:  # noqa: BLE001
            return
        self.reconnect_hint.setVisible(current != self._initial_realtime_model)

    # ----- actions ----------------------------------------------------------

    def _collect_changes(self) -> dict[str, Any]:
        return {
            "vad_type": self.vad_type_combo.currentText().strip(),
            "vad_threshold": float(self.vad_threshold_spin.value()),
            "vad_silence_duration_ms": int(self.vad_silence_spin.value()),
            "vad_prefix_padding_ms": int(self.vad_prefix_spin.value()),
            "vad_eagerness": self.vad_eagerness_combo.currentText().strip(),
            "echo_suppression_tail_ms": int(self.echo_suppression_spin.value()),
            "realtime_model": self.realtime_model_combo.currentText().strip(),
            "voice": self.voice_combo.currentText().strip(),
            "transcription_model": self.transcription_model_combo.currentText().strip(),
            "transcription_language": self.transcription_language_combo.currentText().strip(),
            "share_ip_location": bool(self.share_ip_location_check.isChecked()),
            "mirror_search_to_browser": bool(self.mirror_search_check.isChecked()),
            "computer_use_model": self.computer_model_edit.text().strip(),
            "computer_use_mode": self.computer_mode_combo.currentText().strip(),
            "computer_use_max_steps": int(self.computer_steps_spin.value()),
            "computer_use_screenshot_width": int(self.computer_width_spin.value()),
            "memory_enabled": bool(self.memory_enabled_check.isChecked()),
            "memory_retention_days": int(self.memory_retention_spin.value()),
            "memory_prompt_budget": int(self.memory_budget_spin.value()),
            "memory_capture_summaries": bool(self.memory_summary_check.isChecked()),
            "memory_inject_personal": bool(self.memory_personal_check.isChecked()),
            "memory_auto_retrieve": bool(self.memory_auto_check.isChecked()),
            "allow_all_capabilities": bool(
                self.allow_all_capabilities_check.isChecked()
            ),
            "auto_approve_actions": bool(
                self.auto_approve_actions_check.isChecked()
            ),
            "price_audio_in": float(self.price_audio_in_spin.value()),
            "price_audio_in_cached": float(self.price_audio_in_cached_spin.value()),
            "price_audio_out": float(self.price_audio_out_spin.value()),
            "price_text_in": float(self.price_text_in_spin.value()),
            "price_text_in_cached": float(self.price_text_in_cached_spin.value()),
            "price_text_out": float(self.price_text_out_spin.value()),
            "price_whisper_per_second": float(self.price_whisper_spin.value()),
            "audio_tokens_per_second": float(self.audio_tokens_spin.value()),
        }

    def _on_apply(self) -> None:
        changed = _settings.STORE.update(self._collect_changes())
        if not changed:
            LOGGER.info("settings dialog: nothing changed on apply")
            return
        LOGGER.info("settings dialog: changed = %s", sorted(changed))
        try:
            self.applied.emit(changed)
        except Exception:  # noqa: BLE001 - never crash on signal emit
            LOGGER.exception("Failed to emit applied signal")
        # Update the baseline so the reconnect hint clears unless the user
        # edits the model again.
        self._initial_realtime_model = _settings.get().realtime_model
        self._maybe_show_reconnect_hint("")

    def _on_reset(self) -> None:
        # Build a fresh Settings() (env-driven defaults) and push every value
        # back into the store so we go through normal subscriber + persistence.
        from friday.core.settings import Settings

        defaults = Settings()
        defaults_dict = {
            name: getattr(defaults, name)
            for name in (
                "vad_type",
                "vad_threshold",
                "vad_silence_duration_ms",
                "vad_prefix_padding_ms",
                "vad_eagerness",
                "echo_suppression_tail_ms",
                "realtime_model",
                "voice",
                "transcription_model",
                "transcription_language",
                "share_ip_location",
                "mirror_search_to_browser",
                "computer_use_model",
                "computer_use_mode",
                "computer_use_max_steps",
                "computer_use_screenshot_width",
                "memory_enabled",
                "memory_retention_days",
                "memory_prompt_budget",
                "memory_capture_summaries",
                "memory_inject_personal",
                "memory_auto_retrieve",
                "allow_all_capabilities",
                "auto_approve_actions",
                "price_audio_in",
                "price_audio_in_cached",
                "price_audio_out",
                "price_text_in",
                "price_text_in_cached",
                "price_text_out",
                "price_whisper_per_second",
                "audio_tokens_per_second",
            )
        }
        _settings.STORE.update(defaults_dict)
        self._populate_from_settings()

    # ----- styling ----------------------------------------------------------

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            f"""
            QDialog#fridaySettingsDialog {{
                background: {theme.BG_COLOR};
                color: {theme.FRIDAY_TEXT_COLOR};
                font-family: {theme.FONT_UI};
                font-size: {theme.FONT_SIZE_MD}px;
            }}
            QLabel#fridaySettingsTitle {{
                font-family: {theme.FONT_MONO};
                font-size: {theme.FONT_SIZE_LG}px;
                font-weight: 600;
                letter-spacing: 2px;
                color: rgba(255,255,255,0.85);
                padding-bottom: 4px;
            }}
            QLabel#fridayReconnectHint {{
                color: #f8c97b;
                background: rgba(248,201,123,0.08);
                border: 1px solid rgba(248,201,123,0.30);
                border-radius: 6px;
                padding: 6px 10px;
                font-size: {theme.FONT_SIZE_SM}px;
            }}
            QLabel#fridayPricingNote {{
                color: rgba(255,255,255,0.55);
                font-size: {theme.FONT_SIZE_SM}px;
            }}
            QTabWidget::pane {{
                border: 1px solid {theme.BORDER_COLOR};
                border-radius: 8px;
                background: rgba(255,255,255,0.02);
                padding: 8px;
                top: -1px;
            }}
            QTabBar::tab {{
                background: transparent;
                color: rgba(255,255,255,0.55);
                padding: 6px 14px;
                margin-right: 2px;
                border: 1px solid transparent;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
            }}
            QTabBar::tab:selected {{
                color: {theme.FRIDAY_TEXT_COLOR};
                background: rgba(255,255,255,0.04);
                border-color: {theme.BORDER_COLOR};
                border-bottom-color: rgba(255,255,255,0.02);
            }}
            QLabel {{ color: rgba(255,255,255,0.78); }}
            QSpinBox, QDoubleSpinBox, QComboBox, QLineEdit {{
                background: rgba(255,255,255,0.05);
                color: {theme.FRIDAY_TEXT_COLOR};
                border: 1px solid {theme.BORDER_COLOR};
                border-radius: 6px;
                padding: 3px 8px;
                min-height: 22px;
            }}
            QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QLineEdit:focus {{
                border-color: rgba(120,160,255,0.55);
                background: rgba(255,255,255,0.07);
            }}
            QComboBox QAbstractItemView {{
                background: {theme.BG_COLOR};
                color: {theme.FRIDAY_TEXT_COLOR};
                selection-background-color: rgba(120,160,255,0.30);
                border: 1px solid {theme.BORDER_COLOR};
            }}
            QPushButton {{
                background: rgba(255,255,255,0.05);
                color: {theme.FRIDAY_TEXT_COLOR};
                border: 1px solid {theme.BORDER_COLOR};
                border-radius: 6px;
                padding: 6px 14px;
                font-family: {theme.FONT_UI};
            }}
            QPushButton:hover {{ background: rgba(255,255,255,0.10); }}
            QPushButton#fridayApplyButton {{
                background: rgba(120,160,255,0.20);
                border-color: rgba(120,160,255,0.50);
                color: {theme.FRIDAY_TEXT_COLOR};
                font-weight: 600;
            }}
            QPushButton#fridayApplyButton:hover {{
                background: rgba(120,160,255,0.32);
            }}
            """
        )


__all__ = ["SettingsDialog"]
