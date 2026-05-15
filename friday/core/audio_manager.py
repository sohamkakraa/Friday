"""Microphone capture and speaker playback for Friday."""

from __future__ import annotations

import asyncio
import base64
import inspect
import queue
import threading
from time import monotonic as _monotonic
from typing import Callable, Optional

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 24000
CHANNELS = 1
DTYPE = "int16"
CHUNK_SAMPLES = 1024


class AudioManager:
    """Manage PCM16 microphone capture and realtime speaker playback."""

    def __init__(self) -> None:
        self.input_stream: Optional[sd.InputStream] = None
        self.output_stream: Optional[sd.OutputStream] = None
        self.playback_queue: queue.Queue[bytes] = queue.Queue()
        self._pending_bytes: bytes = b""
        self._played_samples = 0
        self._counter_lock = threading.Lock()
        # Monotonic ms timestamp of the most recent moment the output device
        # actually pulled non-silence bytes from us. Used by callers (mic
        # gating) to decide whether the microphone is currently capturing
        # Friday's own speech through the speakers. 0.0 == never played.
        self._last_played_at_ms: float = 0.0

    def start_capture(self, on_chunk_callback: Callable[[str], object]) -> None:
        """Start microphone capture and invoke callback with base64 PCM16 chunks."""
        if self.input_stream is not None:
            return

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        def input_callback(indata: np.ndarray, frames: int, time: object, status: sd.CallbackFlags) -> None:
            del frames, time
            if status:
                # Keep capture resilient; realtime client/status UI can decide how to surface warnings.
                pass
            raw_bytes = indata.astype(np.int16, copy=False).tobytes()
            encoded = base64.b64encode(raw_bytes).decode("ascii")
            try:
                result = on_chunk_callback(encoded)
                if inspect.isawaitable(result):
                    if loop and loop.is_running():
                        asyncio.run_coroutine_threadsafe(result, loop)
                    else:
                        asyncio.run(result)
            except Exception:
                # Audio callbacks must never raise into sounddevice internals.
                pass

        self.input_stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype=DTYPE,
            blocksize=CHUNK_SAMPLES,
            callback=input_callback,
        )
        self.input_stream.start()

    def stop_capture(self) -> None:
        """Stop microphone capture."""
        if self.input_stream is None:
            return
        self.input_stream.stop()
        self.input_stream.close()
        self.input_stream = None

    def _ensure_output_stream(self) -> None:
        if self.output_stream is not None:
            return

        sample_size = np.dtype(DTYPE).itemsize * CHANNELS

        def output_callback(outdata: np.ndarray, frames: int, time: object, status: sd.CallbackFlags) -> None:
            del time, status
            needed = frames * sample_size

            buf = self._pending_bytes
            while len(buf) < needed:
                try:
                    buf += self.playback_queue.get_nowait()
                except queue.Empty:
                    break

            real_len = min(len(buf), needed)
            to_play = buf[:needed]
            if len(to_play) < needed:
                # Underflow → pad with silence to keep the audio device fed.
                to_play += b"\x00" * (needed - len(to_play))
                self._pending_bytes = b""
            else:
                self._pending_bytes = buf[needed:]

            samples = np.frombuffer(to_play, dtype=np.int16).reshape(-1, CHANNELS)
            outdata[:] = samples[:frames]

            with self._counter_lock:
                self._played_samples += real_len // sample_size
                if real_len > 0:
                    # NOTE: ``time`` here is the sounddevice callback parameter
                    # (and is ``del``ed above). Use the module-level alias so
                    # we don't hit UnboundLocalError on every audio frame.
                    self._last_played_at_ms = _monotonic() * 1000.0

        self.output_stream = sd.OutputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype=DTYPE,
            blocksize=CHUNK_SAMPLES,
            callback=output_callback,
        )
        self.output_stream.start()

    def play_audio(self, pcm_bytes: bytes) -> None:
        """Queue PCM16 audio bytes for playback."""
        if not pcm_bytes:
            return
        self._ensure_output_stream()
        self.playback_queue.put(pcm_bytes)
        # Close the self-echo gate as soon as we *queue* audio, not only when
        # the output device physically pulls bytes — between the first delta
        # arriving and the audio callback firing there is a small latency
        # window during which the mic would otherwise be wide open.
        with self._counter_lock:
            self._last_played_at_ms = _monotonic() * 1000.0

    def stop_playback(self) -> None:
        """Stop playback and clear queued audio, typically after user interruption."""
        while True:
            try:
                self.playback_queue.get_nowait()
            except queue.Empty:
                break
        self._pending_bytes = b""
        if self.output_stream is not None:
            self.output_stream.stop()
            self.output_stream.close()
            self.output_stream = None

    def get_audio_duration_ms(self) -> int:
        """Return milliseconds of non-silence audio played since last reset."""
        with self._counter_lock:
            samples = self._played_samples
        return int(samples * 1000 / SAMPLE_RATE)

    def reset_playback_counter(self) -> None:
        """Reset playback duration counter."""
        with self._counter_lock:
            self._played_samples = 0

    def is_likely_self_echo(self, tail_ms: int = 300) -> bool:
        """Return True if Friday is currently playing or just stopped playing audio.

        Used to gate the microphone so the open speakers' output isn't captured
        and re-sent to the realtime API as "user speech" (which causes Friday
        to barge in on its own voice and cut its first word).

        ``tail_ms`` keeps the gate open briefly after the last played sample
        so the speaker's acoustic tail and a typical room reverb don't leak
        through. Set ``tail_ms=0`` to disable the tail (full duplex, requires
        headphones or hardware AEC to work).
        """
        if tail_ms <= 0:
            return False
        with self._counter_lock:
            last = self._last_played_at_ms
        if last <= 0.0:
            return False
        now_ms = _monotonic() * 1000.0
        return (now_ms - last) < tail_ms
