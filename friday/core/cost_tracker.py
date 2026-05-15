"""Realtime-API cost tracker.

Maintains a running tally of tokens and audio-seconds consumed during a single
Friday session, converting both into a USD estimate using OpenAI's published
prices for the GA Realtime endpoint:

    gpt-realtime-2  (audio-in / audio-out / text-in / text-out / cached audio + text)
    gpt-realtime-whisper  (priced per-second of inbound audio)

Pricing constants are baked in for accuracy and overridable through environment
variables so the user can re-tune without code changes. Source for the defaults:
OpenAI API Pricing page (verified at 2026-05).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from friday.core import settings as _settings


@dataclass
class CostSnapshot:
    """Immutable snapshot suitable for rendering in the overlay."""

    audio_in_tokens: int = 0
    audio_in_cached_tokens: int = 0
    audio_out_tokens: int = 0
    text_in_tokens: int = 0
    text_in_cached_tokens: int = 0
    text_out_tokens: int = 0
    whisper_seconds: float = 0.0
    # Side channel: tokens & USD billed against the Responses API by
    # `delegate_ui_task` (Computer Use). Tracked separately so the breakdown
    # is visible but rolled into `usd_total` for the headline cost pill.
    computer_use_input_tokens: int = 0
    computer_use_output_tokens: int = 0
    computer_use_usd: float = 0.0
    usd_total: float = 0.0


@dataclass
class CostTracker:
    """Accumulate usage across a single Realtime session, thread-safe.

    `add_response_usage` consumes the `response.usage` block emitted with every
    `response.done` event. `add_whisper_audio_bytes` is called from the mic
    pipeline as we forward PCM16 chunks so we can estimate the whisper bill
    (which is per-second, not per-token).
    """

    audio_in_tokens: int = 0
    audio_in_cached_tokens: int = 0
    audio_out_tokens: int = 0
    text_in_tokens: int = 0
    text_in_cached_tokens: int = 0
    text_out_tokens: int = 0
    whisper_seconds: float = 0.0
    computer_use_input_tokens: int = 0
    computer_use_output_tokens: int = 0
    computer_use_usd: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_computer_use_usage(
        self,
        usage: dict[str, Any] | None,
    ) -> float:
        """Accumulate one Responses-API turn's cost (Computer Use / `delegate_ui_task`).

        Returns the USD cost of this single turn so the caller (computer_use)
        can log it inline. Pricing comes from settings:
        ``price_computer_use_in`` / ``price_computer_use_out`` (USD per 1M
        tokens). Image input tokens are billed at the same rate as text input
        per current OpenAI pricing for ``gpt-5.5`` + the computer tool — if
        that ever splits out, add a separate field.
        """
        if not isinstance(usage, dict):
            return 0.0
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        s = _settings.get()
        price_in = float(getattr(s, "price_computer_use_in", 1.25))
        price_out = float(getattr(s, "price_computer_use_out", 10.0))
        turn_usd = in_tok / 1_000_000.0 * price_in + out_tok / 1_000_000.0 * price_out
        with self._lock:
            self.computer_use_input_tokens += in_tok
            self.computer_use_output_tokens += out_tok
            self.computer_use_usd += turn_usd
        return turn_usd

    def add_response_usage(self, usage: dict[str, Any] | None) -> None:
        if not isinstance(usage, dict):
            return
        input_details = usage.get("input_token_details") or {}
        output_details = usage.get("output_token_details") or {}
        # Some servers nest the cached counts; flatten both shapes.
        cached_details = input_details.get("cached_tokens_details") or {}
        audio_in = int(input_details.get("audio_tokens") or 0)
        with self._lock:
            self.audio_in_tokens += audio_in
            self.text_in_tokens += int(input_details.get("text_tokens") or 0)
            self.audio_out_tokens += int(output_details.get("audio_tokens") or 0)
            self.text_out_tokens += int(output_details.get("text_tokens") or 0)
            cached_audio = int(
                cached_details.get("audio_tokens")
                or input_details.get("cached_audio_tokens")
                or 0
            )
            cached_text = int(
                cached_details.get("text_tokens")
                or input_details.get("cached_text_tokens")
                or 0
            )
            self.audio_in_cached_tokens += cached_audio
            self.text_in_cached_tokens += cached_text
            # Bill whisper only on audio the server actually committed (i.e. the
            # un-cached portion of audio-input tokens) so we don't double-bill
            # cached audio and don't bill mic bytes that VAD silently discarded.
            new_committed_audio = max(0, audio_in - cached_audio)
            tokens_per_sec = float(_settings.get().audio_tokens_per_second)
            if tokens_per_sec > 0:
                self.whisper_seconds += new_committed_audio / tokens_per_sec

    def add_whisper_audio_bytes(self, num_bytes: int, sample_rate: int = 24000) -> None:  # noqa: ARG002
        """Deprecated. Whisper duration is now derived from server-reported
        audio-input tokens in `add_response_usage`, which only counts audio the
        server actually committed for transcription. Kept as a no-op for API
        compatibility with existing call sites."""
        return

    def snapshot(self) -> CostSnapshot:
        with self._lock:
            s = _settings.get()
            # OpenAI's response.usage reports `cached_tokens` as a SUBSET of the
            # corresponding modality bucket (text or audio), not as a separate
            # additional total. So the un-cached portion is `total - cached`, and
            # only that portion is billed at the full rate.
            audio_in_full = max(0, self.audio_in_tokens - self.audio_in_cached_tokens)
            text_in_full = max(0, self.text_in_tokens - self.text_in_cached_tokens)
            usd = (
                audio_in_full / 1_000_000.0 * s.price_audio_in
                + self.audio_in_cached_tokens / 1_000_000.0 * s.price_audio_in_cached
                + self.audio_out_tokens / 1_000_000.0 * s.price_audio_out
                + text_in_full / 1_000_000.0 * s.price_text_in
                + self.text_in_cached_tokens / 1_000_000.0 * s.price_text_in_cached
                + self.text_out_tokens / 1_000_000.0 * s.price_text_out
                + self.whisper_seconds * s.price_whisper_per_second
                + self.computer_use_usd
            )
            return CostSnapshot(
                audio_in_tokens=self.audio_in_tokens,
                audio_in_cached_tokens=self.audio_in_cached_tokens,
                audio_out_tokens=self.audio_out_tokens,
                text_in_tokens=self.text_in_tokens,
                text_in_cached_tokens=self.text_in_cached_tokens,
                text_out_tokens=self.text_out_tokens,
                whisper_seconds=self.whisper_seconds,
                computer_use_input_tokens=self.computer_use_input_tokens,
                computer_use_output_tokens=self.computer_use_output_tokens,
                computer_use_usd=self.computer_use_usd,
                usd_total=usd,
            )
