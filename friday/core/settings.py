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
import math
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable


def _load_workspace_env() -> None:
    """Load the ignored workspace .env without logging or overriding shell vars."""
    path = Path(__file__).resolve().parents[2] / ".env"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key.isidentifier() or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ[key] = value


_load_workspace_env()

LOGGER = logging.getLogger(__name__)

SETTINGS_PATH = Path(
    os.environ.get("FRIDAY_SETTINGS_PATH") or Path.home() / ".friday" / "settings.json"
).expanduser()


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _env_str(name: str, default: str) -> str:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    normalized = raw.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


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
        default_factory=lambda: (os.environ.get("FRIDAY_SHARE_IP_LOCATION") or "").strip().lower()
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
    computer_use_mode: str = field(
        default_factory=lambda: _env_str("FRIDAY_COMPUTER_USE_MODE", "foreground")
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
    # API. A short default tail prevents laptop-speaker self-interruption;
    # users with headphones can set this to 0 for full-duplex barge-in.
    echo_suppression_tail_ms: int = field(
        default_factory=lambda: _env_int("FRIDAY_ECHO_SUPPRESSION_TAIL_MS", 500)
    )

    # --- Browser mirroring --------------------------------------------------
    # When True, search_web also opens the equivalent SERP in the user's
    # default browser, so the user gets a visual mirror of what Friday is
    # researching. Disabled by default — would otherwise spam tabs during
    # research bursts.
    mirror_search_to_browser: bool = field(
        default_factory=lambda: (
            os.environ.get("FRIDAY_MIRROR_SEARCH_TO_BROWSER") or ""
        ).strip().lower()
        in {"1", "true", "yes"}
    )

    # --- Local memory -------------------------------------------------------
    memory_enabled: bool = field(
        default_factory=lambda: _env_bool("FRIDAY_MEMORY_ENABLED", False)
    )
    memory_retention_days: int = field(
        default_factory=lambda: _env_int("FRIDAY_MEMORY_RETENTION_DAYS", 30)
    )
    memory_prompt_budget: int = field(
        default_factory=lambda: _env_int("FRIDAY_MEMORY_PROMPT_BUDGET", 4000)
    )
    memory_capture_summaries: bool = False
    memory_inject_personal: bool = False
    memory_auto_retrieve: bool = field(
        default_factory=lambda: _env_bool("FRIDAY_MEMORY_AUTO_RETRIEVE", False)
    )
    allow_all_capabilities: bool = field(
        default_factory=lambda: _env_bool("FRIDAY_ALLOW_ALL_CAPABILITIES", False)
    )
    auto_approve_actions: bool = field(
        default_factory=lambda: _env_bool("FRIDAY_AUTO_APPROVE_ACTIONS", False)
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
            "memory_enabled",
            "memory_auto_retrieve",
        }
    )
    # Fields that require a full reconnect (model is in the WebSocket URL).
    _RECONNECT_FIELDS = frozenset({"realtime_model"})

    def __post_init__(self) -> None:
        """Fail closed when directly constructed with invalid or unsafe values."""
        for item in fields(self):
            name = item.name
            if name.startswith("_"):
                continue
            try:
                setattr(self, name, _validate_setting(name, getattr(self, name)))
            except (TypeError, ValueError):
                if name in _SAFE_FALLBACKS:
                    setattr(self, name, _SAFE_FALLBACKS[name])


_SAFE_FALLBACKS: dict[str, Any] = {
    "realtime_model": "gpt-realtime-2",
    "transcription_model": "gpt-realtime-whisper",
    "transcription_language": "en",
    "voice": "alloy",
    "vad_type": "server_vad",
    "vad_threshold": 0.8,
    "vad_prefix_padding_ms": 300,
    "vad_silence_duration_ms": 800,
    "vad_eagerness": "medium",
    "price_audio_in": 32.0,
    "price_audio_out": 64.0,
    "price_audio_in_cached": 0.4,
    "price_text_in": 4.0,
    "price_text_out": 24.0,
    "price_text_in_cached": 0.4,
    "price_whisper_per_second": 0.017 / 60.0,
    "price_computer_use_in": 1.25,
    "price_computer_use_out": 10.0,
    "audio_tokens_per_second": 50.0,
    "computer_use_model": "gpt-5.5",
    "computer_use_max_steps": 20,
    "computer_use_screenshot_width": 1280,
    "computer_use_mode": "foreground",
    "push_to_talk_key": "right_option",
    "echo_suppression_tail_ms": 500,
    "memory_retention_days": 30,
    "memory_prompt_budget": 4000,
    "share_ip_location": False,
    "mirror_search_to_browser": False,
    "memory_enabled": False,
    "memory_capture_summaries": False,
    "memory_inject_personal": False,
    "memory_auto_retrieve": False,
    "allow_all_capabilities": False,
    "auto_approve_actions": False,
}
_BOOL_FIELDS = {
    "share_ip_location",
    "mirror_search_to_browser",
    "memory_enabled",
    "memory_capture_summaries",
    "memory_inject_personal",
    "memory_auto_retrieve",
    "allow_all_capabilities",
    "auto_approve_actions",
}
_STRING_FIELDS = {
    "realtime_model",
    "transcription_model",
    "transcription_language",
    "voice",
    "vad_type",
    "vad_eagerness",
    "computer_use_model",
    "computer_use_mode",
    "push_to_talk_key",
}
_ALLOWED_SETTING_VALUES = {
    "vad_type": {"server_vad", "semantic_vad"},
    "vad_eagerness": {"auto", "low", "medium", "high"},
    "computer_use_mode": {"foreground", "background", "auto"},
}
_INT_RANGES = {
    "vad_prefix_padding_ms": (0, 2_000),
    "vad_silence_duration_ms": (100, 3_000),
    "computer_use_max_steps": (1, 200),
    "computer_use_screenshot_width": (320, 7_680),
    "echo_suppression_tail_ms": (0, 2_000),
    "memory_retention_days": (1, 3_650),
    "memory_prompt_budget": (500, 100_000),
}
_FLOAT_RANGES = {
    "vad_threshold": (0.0, 1.0),
    "price_audio_in": (0.0, 10_000.0),
    "price_audio_out": (0.0, 10_000.0),
    "price_audio_in_cached": (0.0, 10_000.0),
    "price_text_in": (0.0, 10_000.0),
    "price_text_out": (0.0, 10_000.0),
    "price_text_in_cached": (0.0, 10_000.0),
    "price_whisper_per_second": (0.0, 10_000.0),
    "price_computer_use_in": (0.0, 10_000.0),
    "price_computer_use_out": (0.0, 10_000.0),
    "audio_tokens_per_second": (0.1, 10_000.0),
}
_ALLOW_EMPTY_STRINGS = {"transcription_language", "push_to_talk_key"}


class SettingsStore:
    """Holds the live `Settings` plus subscribers and persistence."""

    def __init__(self, path: Path = SETTINGS_PATH) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._subscribers: list[Callable[[Settings, set[str]], None]] = []
        self._settings = Settings()
        self._validate_initial_settings()
        self._load()

    def _validate_initial_settings(self) -> None:
        """Replace invalid environment-derived values with safe defaults."""
        for item in fields(Settings):
            name = item.name
            if name.startswith("_"):
                continue
            value = getattr(self._settings, name)
            try:
                setattr(self._settings, name, _validate_setting(name, value))
            except (TypeError, ValueError):
                if name in _SAFE_FALLBACKS:
                    setattr(self._settings, name, _SAFE_FALLBACKS[name])
                LOGGER.warning(
                    "Ignoring invalid environment value for setting %s", name
                )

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
            proposed: dict[str, Any] = {}
            for name, value in changes.items():
                if name not in valid_names:
                    LOGGER.warning("Ignoring unknown setting: %s", name)
                    continue
                current = getattr(self._settings, name)
                coerced = _validate_setting(name, _coerce(value, current))
                if coerced == current:
                    continue
                proposed[name] = coerced
            changed = set(proposed)
            if not changed:
                return changed
            for name, value in proposed.items():
                setattr(self._settings, name, value)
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
                        _validate_setting(
                            name, _coerce(value, getattr(self._settings, name))
                        ),
                    )
                except Exception:  # noqa: BLE001 - per-key resilience
                    LOGGER.warning("Skipping invalid stored setting %s", name)

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(self._path.parent, 0o700)
            payload = {
                name: getattr(self._settings, name)
                for name in (f.name for f in fields(Settings) if not f.name.startswith("_"))
            }
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self._path)
            os.chmod(self._path, 0o600)
        except OSError as exc:
            LOGGER.warning("Could not persist settings to %s: %s", self._path, exc)

    def session_fields_changed(self, changed: set[str]) -> bool:
        return bool(changed & Settings._SESSION_FIELDS)

    def reconnect_fields_changed(self, changed: set[str]) -> bool:
        return bool(changed & Settings._RECONNECT_FIELDS)


def _coerce(value: Any, current: Any) -> Any:
    """Coerce JSON value into the type of `current` (float/int/str/bool)."""
    if isinstance(current, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in {0, 1}:
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().casefold()
            if normalized in {"1", "true", "yes", "on"}:
                return True
            if normalized in {"0", "false", "no", "off"}:
                return False
        raise ValueError("Boolean settings require true/false or 1/0.")
    if isinstance(current, int) and not isinstance(current, bool):
        if isinstance(value, bool):
            raise ValueError("Boolean values are not valid integers.")
        if isinstance(value, float) and not value.is_integer():
            raise ValueError("Integer settings cannot contain a fractional value.")
        return int(value)
    if isinstance(current, float):
        if isinstance(value, bool):
            raise ValueError("Boolean values are not valid numbers.")
        return float(value)
    if isinstance(current, str):
        return str(value).strip()
    return value


def _validate_setting(name: str, value: Any) -> Any:
    """Validate persisted/env settings before they can affect privileged paths."""
    if name in _BOOL_FIELDS:
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be a boolean.")
        return value
    if name in _ALLOWED_SETTING_VALUES:
        if not isinstance(value, str):
            raise ValueError(f"{name} must be text.")
        normalized = str(value).strip().casefold()
        if normalized not in _ALLOWED_SETTING_VALUES[name]:
            raise ValueError(f"Unsupported mode for {name}.")
        return normalized
    if name in _INT_RANGES:
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"{name} must be an integer.")
        minimum, maximum = _INT_RANGES[name]
        if not minimum <= value <= maximum:
            raise ValueError(f"{name} is outside its safe range.")
        return value
    if name in _FLOAT_RANGES:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"{name} must be numeric.")
        value = float(value)
        minimum, maximum = _FLOAT_RANGES[name]
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError(f"{name} is outside its safe range.")
        return value
    if name in _STRING_FIELDS:
        if not isinstance(value, str):
            raise ValueError(f"{name} must be text.")
        if len(value) > 256 or any(
            ord(character) < 32 or ord(character) == 127 for character in value
        ):
            raise ValueError(f"{name} contains unsafe text.")
        if not value and name not in _ALLOW_EMPTY_STRINGS:
            raise ValueError(f"{name} cannot be empty.")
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
