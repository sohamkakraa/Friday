"""Incrementally validate Realtime `session.update` fields against the live API."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

import websockets

from friday.core.realtime_client import (
    INPUT_TRANSCRIPTION_MODEL,
    REALTIME_MODEL,
    REALTIME_SAMPLE_RATE,
    REALTIME_URL,
    REALTIME_VOICE,
    SYSTEM_PROMPT_PATH,
    TOOL_DEFINITIONS,
    _turn_detection_block,
    realtime_connect_headers,
)


def _session_steps(instructions: str) -> list[tuple[str, dict[str, Any]]]:
    """Mirror the GA `session.update` shape used by `RealtimeClient._send_session_update`.

    Each step is a *cumulative* patch merged into `session`; the diagnostic prints which
    field tipped the build over so we can isolate API rejections precisely.
    """
    audio_in_format = {"format": {"type": "audio/pcm", "rate": REALTIME_SAMPLE_RATE}}
    audio_in_transcription = {
        **audio_in_format,
        "transcription": {"model": INPUT_TRANSCRIPTION_MODEL},
    }
    audio_in_full = {
        **audio_in_transcription,
        "turn_detection": _turn_detection_block(),
    }
    audio_out = {
        "format": {"type": "audio/pcm", "rate": REALTIME_SAMPLE_RATE},
        "voice": REALTIME_VOICE,
    }
    return [
        ("type+model", {"type": "realtime", "model": REALTIME_MODEL}),
        ("output_modalities", {"output_modalities": ["audio"]}),
        ("audio.input.format", {"audio": {"input": audio_in_format}}),
        ("audio.input.transcription", {"audio": {"input": audio_in_transcription}}),
        ("audio.input.turn_detection", {"audio": {"input": audio_in_full}}),
        ("audio.output", {"audio": {"input": audio_in_full, "output": audio_out}}),
        ("instructions", {"instructions": instructions}),
        ("tools", {"tools": TOOL_DEFINITIONS}),
        ("tool_choice", {"tool_choice": "auto"}),
    ]


async def _next_relevant_event(ws: Any, timeout: float) -> dict[str, Any]:
    """Return the next session.updated or error event (drains others)."""
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        event = json.loads(raw)
        et = event.get("type")
        if et in {"session.updated", "error"}:
            return event
        # session.created, response.*, etc.
        continue


async def main() -> int:
    _model_env = (
        os.environ.get("FRIDAY_REALTIME_MODEL")
        or os.environ.get("ARIA_REALTIME_MODEL")  # pre-rename name
    )
    if _model_env is not None and str(_model_env).strip():
        print(
            f"Using Realtime model: {REALTIME_MODEL!r} "
            "(from FRIDAY_REALTIME_MODEL; repo default is 'gpt-realtime-2' if unset)"
        )
    else:
        print(f"Using Realtime model: {REALTIME_MODEL!r} (default; set FRIDAY_REALTIME_MODEL to override)")
    print(f"Using transcription model: {INPUT_TRANSCRIPTION_MODEL!r}")
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        print(
            "Set OPENAI_API_KEY in the environment for a direct connection to api.openai.com "
            "(or run behind the same auth-injecting proxy as main.py).",
            file=sys.stderr,
        )

    instructions = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
    cumulative: dict[str, Any] = {}
    first_fail: str | None = None

    try:
        async with websockets.connect(
            REALTIME_URL,
            additional_headers=realtime_connect_headers(),
        ) as ws:
            # Drain welcome events until we are idle before first update.
            try:
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    ev = json.loads(raw)
                    if ev.get("type") == "session.created":
                        break
            except TimeoutError:
                pass

            for name, patch in _session_steps(instructions):
                cumulative = {**cumulative, **patch}
                await ws.send(
                    json.dumps({"type": "session.update", "session": cumulative})
                )
                try:
                    ev = await _next_relevant_event(ws, timeout=25.0)
                except TimeoutError:
                    print(f"  ✗  + {name}  →  ERROR: timed out waiting for session.updated / error")
                    first_fail = first_fail or name
                    break
                except websockets.exceptions.ConnectionClosedError as exc:
                    print(f"  ✗  + {name}  →  CONNECTION CLOSED: {exc}")
                    first_fail = first_fail or name
                    break

                if ev.get("type") == "error":
                    err = ev.get("error", {})
                    msg = err.get("message", json.dumps(ev, indent=2))
                    print(f"  ✗  + {name}  →  ERROR: {msg}")
                    first_fail = first_fail or name
                    break

                print(f"  ✓  + {name}")

            if first_fail:
                print(f"\n❌  First failing field: {first_fail!r}")
                return 1
            print("\n✅  All session fields accepted.")
            return 0

    except Exception as exc:  # noqa: BLE001
        print(f"Fatal: {exc}", file=sys.stderr)
        msg = str(exc)
        if "invalid_model" in msg:
            print(
                "Tip: a model id was rejected. The repo default is `gpt-realtime-2` (conversation) "
                "and `gpt-realtime-whisper` (transcription) — both require the GA Realtime endpoint, "
                "which this client now targets (no `OpenAI-Beta` header). If your account is not on "
                "GA, fall back with `export FRIDAY_REALTIME_MODEL=gpt-realtime` and "
                "`export FRIDAY_INPUT_TRANSCRIPTION_MODEL=gpt-4o-mini-transcribe`.",
                file=sys.stderr,
            )
        elif "insufficient_quota" in msg or "1013" in msg:
            print(
                "Tip: OpenAI closed the socket for insufficient quota. Add billing / credits in "
                "https://platform.openai.com/account/billing , confirm the API key belongs to that "
                "account, and check usage limits for your organization.",
                file=sys.stderr,
            )
        return 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
