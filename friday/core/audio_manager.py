"""Microphone capture and speaker playback for Friday."""

from __future__ import annotations

import asyncio
import base64
import inspect
import logging
import math
import queue
import threading
from concurrent.futures import CancelledError, Future
from time import monotonic as _monotonic
from typing import Callable, Optional

import numpy as np

try:
    import sounddevice as sd
except ModuleNotFoundError:
    class _UnavailableSoundDevice:
        class CallbackFlags:
            pass

        @staticmethod
        def InputStream(**_kwargs: object) -> object:
            raise RuntimeError("Microphone capture requires the sounddevice package.")

        @staticmethod
        def OutputStream(**_kwargs: object) -> object:
            raise RuntimeError("Audio playback requires the sounddevice package.")

    sd = _UnavailableSoundDevice()  # type: ignore[assignment]

SAMPLE_RATE = 24000
CHANNELS = 1
DTYPE = "int16"
CHUNK_SAMPLES = 1024
LOGGER = logging.getLogger(__name__)


def _resample_pcm16(
    samples: np.ndarray,
    source_rate: int,
    target_rate: int = SAMPLE_RATE,
) -> np.ndarray:
    """Resample mono PCM16 while preserving the expected two-dimensional shape."""
    pcm = samples.astype(np.int16, copy=False)
    if source_rate == target_rate:
        return pcm
    if source_rate > target_rate and source_rate % target_rate == 0:
        return pcm[:: source_rate // target_rate]
    from scipy.signal import resample_poly

    divisor = math.gcd(source_rate, target_rate)
    rendered = resample_poly(
        pcm.astype(np.float32),
        target_rate // divisor,
        source_rate // divisor,
        axis=0,
    )
    return np.clip(np.rint(rendered), -32768, 32767).astype(np.int16)


class AudioManager:
    """Manage PCM16 microphone capture and realtime speaker playback."""

    def __init__(self, max_pending_capture_callbacks: int = 8) -> None:
        if max_pending_capture_callbacks < 1:
            raise ValueError("max_pending_capture_callbacks must be at least 1.")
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
        self._max_pending_capture_callbacks = int(max_pending_capture_callbacks)
        self._capture_lock = threading.Lock()
        self._capture_accepting = False
        self._capture_loop: asyncio.AbstractEventLoop | None = None
        self._capture_pending_count = 0
        self._capture_futures: set[Future[object]] = set()

    @property
    def pending_capture_count(self) -> int:
        """Number of microphone callbacks currently running or awaiting dispatch."""
        with self._capture_lock:
            return self._capture_pending_count

    @property
    def pending_callback_count(self) -> int:
        """Backward-friendly alias for capture callback observability."""
        return self.pending_capture_count

    def _release_capture_slot(self, future: Future[object] | None = None) -> None:
        if future is not None:
            try:
                if not future.cancelled():
                    future.exception()
            except (CancelledError, Exception):
                # Callback failures must not escape into sounddevice's thread.
                pass
        with self._capture_lock:
            if future is not None:
                self._capture_futures.discard(future)
            self._capture_pending_count = max(0, self._capture_pending_count - 1)

    @staticmethod
    async def _await_callback(result: object) -> object:
        return await result  # type: ignore[misc]

    def schedule_capture_callback(
        self,
        encoded_chunk: str,
        callback: Callable[[str], object],
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> bool:
        """Dispatch one mic chunk if bounded callback capacity is available."""
        with self._capture_lock:
            if (
                not self._capture_accepting
                or self._capture_pending_count >= self._max_pending_capture_callbacks
            ):
                return False
            self._capture_pending_count += 1
            callback_loop = loop or self._capture_loop

        try:
            result = callback(encoded_chunk)
            if not inspect.isawaitable(result):
                self._release_capture_slot()
                return True
            if callback_loop is not None and callback_loop.is_running():
                awaitable = self._await_callback(result)
                future = asyncio.run_coroutine_threadsafe(
                    awaitable, callback_loop
                )
                with self._capture_lock:
                    self._capture_futures.add(future)
                    cancel_future = not self._capture_accepting
                future.add_done_callback(self._release_capture_slot)
                if cancel_future:
                    future.cancel()
                return True
            asyncio.run(self._await_callback(result))
            self._release_capture_slot()
            return True
        except Exception:
            if "awaitable" in locals() and inspect.iscoroutine(awaitable):
                awaitable.close()
            if "result" in locals() and inspect.iscoroutine(result):
                result.close()
            self._release_capture_slot()
            return False

    async def drain_capture_callbacks(self, timeout: float | None = None) -> bool:
        """Wait for scheduled microphone callbacks; return False on timeout."""
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be non-negative or None.")
        deadline = None if timeout is None else _monotonic() + timeout
        while self.pending_capture_count:
            with self._capture_lock:
                futures = tuple(self._capture_futures)
            remaining = None if deadline is None else max(0.0, deadline - _monotonic())
            if remaining == 0.0:
                return False
            if futures:
                wrapped = [asyncio.wrap_future(future) for future in futures]
                done, _ = await asyncio.wait(wrapped, timeout=remaining)
                for finished in done:
                    try:
                        finished.result()
                    except (asyncio.CancelledError, Exception):
                        pass
            else:
                await asyncio.sleep(
                    0.01 if remaining is None else min(0.01, remaining)
                )
        return True

    def start_capture(self, on_chunk_callback: Callable[[str], object]) -> None:
        """Start microphone capture and invoke callback with base64 PCM16 chunks."""
        if self.input_stream is not None:
            return

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._capture_lock:
            self._capture_accepting = True
            self._capture_loop = loop

        capture_rate = SAMPLE_RATE

        def input_callback(indata: np.ndarray, frames: int, time: object, status: sd.CallbackFlags) -> None:
            del frames, time
            if status:
                # Keep capture resilient; realtime client/status UI can decide how to surface warnings.
                pass
            raw_bytes = _resample_pcm16(
                indata, capture_rate, SAMPLE_RATE
            ).tobytes()
            encoded = base64.b64encode(raw_bytes).decode("ascii")
            self.schedule_capture_callback(
                encoded, on_chunk_callback, loop=loop
            )

        def open_stream(rate: int) -> object:
            blocksize = max(
                1, int(round(CHUNK_SAMPLES * rate / SAMPLE_RATE))
            )
            stream = sd.InputStream(
                samplerate=rate,
                channels=CHANNELS,
                dtype=DTYPE,
                blocksize=blocksize,
                callback=input_callback,
            )
            stream.start()
            return stream

        try:
            self.input_stream = open_stream(SAMPLE_RATE)
        except Exception as primary_error:
            self.input_stream = None
            try:
                device = sd.query_devices(kind="input")
                fallback_rate = int(
                    round(float(device.get("default_samplerate", 0)))
                )
                if fallback_rate <= 0 or fallback_rate == SAMPLE_RATE:
                    raise primary_error
                capture_rate = fallback_rate
                LOGGER.warning(
                    "24 kHz microphone stream failed; retrying at device rate %d Hz",
                    capture_rate,
                )
                self.input_stream = open_stream(capture_rate)
            except Exception:
                with self._capture_lock:
                    self._capture_accepting = False
                    self._capture_loop = None
                raise primary_error

    def stop_capture(self, cancel_pending: bool = True) -> None:
        """Stop microphone intake and optionally cancel pending callbacks."""
        stream = self.input_stream
        self.input_stream = None
        with self._capture_lock:
            self._capture_accepting = False
            self._capture_loop = None
            futures = tuple(self._capture_futures) if cancel_pending else ()
        try:
            if stream is not None:
                try:
                    stream.stop()
                finally:
                    stream.close()
        finally:
            for future in futures:
                future.cancel()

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
