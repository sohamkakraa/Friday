"""Cancellable, bounded subprocess execution for model-invoked tools."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any


class ProcessCancelled(RuntimeError):
    """Raised when STOP invalidates a running child process."""


class ProcessSupervisor:
    """Track child process groups so STOP can terminate them synchronously."""

    def __init__(self, max_output_chars: int = 200_000) -> None:
        self._lock = threading.RLock()
        self._processes: set[subprocess.Popen[str]] = set()
        self._cancel_epoch = 0
        self._max_output_chars = max(4_000, max_output_chars)

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._processes)

    @property
    def cancel_epoch(self) -> int:
        with self._lock:
            return self._cancel_epoch

    def cancel_all(self) -> int:
        """Invalidate current operations and terminate every active process group."""
        with self._lock:
            self._cancel_epoch += 1
            processes = list(self._processes)
        for process in processes:
            self._terminate(process)
        return len(processes)

    def run(
        self,
        args: Sequence[str] | str,
        *,
        input: str | None = None,
        timeout: float = 30.0,
        shell: bool = False,
        executable: str | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if timeout <= 0:
            raise ValueError("Subprocess timeout must be positive.")
        with self._lock:
            start_epoch = self._cancel_epoch
        process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            shell=shell,
            executable=executable,
            env=dict(env) if env is not None else minimal_environment(),
            cwd=cwd,
            start_new_session=True,
        )
        with self._lock:
            if start_epoch != self._cancel_epoch:
                self._terminate(process)
                raise ProcessCancelled("Process cancelled before it started.")
            self._processes.add(process)
        deadline = time.monotonic() + timeout
        first_communicate = True
        try:
            while True:
                with self._lock:
                    cancelled = start_epoch != self._cancel_epoch
                if cancelled:
                    self._terminate(process)
                    raise ProcessCancelled("Process cancelled by STOP.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate(process)
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    stdout, stderr = process.communicate(
                        input=input if first_communicate else None,
                        timeout=min(0.1, remaining),
                    )
                    break
                except subprocess.TimeoutExpired:
                    first_communicate = False
            with self._lock:
                cancelled = start_epoch != self._cancel_epoch
            if cancelled:
                raise ProcessCancelled("Process cancelled by STOP.")
            stdout = self._bounded(stdout or "")
            stderr = self._bounded(stderr or "")
            return subprocess.CompletedProcess(
                args=args,
                returncode=int(process.returncode or 0),
                stdout=stdout,
                stderr=stderr,
            )
        finally:
            with self._lock:
                self._processes.discard(process)
            if process.poll() is None:
                self._terminate(process)

    def _bounded(self, value: str) -> str:
        if len(value) <= self._max_output_chars:
            return value
        omitted = len(value) - self._max_output_chars
        return value[: self._max_output_chars] + f"\n[{omitted} characters omitted]"

    @staticmethod
    def _terminate(process: subprocess.Popen[Any]) -> None:
        if process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                process.terminate()
            except OSError:
                return
        try:
            process.wait(timeout=0.35)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            try:
                process.kill()
            except OSError:
                return
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass


def minimal_environment(
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return an environment without inherited credentials or API tokens."""
    allowed_exact = {
        "HOME",
        "LANG",
        "LOGNAME",
        "PATH",
        "SHELL",
        "TMPDIR",
        "USER",
        "XPC_FLAGS",
        "XPC_SERVICE_NAME",
    }
    env = {
        key: value
        for key, value in os.environ.items()
        if key in allowed_exact or key.startswith("LC_")
    }
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    if extra:
        env.update({str(key): str(value) for key, value in extra.items()})
    return env


SUPERVISOR = ProcessSupervisor()


__all__ = [
    "ProcessCancelled",
    "ProcessSupervisor",
    "SUPERVISOR",
    "minimal_environment",
]
