"""Runtime-mutable settings for Friday.

A single source of truth for every knob the user can tune from the in-overlay
settings dialog. Values flow:

    env vars (first load defaults)  →  ~/.friday/settings.json (persisted overrides)
                                    →  Settings instance (live, in-memory)
                                    →  consumers (realtime_client, cost_tracker)

`subscribe(callback)` lets other modules react when a value changes (e.g. the
realtime client re-sending `session.update`, the overlay refreshing the cost
pill). Mutations go through `update({...})` which validates, persists, and
fires subscribers exactly once per batch.

All values are simple JSON-serialisable scalars so they survive a round-trip
through the settings file.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

LOGGER = logging.getLogger(__name__)

SETTINGS_PATH = Path(
    os.environ.get("FRIDAY_SETTINGS_PATH")
    or os.environ.get("ARIA_SETTINGS_PATH")  # backwards-compat with the pre-rename env var
    or Path.home() / ".friday" / "settings.json"
).expanduser()


def _legacy_env_name(name: str) -> str:
    """Translate a new FRIDAY_* env var name back to its pre-rename ARIA_*
    equivalent, so users who had values exported in their shell before the
    rename don't silently lose them."""
    if name.startswith("FRIDAY_"):
        return "ARIA_" + name[len("FRIDAY_") :]
    return name


def _env_raw(name: str) -> str | None:
    """Read an env var, falling back to its pre-rename ARIA_* name."""
    raw = os.environ.get(name)
    if raw is not None:
        return raw
    legacy = _legacy_env_name(name)
    if legacy != name:
        return os.environ.get(legacy)
    return None


def _env_float(name: str, default: float) -> float:
    raw = _env_raw(name)
    if not raw:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    raw = _env_raw(name)
    if not raw:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _env_str(name: str, default: str) -> str:
    val = _env_raw(name)
    if val is None:
        return default
    return val.strip()


@dataclass
class Settings:
    """All user-tunable values for a Friday session."""

    # --- Models (changing the conversational model needs a reconnect) --------
    realtime_model: str = field(
        default_factory=lambda: _env_str("FRIDAY_REALTIME_MODEL", "gpt-realtime-2")
    )
    transcription_model: str = field(
        default_factory=lambda: _env_str(
            "FRIDAY_INPUT_TRANSCRIPTION_MODEL", "gpt-realtime-whisper"
        )
    )
    transcription_language: str = field(
        default_factory=lambda: _env_str("FRIDAY_TRANSCRIPTION_LANGUAGE", "en")
    )
    voice: str = field(default_factory=lambda: _env_str("FRIDAY_REALTIME_VOICE", "alloy"))

    # --- Voice activity detection -------------------------------------------
    vad_type: str = field(default_factory=lambda: _env_str("FRIDAY_VAD_TYPE", "server_vad"))
    vad_threshold: float = field(
        default_factory=lambda: _env_float("FRIDAY_VAD_THRESHOLD", 0.8)
    )
    vad_prefix_padding_ms: int = field(
        default_factory=lambda: _env_int("FRIDAY_VAD_PREFIX_PADDING_MS", 300)
    )
    vad_silence_duration_ms: int = field(
        default_factory=lambda: _env_int("FRIDAY_VAD_SILENCE_DURATION_MS", 800)
    )
    vad_eagerness: str = field(
        default_factory=lambda: _env_str("FRIDAY_VAD_EAGERNESS", "medium")
    )

    # --- Pricing (USD per 1M tokens for the realtime model; whisper per sec) --
    price_audio_in: float = field(
        default_factory=lambda: _env_float("FRIDAY_PRICE_AUDIO_IN", 32.00)
    )
    price_audio_out: float = field(
        default_factory=lambda: _env_float("FRIDAY_PRICE_AUDIO_OUT", 64.00)
    )
    price_audio_in_cached: float = field(
        default_factory=lambda: _env_float("FRIDAY_PRICE_AUDIO_IN_CACHED", 0.40)
    )
    price_text_in: float = field(
        default_factory=lambda: _env_float("FRIDAY_PRICE_TEXT_IN", 4.00)
    )
    price_text_out: float = field(
        default_factory=lambda: _env_float("FRIDAY_PRICE_TEXT_OUT", 24.00)
    )
    price_text_in_cached: float = field(
        default_factory=lambda: _env_float("FRIDAY_PRICE_TEXT_IN_CACHED", 0.40)
    )
    price_whisper_per_second: float = field(
        default_factory=lambda: _env_float(
            "FRIDAY_PRICE_WHISPER_PER_SECOND", 0.017 / 60.0
        )
    )
    # Computer Use pricing — Responses API for `delegate_ui_task`. Defaults
    # target the `gpt-5.5` + `computer` tool tier; override per-org if needed.
    # Units: USD per 1M tokens.
    price_computer_use_in: float = field(
        default_factory=lambda: _env_float("FRIDAY_PRICE_COMPUTER_USE_IN", 1.25)
    )
    price_computer_use_out: float = field(
        default_factory=lambda: _env_float("FRIDAY_PRICE_COMPUTER_USE_OUT", 10.00)
    )
    audio_tokens_per_second: float = field(
        default_factory=lambda: _env_float("FRIDAY_AUDIO_TOKENS_PER_SECOND", 50.0)
    )

    # --- Runtime context preferences ----------------------------------------
    # When True, Friday performs a one-shot reverse-IP geolocation at session
    # start so the model knows the user's likely city/country. Disabled by
    # default for privacy — timezone alone usually gives the right city.
    share_ip_location: bool = field(
        default_factory=lambda: (_env_raw("FRIDAY_SHARE_IP_LOCATION") or "").strip().lower()
        in {"1", "true", "yes"}
    )

    # --- Computer Use (visual UI delegation) --------------------------------
    # Generic primitive `delegate_ui_task` hands a goal to OpenAI's Computer
    # Use tool on the Responses API. The model returns clicks/keystrokes/etc.
    # that this process executes on the real Mac desktop. These knobs are
    # task-agnostic — they tune speed/cost/fidelity, not what gets driven.
    computer_use_model: str = field(
        default_factory=lambda: _env_str("FRIDAY_COMPUTER_USE_MODEL", "gpt-5.5")
    )
    computer_use_max_steps: int = field(
        default_factory=lambda: _env_int("FRIDAY_COMPUTER_USE_MAX_STEPS", 20)
    )
    computer_use_screenshot_width: int = field(
        default_factory=lambda: _env_int("FRIDAY_COMPUTER_USE_SCREENSHOT_WIDTH", 1280)
    )

    # --- Push-to-talk -------------------------------------------------------
    # Hold this key anywhere on the system to temporarily unmute Friday's
    # mic; releasing it mutes again. Empty string or "none" disables PTT and
    # falls back to click-toggle on the mic pill.
    #
    # Default is ``right_option`` (right Alt/Option) — a modifier key that
    # macOS never reserves for system shortcuts and that doesn't require the
    # Fn-key dance F-row keys do. F-row keys (f5 etc.) work too but are
    # commonly hijacked by Dictation, keyboard backlight, or media controls;
    # if you pick one, also enable "Use F1, F2… as standard function keys"
    # in System Settings → Keyboard and make sure no app has claimed it.
    push_to_talk_key: str = field(
        default_factory=lambda: _env_str("FRIDAY_PUSH_TO_TALK_KEY", "right_option")
    )

    # --- Self-echo suppression ----------------------------------------------
    # Without hardware AEC, the laptop mic captures Friday's own TTS output
    # from the speakers and sends it back to the realtime API as user speech.
    # Server VAD then fires `speech_started`, the response gets cut off after
    # ~one word, and the conversation becomes unusable.
    #
    # While Friday is playing audio AND for `echo_suppression_tail_ms` after
    # the last played sample, mic chunks are dropped before being sent to the
    # API. Default 0 so voice barge-in works (server VAD + interrupt_response).
    # Raise to ~300 if Friday keeps interrupting itself through laptop speakers.
    echo_suppression_tail_ms: int = field(
        default_factory=lambda: _env_int("FRIDAY_ECHO_SUPPRESSION_TAIL_MS", 0)
    )

    # --- Browser mirroring --------------------------------------------------
    # When True, search_web also opens the equivalent SERP in the user's
    # default browser, so the user gets a visual mirror of what Friday is
    # researching. Disabled by default — would otherwise spam tabs during
    # research bursts.
    mirror_search_to_browser: bool = field(
        default_factory=lambda: (_env_raw("FRIDAY_MIRROR_SEARCH_TO_BROWSER") or "").strip().lower()
        in {"1", "true", "yes"}
    )

    # --- Internal -----------------------------------------------------------
    # Field names that require a session.update to apply mid-session (vs. just
    # live-updating the cost meter or being read on next connect).
    _SESSION_FIELDS = frozenset(
        {
            "transcription_model",
            "transcription_language",
            "voice",
            "vad_type",
            "vad_threshold",
            "vad_prefix_padding_ms",
            "vad_silence_duration_ms",
            "vad_eagerness",
        }
    )
    # Fields that require a full reconnect (model is in the WebSocket URL).
    _RECONNECT_FIELDS = frozenset({"realtime_model"})


class SettingsStore:
    """Holds the live `Settings` plus subscribers and persistence."""

    def __init__(self, path: Path = SETTINGS_PATH) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._subscribers: list[Callable[[Settings, set[str]], None]] = []
        self._settings = Settings()
        self._load()

    @property
    def settings(self) -> Settings:
        return self._settings

    def subscribe(self, callback: Callable[[Settings, set[str]], None]) -> None:
        """Register a callback `(settings, changed_field_names) -> None`."""
        with self._lock:
            self._subscribers.append(callback)

    def update(self, changes: dict[str, Any]) -> set[str]:
        """Apply a batch of changes, persist, and notify. Returns the names that
        actually changed (skipped no-ops are excluded)."""
        with self._lock:
            valid_names = {f.name for f in fields(Settings) if not f.name.startswith("_")}
            changed: set[str] = set()
            for name, value in changes.items():
                if name not in valid_names:
                    LOGGER.warning("Ignoring unknown setting: %s", name)
                    continue
                current = getattr(self._settings, name)
                coerced = _coerce(value, current)
                if coerced == current:
                    continue
                setattr(self._settings, name, coerced)
                changed.add(name)
            if not changed:
                return changed
            self._save()
        # Notify outside the lock to avoid re-entrancy on callbacks that mutate.
        for cb in list(self._subscribers):
            try:
                cb(self._settings, changed)
            except Exception:  # noqa: BLE001 - subscribers must not crash the store
                LOGGER.exception("Settings subscriber raised")
        return changed

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning("Could not read %s: %s", self._path, exc)
            return
        if not isinstance(data, dict):
            return
        valid_names = {f.name for f in fields(Settings) if not f.name.startswith("_")}
        for name, value in data.items():
            if name in valid_names:
                try:
                    setattr(
                        self._settings,
                        name,
                        _coerce(value, getattr(self._settings, name)),
                    )
                except Exception:  # noqa: BLE001 - per-key resilience
                    LOGGER.warning("Skipping invalid stored setting %s=%r", name, value)

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                name: getattr(self._settings, name)
                for name in (f.name for f in fields(Settings) if not f.name.startswith("_"))
            }
            self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError as exc:
            LOGGER.warning("Could not persist settings to %s: %s", self._path, exc)

    def session_fields_changed(self, changed: set[str]) -> bool:
        return bool(changed & Settings._SESSION_FIELDS)

    def reconnect_fields_changed(self, changed: set[str]) -> bool:
        return bool(changed & Settings._RECONNECT_FIELDS)


def _coerce(value: Any, current: Any) -> Any:
    """Coerce JSON value into the type of `current` (float/int/str/bool)."""
    if isinstance(current, bool):
        return bool(value)
    if isinstance(current, int) and not isinstance(current, bool):
        return int(value)
    if isinstance(current, float):
        return float(value)
    if isinstance(current, str):
        return str(value).strip()
    return value


# ---------------------------------------------------------------------------
# Module-level singleton — every consumer reads through this so the dialog
# only has to mutate one place.
# ---------------------------------------------------------------------------
STORE = SettingsStore()


def get() -> Settings:
    """Shortcut for `STORE.settings`."""
    return STORE.settings


__all__ = ["Settings", "SettingsStore", "STORE", "get", "SETTINGS_PATH"]
