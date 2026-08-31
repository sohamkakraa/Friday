"""Friday application launcher.

This module wires the realtime voice engine, local tool executor, audio manager,
and PyQt6 overlay into one runnable desktop application. Qt stays on the main
thread while the asyncio realtime client runs on a background thread.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any


LOGGER = logging.getLogger(__name__)
# Content-free operational logger. Raw transcripts stay in the in-memory UI and
# are never written to logs by default.
CONVERSATION = logging.getLogger("friday.conversation")


class _TranscriptAggregator:
    """Count streamed transcript characters without persisting their content."""

    def __init__(self) -> None:
        self._buffers: dict[str, list[str]] = {"user": [], "friday": []}

    def append(self, text: str, speaker: str) -> None:
        if not text:
            return
        key = "user" if speaker == "user" else "friday"
        self._buffers.setdefault(key, []).append(text)

    def finalize(self, speaker: str) -> None:
        key = "user" if speaker == "user" else "friday"
        chunks = self._buffers.get(key) or []
        merged = "".join(chunks).strip()
        self._buffers[key] = []
        if not merged:
            return
        CONVERSATION.info(
            "[TRANSCRIPT] speaker=%s characters=%d", key, len(merged)
        )


def _summarize_tool_args(args: dict[str, Any], max_len: int = 60) -> str:
    """Render tool args compactly for the transcript tool-call row."""
    if not isinstance(args, dict) or not args:
        return ""
    parts: list[str] = []
    for key, value in args.items():
        if isinstance(value, str):
            shown = f"[text:{len(value)}]"
        elif isinstance(value, (list, tuple, set, dict)):
            shown = f"[{type(value).__name__}:{len(value)}]"
        elif isinstance(value, (bool, int, float)) or value is None:
            shown = repr(value)
        else:
            shown = f"[{type(value).__name__}]"
        parts.append(f"{key}={shown}")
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
    from friday.core.realtime_client import (
        REALTIME_MODEL as _REALTIME_MODEL,
        INPUT_TRANSCRIPTION_MODEL as _INPUT_TRANSCRIPTION_MODEL,
    )
    from friday.core import tool_history
    from friday.core.telemetry import TELEMETRY
    running_loop = asyncio.get_running_loop()
    transcript_log = _TranscriptAggregator()
    e2e_screenshot_dir = os.environ.get(
        "FRIDAY_E2E_SCREENSHOT_DIR", ""
    ).strip()
    e2e_screenshot_counts = {"user": 0, "friday": 0}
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
        from friday.tools import computer_use as _cu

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

        def _on_computer_use_progress(event: dict[str, Any]) -> None:
            try:
                from friday.core import execution as _execution

                event_type = str(event.get("type") or "computer.progress")
                summary = str(
                    event.get("summary")
                    or event.get("reason")
                    or event_type.replace(".", " ")
                )
                status = str(event.get("status") or "running")
                _execution.STORE.add_evidence(
                    summary=f"{event_type}: {summary}"[:240],
                    status=status,
                )
                if event_type == "approval.requested":
                    _execution.STORE.set_run_status(
                        _execution.RunStatus.AWAITING_APPROVAL
                    )
                elif event_type == "approval.resolved" and event.get("approved"):
                    _execution.STORE.set_run_status(_execution.RunStatus.RUNNING)
                elif event_type == "session.cancelled":
                    _execution.STORE.set_run_status(
                        _execution.RunStatus.CANCELLED
                    )
            except Exception:  # noqa: BLE001
                LOGGER.exception("Failed to record computer-use progress")

        _cu.set_progress_callback(_on_computer_use_progress)
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("Could not wire computer-use cost callback: %s", exc)

    try:
        await client.connect()
        overlay.status_signal.emit("listening")
        CONVERSATION.info("[STATUS] realtime connected")

        # Mic-chunk callback. Called from sounddevice's audio thread for every
        # captured PCM16 chunk. When muted we ALSO stop the device entirely
        # (see `apply_mute_state` below) so this callback only runs when
        # streaming is intended; the extra mute_flag check is belt-and-braces.
        async def send_mic_chunk(b64: str) -> None:
            if mute_flag.is_set():
                return
            # Self-echo gate: drop mic chunks while Friday's own TTS is coming
            # out of the speakers. Without this, the laptop mic captures
            # Friday's voice, the server-side VAD fires speech_started, and
            # the response barges-in on itself after roughly one word.
            # See friday.core.settings.echo_suppression_tail_ms for the knob.
            try:
                from friday.core import settings as _friday_settings
                tail_ms = int(_friday_settings.get().echo_suppression_tail_ms)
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
            try:
                await client.send_audio(b64)
            except Exception as exc:  # noqa: BLE001 - keep capture resilient
                LOGGER.debug("Mic audio send failed: %s", exc)

        # Muting stops the device, not only provider transmission. Friday starts
        # muted and capture begins only after an explicit UI/PTT action.
        capture_state = {"running": False}

        def apply_mute_state() -> None:
            should_run = not mute_flag.is_set()
            if should_run and not capture_state["running"]:
                try:
                    audio.start_capture(on_chunk_callback=send_mic_chunk)
                    capture_state["running"] = True
                    LOGGER.info("Mic capture started")
                except Exception as exc:  # noqa: BLE001
                    capture_state["running"] = False
                    mute_flag.set()
                    LOGGER.error("Microphone capture could not start: %s", exc)
                    overlay.external_mute_request.emit(True)
                    overlay.status_signal.emit("needs_attention")
                    overlay.transcript_signal.emit(
                        "Microphone could not start. Check macOS Microphone "
                        "permission and the selected input device.",
                        "friday",
                    )
                    overlay.transcript_done_signal.emit("friday")
            elif (not should_run) and capture_state["running"]:
                audio.stop_capture()
                capture_state["running"] = False
                LOGGER.info("Mic capture stopped")

        def schedule_mute_apply() -> None:
            running_loop.call_soon_threadsafe(apply_mute_state)

        overlay.set_mute_apply_handler(schedule_mute_apply)
        apply_mute_state()
        if os.environ.get("FRIDAY_E2E_AUTO_UNMUTE", "").strip() == "1":
            mute_flag.clear()
            overlay.external_mute_request.emit(False)
            apply_mute_state()
        if os.environ.get("FRIDAY_E2E_AUTO_EXPAND", "").strip() == "1":
            overlay.external_expand_request.emit(True)
            if e2e_screenshot_dir:
                overlay.e2e_screenshot_signal.emit(
                    str(Path(e2e_screenshot_dir) / "before.png")
                )

        assistant_audio_state = {"started": False, "chunks": 0}

        async def on_audio_delta(pcm_bytes: bytes) -> None:
            assistant_audio_state["chunks"] += 1
            if not assistant_audio_state["started"]:
                assistant_audio_state["started"] = True
                CONVERSATION.info("[AUDIO] assistant playback started")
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
            key = "user" if speaker == "user" else "friday"
            if e2e_screenshot_dir:
                e2e_screenshot_counts[key] += 1
                overlay.e2e_screenshot_signal.emit(
                    str(
                        Path(e2e_screenshot_dir)
                        / f"{key}-{e2e_screenshot_counts[key]}.png"
                    )
                )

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
            turn_generation: int | None = None,
        ) -> None:
            from friday.core import execution

            generation = (
                client.turn_generation
                if turn_generation is None
                else int(turn_generation)
            )
            if not client.is_turn_current(generation):
                return
            tool_started = time.perf_counter()
            TELEMETRY.emit(
                "tool.lifecycle",
                tool=fn_name,
                call_id=call_id,
                response_id=response_id,
                generation=generation,
                status="started",
                queue_depth=len(inflight_tools) + 1,
            )
            overlay.status_signal.emit("thinking")
            try:
                summary_args = _summarize_tool_args(args)
            except Exception:  # noqa: BLE001 - cosmetic only
                summary_args = ""
            label = f"{fn_name}({summary_args})" if summary_args else fn_name
            overlay.tool_signal.emit(label)
            CONVERSATION.info("[TOOL] name=%s call_id=%s", fn_name, call_id)

            plan_tools = {"propose_execution_plan", "update_execution_step"}
            if fn_name == "propose_execution_plan":
                # A fresh, current user turn may legitimately begin with a
                # plan after STOP/correction invalidated the previous turn.
                execution.CONTROLLER.reset()
            active_before = execution.STORE.active_run()
            active = active_before
            if fn_name not in plan_tools:
                new_implicit = active_before is None or active_before.status in {
                    execution.RunStatus.COMPLETED,
                    execution.RunStatus.FAILED,
                    execution.RunStatus.CANCELLED,
                }
                active = execution.STORE.ensure_implicit_run(
                    title=fn_name.replace("_", " ").title()
                )
                if new_implicit:
                    execution.CONTROLLER.reset()
                current = next(
                    (
                        step
                        for step in active.steps
                        if step.step_id == active.current_step_id
                        and step.status
                        not in execution.TERMINAL_STEP_STATUSES
                    ),
                    None,
                )
                running = current or next(
                    (
                        step
                        for step in active.steps
                        if step.status == execution.StepStatus.RUNNING
                    ),
                    None,
                )
                pending = running or next(
                    (
                        step
                        for step in active.steps
                        if step.status == execution.StepStatus.PENDING
                    ),
                    None,
                )
                step_id = pending.step_id if pending else ""
                if step_id and pending.status != execution.StepStatus.RUNNING:
                    execution.STORE.update_step(
                        step_id, status=execution.StepStatus.RUNNING
                    )
            else:
                step_id = ""

            inflight_tools[call_id] = fn_name
            _push_inflight()
            history_id = tool_history.LOG.start(
                call_id=call_id,
                response_id=response_id,
                name=fn_name,
                args_preview=summary_args,
                run_id=active.run_id if active is not None else "",
                step_id=step_id,
            )
            if fn_name not in plan_tools:
                execution.STORE.add_evidence(
                    step_id=step_id,
                    tool_entry_id=history_id,
                    summary=label,
                    status="running",
                )
            result = ""
            was_cancelled = False
            try:
                if fn_name not in plan_tools:
                    runnable = await asyncio.to_thread(
                        execution.CONTROLLER.wait_until_runnable
                    )
                    if not runnable:
                        result = "Error: execution cancelled before tool start."
                    else:
                        result = await asyncio.to_thread(
                            tool_executor.execute, fn_name, args
                        )
                else:
                    result = await asyncio.to_thread(
                        tool_executor.execute, fn_name, args
                    )
            except asyncio.CancelledError:
                was_cancelled = True
                result = "Error: tool cancelled by user."
            finally:
                if not client.is_turn_current(generation):
                    was_cancelled = True
                    result = "Error: stale tool result discarded after interruption."
                inflight_tools.pop(call_id, None)
                _push_inflight()
                tool_history.LOG.finish(history_id, result=result or "")
                if fn_name not in plan_tools:
                    evidence_status = (
                        "cancelled"
                        if was_cancelled
                        else "error"
                        if (result or "").lower().startswith(("error", "failed"))
                        else "ok"
                    )
                    execution.STORE.add_evidence(
                        step_id=step_id,
                        tool_entry_id=history_id,
                        summary=(result or label)[:240],
                        status=evidence_status,
                    )
                    if (
                        active is not None
                        and active.implicit
                        and not inflight_tools
                        and step_id
                    ):
                        latest = execution.STORE.active_run()
                        failed_any = bool(
                            latest
                            and any(
                                evidence.status in {"error", "cancelled"}
                                for step in latest.steps
                                for evidence in step.evidence
                            )
                        )
                        execution.STORE.update_step(
                            step_id,
                            status=(
                                execution.StepStatus.CANCELLED
                                if was_cancelled
                                else execution.StepStatus.FAILED
                                if failed_any
                                else execution.StepStatus.COMPLETED
                            ),
                            summary=(result or "")[:180],
                            verification=(
                                execution.VerificationStatus.UNVERIFIED
                                if not failed_any
                                else execution.VerificationStatus.FAILED
                            ),
                        )
                TELEMETRY.emit(
                    "tool.lifecycle",
                    tool=fn_name,
                    call_id=call_id,
                    response_id=response_id,
                    generation=generation,
                    status=(
                        "cancelled"
                        if was_cancelled
                        else "error"
                        if (result or "").lower().startswith(
                            ("error", "failed", "rejected")
                        )
                        else "ok"
                    ),
                    duration_ms=int(
                        (time.perf_counter() - tool_started) * 1_000
                    ),
                    queue_depth=len(inflight_tools),
                )
            if was_cancelled:
                return
            CONVERSATION.info(
                "[TOOL RESULT] name=%s call_id=%s characters=%d",
                fn_name,
                call_id,
                len(result or ""),
            )
            await client.send_tool_result(
                call_id,
                result,
                response_id=response_id,
                turn_generation=generation,
            )

        async def on_speech_started(*_args: Any) -> None:
            from friday.core import execution
            from friday.core.process_supervisor import SUPERVISOR

            audio.stop_playback()
            ms_played = audio.get_audio_duration_ms()
            LOGGER.debug("User interruption after %s ms of assistant audio", ms_played)
            execution.CONTROLLER.stop()
            SUPERVISOR.cancel_all()
            client.cancel_all_tool_tasks()
            try:
                from friday.tools import computer_use as _cu

                _cu.cancel_all()
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("computer_use interruption failed: %s", exc)
            await client.cancel_active_response()
            audio.reset_playback_counter()
            overlay.status_signal.emit("listening")

        async def emergency_stop() -> int:
            """Cancel speech, tools, and Computer Use — wired to the STOP button."""
            from friday.core import execution
            from friday.core.process_supervisor import SUPERVISOR

            mute_flag.set()
            audio.stop_capture()
            capture_state["running"] = False
            await audio.drain_capture_callbacks(timeout=0.2)
            audio.stop_playback()
            audio.reset_playback_counter()
            execution.CONTROLLER.stop()
            try:
                from friday.tools import computer_use as _cu

                _cu.cancel_all()
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("computer_use.cancel_all failed: %s", exc)
            SUPERVISOR.cancel_all()
            tools_cancelled = client.cancel_all_tool_tasks()
            TELEMETRY.emit(
                "execution.stop",
                generation=client.turn_generation,
                cancelled_count=tools_cancelled,
                status="requested",
            )
            await client.cancel_active_response()
            overlay.status_signal.emit("listening")
            return tools_cancelled

        overlay.set_emergency_stop_handler(emergency_stop)

        async def on_speech_stopped() -> None:
            overlay.status_signal.emit("thinking")

        async def on_response_done() -> None:
            if assistant_audio_state["started"]:
                CONVERSATION.info(
                    "[AUDIO] assistant playback completed chunks=%d",
                    assistant_audio_state["chunks"],
                )
            assistant_audio_state["started"] = False
            assistant_audio_state["chunks"] = 0
            audio.reset_playback_counter()
            if (
                not mute_flag.is_set()
                and os.environ.get(
                    "FRIDAY_E2E_KEEP_MIC_OPEN", ""
                ).strip()
                != "1"
            ):
                mute_flag.set()
                audio.stop_capture()
                capture_state["running"] = False
                overlay.external_mute_request.emit(True)
                CONVERSATION.info(
                    "[STATUS] one-shot listening complete — mic muted"
                )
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

        reconnect_attempt = 0
        while not client.closing:
            try:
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
                if client.closing:
                    break
                raise ConnectionError("Realtime connection closed.")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - bounded reconnect loop
                if client.closing:
                    break
                reconnect_attempt += 1
                delay = min(30.0, float(2 ** min(reconnect_attempt - 1, 5)))
                LOGGER.warning(
                    "Realtime transport lost; reconnecting in %.1fs: %s",
                    delay,
                    type(exc).__name__,
                )
                TELEMETRY.emit(
                    "session.reconnect",
                    retry=reconnect_attempt,
                    status="waiting",
                    error_code=type(exc).__name__,
                )
                overlay.status_signal.emit("reconnecting")
                from friday.core import execution as _reconnect_execution

                _reconnect_execution.CONTROLLER.stop()
                try:
                    from friday.core.process_supervisor import SUPERVISOR

                    SUPERVISOR.cancel_all()
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(delay)
                await client.reconnect()
                reconnect_attempt = 0
                overlay.status_signal.emit("listening")
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - launcher should surface backend errors to UI/logs
        LOGGER.exception("Friday voice loop stopped unexpectedly: %s", exc)
        overlay.status_signal.emit("idle")
        overlay.transcript_signal.emit(f"Voice engine error: {exc}", "friday")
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

    from friday.core.audio_manager import AudioManager
    from friday.core.cost_tracker import CostTracker
    from friday.core.realtime_client import RealtimeClient
    from friday.core.tool_executor import ToolExecutor
    from friday.ui.overlay import MUTE_UI_ENABLED, FridayOverlay

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Make the conversation logger stand out by suppressing its noisier siblings to WARNING.
    logging.getLogger("friday.conversation").setLevel(logging.INFO)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # Keep running in background.

    overlay = FridayOverlay()
    overlay.show()

    client = RealtimeClient()
    audio = AudioManager()
    executor = ToolExecutor()
    cost_tracker = CostTracker()

    loop = asyncio.new_event_loop()

    # Persist one redacted episode per terminal execution run. Consolidation
    # runs off the Qt/Realtime threads and never stores raw transcripts.
    from friday.core import execution as _memory_execution
    from friday.core import settings as _memory_settings

    _remembered_run_ids: set[str] = set()
    _memory_lock = threading.Lock()

    def _persist_terminal_run() -> None:
        memory_config = _memory_settings.get()
        if not (
            memory_config.memory_enabled
            and memory_config.memory_capture_summaries
        ):
            return
        run = _memory_execution.STORE.active_run()
        if run is None or run.status not in {
            _memory_execution.RunStatus.COMPLETED,
            _memory_execution.RunStatus.FAILED,
            _memory_execution.RunStatus.CANCELLED,
        }:
            return
        with _memory_lock:
            if run.run_id in _remembered_run_ids:
                return
            _remembered_run_ids.add(run.run_id)

        def save() -> None:
            try:
                from friday.core.memory_consolidator import consolidate_run
                from friday.core.memory_store import get_store

                consolidate_run(
                    get_store(), run, memory_config.memory_retention_days
                )
            except Exception:
                LOGGER.exception("Could not consolidate execution memory")

        threading.Thread(target=save, daemon=True).start()

    _memory_execution.STORE.subscribe(_persist_terminal_run)
    if _memory_settings.get().memory_enabled:
        def _purge_expired_memory() -> None:
            try:
                from friday.core.memory_store import get_store

                get_store().purge_expired()
            except Exception:
                LOGGER.exception("Could not purge expired memory")

        threading.Thread(
            target=_purge_expired_memory,
            daemon=True,
        ).start()

    # Thread-safe mute flag — only used when the mic-pill mute UI is enabled.
    mute_flag = threading.Event()
    if MUTE_UI_ENABLED:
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
            apply_callback = overlay.mute_apply_handler()
            if callable(apply_callback):
                try:
                    apply_callback()
                except Exception as exc:  # noqa: BLE001 - never crash UI on audio toggle
                    LOGGER.warning("Mute apply failed: %s", exc)

        overlay.mute_toggled.connect(on_mute_toggled)
    else:
        CONVERSATION.info("[STATUS] mic always on — speak anytime to interrupt or talk")

    # ---- Emergency STOP — speech, tools, and Computer Use ----------------
    def _on_stop_all_requested() -> None:
        # Stop local TTS immediately even if the asyncio loop is not ready yet.
        overlay.cancel_pending_prompts()
        try:
            audio.stop_playback()
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("stop_playback failed: %s", exc)

        stop_coro = overlay.emergency_stop_handler()
        if loop.is_running() and stop_coro is not None:
            future = asyncio.run_coroutine_threadsafe(stop_coro(), loop)

            def _log_stop(completed: Any) -> None:
                try:
                    if completed.cancelled():
                        return
                    exc = completed.exception()
                    if exc is not None:
                        LOGGER.warning("Emergency stop failed: %s", exc)
                        return
                    n = completed.result()
                    CONVERSATION.info(
                        "[STATUS] STOP pressed — cancelled %d in-flight tool task(s); "
                        "speech and Computer Use halted",
                        n,
                    )
                except Exception as log_exc:  # noqa: BLE001
                    LOGGER.warning("Emergency stop callback failed: %s", log_exc)

            future.add_done_callback(_log_stop)
        else:
            CONVERSATION.info("[STATUS] STOP pressed — playback halted (voice loop not ready)")

    overlay.stop_all_requested.connect(_on_stop_all_requested)

    # ---- Global push-to-talk (only when mic-mute UI is enabled) ----------
    _ptt_listener: PushToTalkListener | None = None
    if MUTE_UI_ENABLED:
        from friday.core import settings as _ptt_settings
        from friday.core.push_to_talk import PushToTalkListener

        _ptt_state: dict[str, Any] = {"prior_muted": None}

        def _on_ptt_press() -> None:
            _ptt_state["prior_muted"] = overlay.is_muted()
            if overlay.is_muted():
                overlay.external_mute_request.emit(False)
            overlay.status_signal.emit("listening")

        def _on_ptt_release() -> None:
            prior = _ptt_state.get("prior_muted")
            _ptt_state["prior_muted"] = None
            if prior:
                overlay.external_mute_request.emit(True)

        _ptt_key = (_ptt_settings.get().push_to_talk_key or "").strip().lower()
        if _ptt_key and _ptt_key not in {"none", "off", "disabled"}:
            _ptt_listener = PushToTalkListener(
                on_press=_on_ptt_press,
                on_release=_on_ptt_release,
                hotkey=_ptt_key,
            )
            _ptt_listener.start()
            if _ptt_listener.is_running():
                _friendly = {
                    "right_option": "Right Option (⌥)",
                    "right_cmd": "Right Cmd (⌘)",
                    "caps_lock": "Caps Lock",
                }.get(_ptt_key, _ptt_key.upper())
                CONVERSATION.info(
                    "[STATUS] push-to-talk armed on %s — hold to speak, release to mute",
                    _friendly,
                )
            else:
                LOGGER.warning(
                    "Push-to-talk could not start; use the mic control until "
                    "Input Monitoring and the configured key are available."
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
        from friday.core import execution as _typed_execution
        from friday.core.process_supervisor import SUPERVISOR as _typed_supervisor

        _typed_execution.CONTROLLER.stop()
        overlay.cancel_pending_prompts("Superseded by a new user request")
        _typed_supervisor.cancel_all()
        client.cancel_all_tool_tasks()
        try:
            from friday.tools import computer_use as _typed_cu

            _typed_cu.cancel_all()
        except Exception as exc:  # noqa: BLE001
            LOGGER.debug("Typed interruption computer-use stop failed: %s", exc)
        CONVERSATION.info("[USER:typed] characters=%d", len(cleaned))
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
    # itself mutates friday.core.settings.STORE; when fields that need a live
    # session.update change, we forward that to the realtime client thread.
    settings_dialog_state: dict[str, Any] = {"dialog": None}

    def _open_settings_dialog() -> None:
        from friday.core.settings import STORE as SETTINGS_STORE
        from friday.ui.settings_dialog import SettingsDialog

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
        from friday.ui.tool_history_dialog import ToolHistoryDialog

        dlg = history_dialog_state.get("dialog")
        if dlg is None:
            dlg = ToolHistoryDialog(parent=overlay)
            history_dialog_state["dialog"] = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    overlay.history_requested.connect(_open_history_dialog)

    memory_dialog_state: dict[str, Any] = {"dialog": None}

    def _open_memory_dialog() -> None:
        from friday.ui.memory_dialog import MemoryDialog

        dlg = memory_dialog_state.get("dialog")
        if dlg is None:
            try:
                dlg = MemoryDialog(parent=overlay)
            except Exception as exc:  # noqa: BLE001
                LOGGER.error("Memory dialog could not open: %s", exc)
                overlay.status_signal.emit("needs_attention")
                overlay.transcript_signal.emit(
                    "Memory could not be opened. The encrypted database was "
                    "preserved; check Keychain access.",
                    "friday",
                )
                overlay.transcript_done_signal.emit("friday")
                return
            memory_dialog_state["dialog"] = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    overlay.memory_requested.connect(_open_memory_dialog)

    # Capability prompt bridge — the request_capability tool fires this from
    # the asyncio thread; we hop onto the Qt thread via the overlay's signal
    # and stash the resolver so the user's Grant/Deny click can answer the
    # tool back. Without this wiring the tool auto-denies.
    import uuid as _uuid

    from friday.tools import capabilities as _capabilities

    def _prompt_capability_from_async(
        name: str, reason: str, suggested: str, resolver: Any
    ) -> None:
        request_id = _uuid.uuid4().hex

        def _logged_resolver(granted: bool, note: str) -> None:
            CONVERSATION.info(
                "[CAPABILITY%s] name=%s note_chars=%d",
                "✓" if granted else "✗",
                name,
                len(note or ""),
            )
            try:
                resolver(granted, note)
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("Capability resolver raised for %s: %s", name, exc)

        overlay.register_capability_resolver(request_id, _logged_resolver)
        overlay.capability_request_signal.emit(request_id, name, reason, suggested)
        CONVERSATION.info(
            "[CAPABILITY?] name=%s reason_chars=%d suggested_chars=%d",
            name,
            len(reason or ""),
            len(suggested or ""),
        )

    _capabilities.set_prompt_callback(_prompt_capability_from_async)

    # Execution approval bridge. Unlike capability grants, these approvals are
    # exact and single-use: the proposed plan/action is queued in the execution
    # sheet and its resolver is consumed after one decision.
    from friday.core import execution as _execution

    def _prompt_execution_approval(
        request_id: str,
        title: str,
        reason: str,
        risk: str,
        target: str,
        resolver: Any,
    ) -> None:
        overlay.register_execution_approval_resolver(request_id, resolver)
        overlay.execution_approval_request_signal.emit(
            request_id, title, reason, risk, target
        )
        CONVERSATION.info(
            "[APPROVAL?] risk=%s title_chars=%d target_chars=%d",
            risk,
            len(title or ""),
            len(target or ""),
        )

    _execution.CONTROLLER.set_approval_prompt(_prompt_execution_approval)

    thread = threading.Thread(
        target=start_async_loop,
        args=(loop, client, audio, executor, overlay, mute_flag, cost_tracker),
        daemon=True,
    )
    thread.start()

    # Push the cost/model pill once a second so whisper seconds tick up live
    # even between response.done events.
    def _tick_cost_label() -> None:
        from friday.core.realtime_client import REALTIME_MODEL, INPUT_TRANSCRIPTION_MODEL
        snap = cost_tracker.snapshot()
        if snap.computer_use_usd > 0:
            label = (
                f"{REALTIME_MODEL} + {INPUT_TRANSCRIPTION_MODEL} + computer-use"
                f"  ·  ${snap.usd_total:.4f}"
                f" (CU ${snap.computer_use_usd:.4f})"
            )
        else:
            label = (
                f"{REALTIME_MODEL} + {INPUT_TRANSCRIPTION_MODEL}"
                f"  ·  ${snap.usd_total:.4f}"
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
        from friday.core import execution as _shutdown_execution
        from friday.core.process_supervisor import SUPERVISOR as _shutdown_supervisor

        _shutdown_execution.CONTROLLER.stop()
        _shutdown_supervisor.cancel_all()
        client.cancel_all_tool_tasks()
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
