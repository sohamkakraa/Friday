"""Friday application launcher.

This module wires the realtime voice engine, local tool executor, audio manager,
and PyQt6 overlay into one runnable desktop application. Qt stays on the main
thread while the asyncio realtime client runs on a background thread.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import threading
from typing import Any


LOGGER = logging.getLogger(__name__)
# A dedicated logger for the back-and-forth so users can grep the transcript while Friday
# is running (`python3 main.py | tee aria.log` is the easy path). Each line is a single
# turn-fragment or event; `_TranscriptAggregator` collapses streamed deltas into one
# completed user/aria message per turn.
CONVERSATION = logging.getLogger("aria.conversation")


class _TranscriptAggregator:
    """Accumulate streamed transcript deltas per speaker and log full lines on done.

    The realtime API streams transcripts as many small deltas. Logging each delta
    floods the terminal; instead we buffer per-speaker text and emit one `[USER]` /
    `[FRIDAY]` line per turn when `finalize` fires.
    """

    def __init__(self) -> None:
        self._buffers: dict[str, list[str]] = {"user": [], "aria": []}

    def append(self, text: str, speaker: str) -> None:
        if not text:
            return
        key = "user" if speaker == "user" else "aria"
        self._buffers.setdefault(key, []).append(text)

    def finalize(self, speaker: str) -> None:
        key = "user" if speaker == "user" else "aria"
        chunks = self._buffers.get(key) or []
        merged = "".join(chunks).strip()
        self._buffers[key] = []
        if not merged:
            return
        tag = "[USER]" if key == "user" else "[FRIDAY]"
        CONVERSATION.info("%s %s", tag, merged)


def _summarize_tool_args(args: dict[str, Any], max_len: int = 60) -> str:
    """Render tool args compactly for the transcript tool-call row."""
    if not isinstance(args, dict) or not args:
        return ""
    parts: list[str] = []
    for key, value in args.items():
        if isinstance(value, str):
            shown = value if len(value) <= 32 else value[:29] + "…"
            parts.append(f"{key}={shown!r}")
        else:
            parts.append(f"{key}={value!r}")
    rendered = ", ".join(parts)
    if len(rendered) > max_len:
        rendered = rendered[: max_len - 1] + "…"
    return rendered


def compute_rms_level(pcm_bytes: bytes) -> float:
    """Return a normalized 0.0-1.0 RMS level for PCM16 little-endian audio.

    The realtime API and AudioManager use signed 16-bit mono PCM. RMS is divided
    by the maximum int16 amplitude so ordinary waveform widgets can consume a
    stable unit interval value.
    """
    if not pcm_bytes:
        return 0.0

    import numpy as np

    usable_length = len(pcm_bytes) - (len(pcm_bytes) % np.dtype(np.int16).itemsize)
    if usable_length <= 0:
        return 0.0

    samples = np.frombuffer(pcm_bytes[:usable_length], dtype=np.int16)
    if samples.size == 0:
        return 0.0

    rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
    return max(0.0, min(1.0, rms / float(np.iinfo(np.int16).max)))


async def voice_loop(
    client: Any,
    audio: Any,
    tool_executor: Any,
    overlay: Any,
    mute_flag: threading.Event,
    cost_tracker: Any,
) -> None:
    """Run Friday's realtime voice loop and bridge backend events to Qt signals."""
    from aria.core.realtime_client import (
        REALTIME_MODEL as _REALTIME_MODEL,
        INPUT_TRANSCRIPTION_MODEL as _INPUT_TRANSCRIPTION_MODEL,
    )
    from aria.core import tool_history
    running_loop = asyncio.get_running_loop()
    transcript_log = _TranscriptAggregator()
    overlay.status_signal.emit("thinking")

    def push_cost_label() -> None:
        snap = cost_tracker.snapshot()
        # When delegate_ui_task has billed anything against the Responses API,
        # break it out so the user can see "voice + computer-use" separately.
        if snap.computer_use_usd > 0:
            label = (
                f"{_REALTIME_MODEL} + {_INPUT_TRANSCRIPTION_MODEL} + computer-use"
                f"  ·  ${snap.usd_total:.4f}"
                f" (CU ${snap.computer_use_usd:.4f})"
            )
        else:
            label = (
                f"{_REALTIME_MODEL} + {_INPUT_TRANSCRIPTION_MODEL}  ·  ${snap.usd_total:.4f}"
            )
        overlay.cost_signal.emit(label, snap.usd_total)

    push_cost_label()

    # Wire Computer Use (`delegate_ui_task`) cost reporting into the shared
    # tracker so each Responses-API turn updates the overlay pill in realtime.
    # The callback runs on the worker thread that drives the action loop, so
    # we marshal the UI refresh back onto the asyncio loop via
    # call_soon_threadsafe.
    try:
        from aria.tools import computer_use as _cu

        def _on_computer_use_usage(usage: dict) -> None:
            try:
                turn_usd = cost_tracker.add_computer_use_usage(usage)
                LOGGER.info(
                    "[CU COST] +$%.4f this turn  (in=%s out=%s)",
                    turn_usd,
                    usage.get("input_tokens"),
                    usage.get("output_tokens"),
                )
                running_loop.call_soon_threadsafe(push_cost_label)
            except Exception:  # noqa: BLE001
                LOGGER.exception("Failed to record computer-use usage")

        _cu.set_cost_callback(_on_computer_use_usage)
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("Could not wire computer-use cost callback: %s", exc)

    try:
        await client.connect()
        overlay.status_signal.emit("listening")

        # Mic-chunk callback. Called from sounddevice's audio thread for every
        # captured PCM16 chunk. When muted we ALSO stop the device entirely
        # (see `apply_mute_state` below) so this callback only runs when
        # streaming is intended; the extra mute_flag check is belt-and-braces.
        def send_mic_chunk(b64: str) -> None:
            if mute_flag.is_set():
                return
            # Self-echo gate: drop mic chunks while Friday's own TTS is coming
            # out of the speakers. Without this, the laptop mic captures
            # Friday's voice, the server-side VAD fires speech_started, and
            # the response barges-in on itself after roughly one word.
            # See aria.core.settings.echo_suppression_tail_ms for the knob.
            try:
                from aria.core import settings as _aria_settings
                tail_ms = int(_aria_settings.get().echo_suppression_tail_ms)
            except Exception:  # noqa: BLE001 - never break the audio path
                tail_ms = 300
            if tail_ms > 0 and audio.is_likely_self_echo(tail_ms=tail_ms):
                return
            # Count whisper-billable audio seconds: base64 expands by 4/3, so
            # the decoded PCM byte count is len(b64) * 3 // 4. The cost tracker
            # converts those bytes into seconds @ 24 kHz mono PCM16.
            try:
                decoded_len = (len(b64) * 3) // 4
                cost_tracker.add_whisper_audio_bytes(decoded_len)
            except Exception:  # noqa: BLE001 - never break audio path
                pass
            future = asyncio.run_coroutine_threadsafe(client.send_audio(b64), running_loop)
            def log_send_failure(completed: asyncio.Future[Any]) -> None:
                if completed.cancelled():
                    return
                exc = completed.exception()
                if exc is not None:
                    LOGGER.debug("Mic audio send failed: %s", exc)

            future.add_done_callback(log_send_failure)

        # Bridge the Qt-thread mute_flag onto the audio device. When the user
        # mutes, the InputStream is stopped — no PCM is read from the
        # microphone at all, no audio leaves this process, and the whisper
        # meter cannot tick up. On unmute we re-open the stream with the same
        # callback so unmute is instant.
        capture_state = {"running": False}

        def apply_mute_state() -> None:
            should_run = not mute_flag.is_set()
            if should_run and not capture_state["running"]:
                audio.start_capture(on_chunk_callback=send_mic_chunk)
                capture_state["running"] = True
                LOGGER.info("Mic capture started (unmuted)")
            elif (not should_run) and capture_state["running"]:
                audio.stop_capture()
                capture_state["running"] = False
                LOGGER.info("Mic capture stopped (muted)")

        # Expose to the Qt-side mute handler via a thread-safe scheduling shim.
        # We schedule `apply_mute_state` onto the asyncio loop so it never runs
        # on Qt's main thread (sounddevice's start/stop can briefly block).
        def schedule_mute_apply() -> None:
            running_loop.call_soon_threadsafe(apply_mute_state)

        overlay._aria_apply_mute_callback = schedule_mute_apply  # type: ignore[attr-defined]

        apply_mute_state()  # initial: start the device unless we boot muted

        async def on_audio_delta(pcm_bytes: bytes) -> None:
            audio.play_audio(pcm_bytes)
            level = compute_rms_level(pcm_bytes)
            overlay.audio_level_signal.emit(level)
            overlay.status_signal.emit("speaking")

        async def on_transcript_delta(text: str, speaker: str) -> None:
            overlay.transcript_signal.emit(text, speaker)
            transcript_log.append(text, speaker)

        async def on_transcript_done(speaker: str) -> None:
            overlay.transcript_done_signal.emit(speaker or "")
            transcript_log.finalize(speaker or "")

        # Track in-flight tool calls (call_id → fn_name) so the overlay can
        # display live parallelism. Updates are pushed via tools_inflight_signal
        # on every change.
        inflight_tools: dict[str, str] = {}

        def _push_inflight() -> None:
            overlay.tools_inflight_signal.emit(list(inflight_tools.values()))

        async def on_tool_call(
            call_id: str,
            fn_name: str,
            args: dict[str, Any],
            response_id: str = "",
        ) -> None:
            overlay.status_signal.emit("thinking")
            try:
                summary_args = _summarize_tool_args(args)
            except Exception:  # noqa: BLE001 - cosmetic only
                summary_args = ""
            label = f"{fn_name}({summary_args})" if summary_args else fn_name
            overlay.tool_signal.emit(label)
            CONVERSATION.info("[TOOL] %s", label)
            inflight_tools[call_id] = fn_name
            _push_inflight()
            history_id = tool_history.LOG.start(
                call_id=call_id,
                response_id=response_id,
                name=fn_name,
                args_preview=summary_args,
            )
            try:
                # Execute the (sync) tool in a worker thread so the asyncio
                # event loop is free to dispatch the next parallel tool call
                # without waiting for this one. Without this, two slow HTTP
                # tools queued in the same response would still execute
                # sequentially because the synchronous body would block the
                # loop's single thread.
                result = await asyncio.to_thread(tool_executor.execute, fn_name, args)
            finally:
                inflight_tools.pop(call_id, None)
                _push_inflight()
            tool_history.LOG.finish(history_id, result=result or "")
            preview = (result or "").strip().replace("\n", " ⏎ ")
            if len(preview) > 240:
                preview = preview[:237] + "…"
            if preview:
                CONVERSATION.info("[TOOL→] %s", preview)
            await client.send_tool_result(call_id, result)

        async def on_speech_started(*_args: Any) -> None:
            audio.stop_playback()
            ms_played = audio.get_audio_duration_ms()
            LOGGER.debug("User interruption after %s ms of assistant audio", ms_played)
            # Truncation requires the last assistant item id; the realtime client
            # currently tracks response ids only, so playback is stopped locally.
            audio.reset_playback_counter()
            overlay.status_signal.emit("listening")

        async def on_speech_stopped() -> None:
            overlay.status_signal.emit("thinking")

        async def on_response_done() -> None:
            audio.reset_playback_counter()
            overlay.status_signal.emit("listening")

        async def on_status_change(status: str) -> None:
            if status == "connected":
                overlay.status_signal.emit("listening")
                CONVERSATION.info("[STATUS] connected")
            else:
                overlay.status_signal.emit(status)
                CONVERSATION.info("[STATUS] %s", status)

        async def on_usage(usage: dict[str, Any]) -> None:
            cost_tracker.add_response_usage(usage)
            snap = cost_tracker.snapshot()
            CONVERSATION.info(
                "[COST] $%.4f  (audio_in=%d cached=%d, audio_out=%d, text_in=%d cached=%d, text_out=%d, whisper_sec=%.1f)",
                snap.usd_total,
                snap.audio_in_tokens,
                snap.audio_in_cached_tokens,
                snap.audio_out_tokens,
                snap.text_in_tokens,
                snap.text_in_cached_tokens,
                snap.text_out_tokens,
                snap.whisper_seconds,
            )
            push_cost_label()

        await client.listen(
            on_audio_delta=on_audio_delta,
            on_transcript_delta=on_transcript_delta,
            on_transcript_done=on_transcript_done,
            on_tool_call=on_tool_call,
            on_speech_started=on_speech_started,
            on_speech_stopped=on_speech_stopped,
            on_response_done=on_response_done,
            on_status_change=on_status_change,
            on_usage=on_usage,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - launcher should surface backend errors to UI/logs
        LOGGER.exception("Friday voice loop stopped unexpectedly: %s", exc)
        overlay.status_signal.emit("idle")
        overlay.transcript_signal.emit(f"Voice engine error: {exc}", "aria")
    finally:
        audio.stop_capture()
        audio.stop_playback()
        await client.close()
        overlay.status_signal.emit("idle")


def start_async_loop(
    loop: asyncio.AbstractEventLoop,
    client: Any,
    audio: Any,
    tool_executor: Any,
    overlay: Any,
    mute_flag: threading.Event,
    cost_tracker: Any,
) -> None:
    """Entrypoint for the background asyncio thread."""
    asyncio.set_event_loop(loop)
    loop.run_until_complete(
        voice_loop(client, audio, tool_executor, overlay, mute_flag, cost_tracker)
    )


if __name__ == "__main__":
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication

    from aria.core.audio_manager import AudioManager
    from aria.core.cost_tracker import CostTracker
    from aria.core.realtime_client import RealtimeClient
    from aria.core.tool_executor import ToolExecutor
    from aria.ui.overlay import ARIAOverlay

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Make the conversation logger stand out by suppressing its noisier siblings to WARNING.
    logging.getLogger("aria.conversation").setLevel(logging.INFO)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # Keep running in background.

    overlay = ARIAOverlay()
    overlay.show()

    client = RealtimeClient()
    audio = AudioManager()
    executor = ToolExecutor()
    cost_tracker = CostTracker()

    loop = asyncio.new_event_loop()

    # Thread-safe mute flag, shared between the Qt main thread (button click)
    # and the asyncio thread (mic-chunk callback in `voice_loop`). Seeded from
    # the overlay's initial state — Friday boots muted so ambient noise at launch
    # cannot prime whisper into hallucinating a user turn.
    mute_flag = threading.Event()
    if overlay.is_muted():
        mute_flag.set()
        CONVERSATION.info(
            "[STATUS] mic starts MUTED — click the mic pill in the overlay to begin listening"
        )

    def on_mute_toggled(muted: bool) -> None:
        if muted:
            mute_flag.set()
            CONVERSATION.info("[STATUS] mic muted — whisper paused, capture stopping")
        else:
            mute_flag.clear()
            CONVERSATION.info("[STATUS] mic unmuted — capture starting, whisper resuming")
        # If the voice loop has wired its capture-toggle callback, fire it now
        # so we actually stop / start the mic device — not just the cost meter.
        apply_callback = getattr(overlay, "_aria_apply_mute_callback", None)
        if callable(apply_callback):
            try:
                apply_callback()
            except Exception as exc:  # noqa: BLE001 - never crash UI on audio toggle
                LOGGER.warning("Mute apply failed: %s", exc)

    overlay.mute_toggled.connect(on_mute_toggled)

    # ---- Emergency STOP — cancel every in-flight tool task --------------
    # Triggered by the red STOP button in the overlay. Does TWO things:
    #   (1) cancels `delegate_ui_task` via its threading-level kill switch
    #       (the action loop checks the event between steps and returns
    #       immediately, releasing mouse + keyboard back to the user);
    #   (2) cancels every asyncio tool task on the realtime client, which
    #       aborts in-flight HTTP fetches, web searches, etc.
    # The realtime model is told (via the function-call results that come
    # back with "CANCELLED by user") that the user pressed STOP and should
    # not retry the same tools.
    def _on_stop_all_requested() -> None:
        try:
            from aria.tools import computer_use as _cu
            _cu.cancel_all()
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("computer_use.cancel_all failed: %s", exc)
        try:
            n = client.cancel_all_tool_tasks()
            CONVERSATION.info(
                "[STATUS] STOP pressed — cancelled %d in-flight tool task(s); "
                "delegate_ui_task will abort at next step boundary",
                n,
            )
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("cancel_all_tool_tasks failed: %s", exc)

    overlay.stop_all_requested.connect(_on_stop_all_requested)

    # ---- Global push-to-talk (hold F5 anywhere on the system to speak) ----
    # The listener runs on its own thread (pynput's Quartz event tap), so we
    # must NOT touch Qt widgets directly from its callbacks. We emit the
    # overlay's `external_mute_request` signal instead — Qt auto-queues it
    # onto the overlay's main thread, which then runs the same code path as
    # a manual mic-pill click. ``_ptt_state`` remembers whether the user had
    # the mic open before they grabbed F5, so releasing the key restores
    # their prior intent (if you were already unmuted, F5-release does not
    # mute you).
    from aria.core import settings as _ptt_settings
    from aria.core.push_to_talk import PushToTalkListener

    _ptt_state: dict[str, Any] = {"prior_muted": None}

    def _on_ptt_press() -> None:
        # Snapshot intent. If the user is already unmuted, do nothing on press
        # and skip the auto-mute on release.
        _ptt_state["prior_muted"] = overlay.is_muted()
        if overlay.is_muted():
            overlay.external_mute_request.emit(False)

    def _on_ptt_release() -> None:
        prior = _ptt_state.get("prior_muted")
        _ptt_state["prior_muted"] = None
        if prior:
            overlay.external_mute_request.emit(True)

    _ptt_key = (_ptt_settings.get().push_to_talk_key or "").strip().lower()
    _ptt_listener: PushToTalkListener | None = None
    if _ptt_key and _ptt_key not in {"none", "off", "disabled"}:
        _ptt_listener = PushToTalkListener(
            on_press=_on_ptt_press,
            on_release=_on_ptt_release,
            hotkey=_ptt_key,
        )
        _ptt_listener.start()
        _friendly = {
            "right_option": "Right Option (⌥)",
            "right_cmd": "Right Cmd (⌘)",
            "caps_lock": "Caps Lock",
        }.get(_ptt_key, _ptt_key.upper())
        CONVERSATION.info(
            "[STATUS] push-to-talk armed on %s — hold to speak, release to mute",
            _friendly,
        )

    # Wire the composer's submit signal from the Qt main thread (not the asyncio
    # thread). PyQt6 cross-thread connections to a plain Python callable are
    # unreliable — the slot can silently drop. Connecting here, before the
    # background thread starts, guarantees the slot is queued on Qt's main
    # thread and actually runs on every submit.
    def submit_user_text_qt(text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        if not loop.is_running():
            LOGGER.warning(
                "Composer submit before voice loop ready; dropping: %r", cleaned
            )
            return
        overlay.transcript_signal.emit(cleaned, "user")
        overlay.transcript_done_signal.emit("user")
        overlay.status_signal.emit("thinking")
        CONVERSATION.info("[USER:typed] %s", cleaned)
        future = asyncio.run_coroutine_threadsafe(
            client.send_user_text(cleaned), loop
        )

        def _log_text_send_failure(completed: Any) -> None:
            try:
                if completed.cancelled():
                    return
                exc = completed.exception()
            except Exception:  # noqa: BLE001 - defensive
                return
            if exc is not None:
                LOGGER.warning("Failed to send typed user message: %s", exc)

        future.add_done_callback(_log_text_send_failure)

    overlay.user_text_submitted.connect(submit_user_text_qt)

    # Settings dialog — opens on gear click in the overlay header. The dialog
    # itself mutates aria.core.settings.STORE; when fields that need a live
    # session.update change, we forward that to the realtime client thread.
    settings_dialog_state: dict[str, Any] = {"dialog": None}

    def _open_settings_dialog() -> None:
        from aria.core.settings import STORE as SETTINGS_STORE
        from aria.ui.settings_dialog import SettingsDialog

        dlg = settings_dialog_state.get("dialog")
        if dlg is None:
            dlg = SettingsDialog(parent=overlay)

            def _on_applied(changed: set) -> None:
                if SETTINGS_STORE.session_fields_changed(changed):
                    if not loop.is_running():
                        LOGGER.info("Settings changed before voice loop ready; will apply at connect")
                        return
                    future = asyncio.run_coroutine_threadsafe(
                        client.update_session_audio(), loop
                    )

                    def _log(completed: Any) -> None:
                        try:
                            exc = completed.exception()
                        except Exception:  # noqa: BLE001
                            return
                        if exc is not None:
                            LOGGER.warning("update_session_audio failed: %s", exc)

                    future.add_done_callback(_log)
                    CONVERSATION.info(
                        "[STATUS] settings applied — pushed live session.update (%s)",
                        ", ".join(sorted(changed & {
                            "vad_type", "vad_threshold", "vad_silence_duration_ms",
                            "vad_prefix_padding_ms", "vad_eagerness",
                            "transcription_model", "transcription_language", "voice",
                        })),
                    )
                if SETTINGS_STORE.reconnect_fields_changed(changed):
                    CONVERSATION.info(
                        "[STATUS] conversational model changed — restart Friday to reconnect"
                    )

            dlg.applied.connect(_on_applied)
            settings_dialog_state["dialog"] = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    overlay.settings_requested.connect(_open_settings_dialog)

    # Tool history dialog — opens on the "Tools" header button. The dialog is
    # constructed lazily so the import (and Qt widget tree) cost is paid only
    # when the user actually wants to inspect history.
    history_dialog_state: dict[str, Any] = {"dialog": None}

    def _open_history_dialog() -> None:
        from aria.ui.tool_history_dialog import ToolHistoryDialog

        dlg = history_dialog_state.get("dialog")
        if dlg is None:
            dlg = ToolHistoryDialog(parent=overlay)
            history_dialog_state["dialog"] = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    overlay.history_requested.connect(_open_history_dialog)

    # Capability prompt bridge — the request_capability tool fires this from
    # the asyncio thread; we hop onto the Qt thread via the overlay's signal
    # and stash the resolver so the user's Grant/Deny click can answer the
    # tool back. Without this wiring the tool auto-denies.
    import uuid as _uuid

    from aria.tools import capabilities as _capabilities

    def _prompt_capability_from_async(
        name: str, reason: str, suggested: str, resolver: Any
    ) -> None:
        request_id = _uuid.uuid4().hex

        def _logged_resolver(granted: bool, note: str) -> None:
            CONVERSATION.info(
                "[CAPABILITY%s] %s%s",
                "✓" if granted else "✗",
                name,
                f" — {note}" if note else "",
            )
            try:
                resolver(granted, note)
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("Capability resolver raised for %s: %s", name, exc)

        overlay.register_capability_resolver(request_id, _logged_resolver)
        overlay.capability_request_signal.emit(request_id, name, reason, suggested)
        CONVERSATION.info(
            "[CAPABILITY?] %s — %s%s",
            name,
            reason or "(no reason)",
            f"  ·  suggested: {suggested}" if suggested else "",
        )

    _capabilities.set_prompt_callback(_prompt_capability_from_async)

    thread = threading.Thread(
        target=start_async_loop,
        args=(loop, client, audio, executor, overlay, mute_flag, cost_tracker),
        daemon=True,
    )
    thread.start()

    # Push the cost/model pill once a second so whisper seconds tick up live
    # even between response.done events.
    def _tick_cost_label() -> None:
        from aria.core.realtime_client import REALTIME_MODEL, INPUT_TRANSCRIPTION_MODEL
        snap = cost_tracker.snapshot()
        label = (
            f"{REALTIME_MODEL} + {INPUT_TRANSCRIPTION_MODEL}  ·  ${snap.usd_total:.4f}"
        )
        overlay.cost_signal.emit(label, snap.usd_total)

    cost_label_timer = QTimer()
    cost_label_timer.timeout.connect(_tick_cost_label)
    cost_label_timer.start(1000)

    shutdown_state = {"started": False}

    def shutdown() -> None:
        """Stop audio, close the realtime socket, and quit Qt."""
        if shutdown_state["started"]:
            return
        shutdown_state["started"] = True

        overlay.status_signal.emit("idle")
        audio.stop_capture()
        audio.stop_playback()
        if _ptt_listener is not None:
            try:
                _ptt_listener.stop()
            except Exception:  # noqa: BLE001 - shutdown is best-effort
                pass
        if loop.is_running():
            close_future = asyncio.run_coroutine_threadsafe(client.close(), loop)
            try:
                close_future.result(timeout=1.0)
            except Exception as exc:  # noqa: BLE001 - shutdown should continue best-effort
                LOGGER.debug("Realtime client close during shutdown did not complete cleanly: %s", exc)
        app.quit()

    def handle_sigint(_signum: int, _frame: Any) -> None:
        shutdown()

    original_close_event = getattr(overlay, "closeEvent", None)

    def close_event(event: Any) -> None:
        if original_close_event is not None:
            original_close_event(event)
        shutdown()

    overlay.closeEvent = close_event  # type: ignore[method-assign]

    signal.signal(signal.SIGINT, handle_sigint)
    app.aboutToQuit.connect(shutdown)

    # Let Python process Ctrl+C while the Qt event loop is active.
    signal_timer = QTimer()
    signal_timer.timeout.connect(lambda: None)
    signal_timer.start(250)

    try:
        exit_code = app.exec()
    finally:
        shutdown()
        if thread.is_alive():
            thread.join(timeout=2.0)
        if not thread.is_alive():
            loop.close()

    sys.exit(exit_code)
