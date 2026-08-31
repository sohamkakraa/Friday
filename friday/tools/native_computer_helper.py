"""Local stdio client for the optional signed Swift computer helper."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Any


PROTOCOL_VERSION = 1
EXPECTED_SERVICE = "FridayComputerHelper"
DEFAULT_RESPONSE_TIMEOUT_S = 15.0
DEFAULT_SHUTDOWN_TIMEOUT_S = 1.0
DEFAULT_MAX_MESSAGE_BYTES = 8 * 1024 * 1024
STDERR_TAIL_BYTES = 16 * 1024
DEV_BINARY_ENV_FLAG = "FRIDAY_COMPUTER_HELPER_ALLOW_DEV_BINARY"
EXPECTED_BUNDLE_ID = "ai.prosus.friday.computer-helper"

DEFAULT_APP_BINARY = (
    Path(__file__).resolve().parents[2]
    / "native"
    / "FridayComputerHelper"
    / "dist"
    / "FridayComputerHelper.app"
    / "Contents"
    / "MacOS"
    / "FridayComputerHelper"
)
DEFAULT_DEV_BINARY = (
    Path(__file__).resolve().parents[2]
    / "native"
    / "FridayComputerHelper"
    / ".build"
    / "release"
    / "FridayComputerHelper"
)
PACKAGED_APP_BINARY = (
    Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    / "FridayComputerHelper.app"
    / "Contents"
    / "MacOS"
    / "FridayComputerHelper"
)
PACKAGED_RESOURCE_BINARY = (
    Path(sys.executable).resolve().parent.parent
    / "Resources"
    / "FridayComputerHelper.app"
    / "Contents"
    / "MacOS"
    / "FridayComputerHelper"
)


class NativeComputerHelperError(RuntimeError):
    """Base error for native-helper transport and protocol failures."""


class NativeComputerHelperTimeout(NativeComputerHelperError):
    """Raised when the helper does not answer within the response deadline."""


class NativeComputerHelperProtocolError(NativeComputerHelperError):
    """Raised when the helper violates the bounded JSON-lines protocol."""


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _minimal_environment() -> dict[str, str]:
    """Return the small environment needed by a local macOS app executable."""
    environment = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
    }
    for name in ("HOME", "TMPDIR", "LC_ALL", "LC_CTYPE"):
        value = os.environ.get(name)
        if value:
            environment[name] = value
    return environment


class NativeComputerHelper:
    """Authenticated-by-parent-process IPC over private stdin/stdout pipes."""

    def __init__(
        self,
        executable: str | Path | None = None,
        *,
        response_timeout: float = DEFAULT_RESPONSE_TIMEOUT_S,
        shutdown_timeout: float = DEFAULT_SHUTDOWN_TIMEOUT_S,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    ) -> None:
        configured = os.environ.get("FRIDAY_COMPUTER_HELPER_PATH", "").strip()
        allow_development = _env_flag(DEV_BINARY_ENV_FLAG)
        candidates: list[tuple[Path | None, bool]] = [
            (Path(executable) if executable else None, False),
            (Path(configured) if configured else None, not allow_development),
            (PACKAGED_APP_BINARY, True),
            (PACKAGED_RESOURCE_BINARY, True),
            (DEFAULT_APP_BINARY, True),
        ]
        if allow_development:
            candidates.append((DEFAULT_DEV_BINARY, False))
        selected = next(
            (
                (candidate, require_signature)
                for candidate, require_signature in candidates
                if candidate
                and candidate.is_file()
                and os.access(candidate, os.X_OK)
            ),
            None,
        )
        self.executable = selected[0] if selected else None
        self._require_signature = bool(selected and selected[1])
        self.response_timeout = max(0.01, float(response_timeout))
        self.shutdown_timeout = max(0.01, float(shutdown_timeout))
        self.max_message_bytes = max(1_024, int(max_message_bytes))
        self._process: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self._stdout_queue: queue.Queue[
            bytes | BaseException | None
        ] = queue.Queue(maxsize=1)
        self._reader_stop = threading.Event()
        self._stderr_chunks: deque[bytes] = deque()
        self._stderr_size = 0
        self._stderr_lock = threading.Lock()
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._health: dict[str, Any] | None = None

    @property
    def available(self) -> bool:
        return self.executable is not None

    @property
    def health(self) -> dict[str, Any] | None:
        return dict(self._health) if self._health is not None else None

    def _stderr_tail(self) -> str:
        with self._stderr_lock:
            payload = b"".join(self._stderr_chunks)
        return payload[-STDERR_TAIL_BYTES:].decode("utf-8", errors="replace")

    def _drain_stderr(
        self, process: subprocess.Popen[bytes]
    ) -> None:
        stream = process.stderr
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(4_096)
                if not chunk:
                    return
                with self._stderr_lock:
                    self._stderr_chunks.append(chunk)
                    self._stderr_size += len(chunk)
                    while (
                        self._stderr_chunks
                        and self._stderr_size > STDERR_TAIL_BYTES
                    ):
                        removed = self._stderr_chunks.popleft()
                        self._stderr_size -= len(removed)
        except (OSError, ValueError):
            return

    def _read_stdout(
        self,
        process: subprocess.Popen[bytes],
        responses: queue.Queue[bytes | BaseException | None],
        stop_event: threading.Event,
    ) -> None:
        def deliver(item: bytes | BaseException | None) -> bool:
            while not stop_event.is_set():
                try:
                    responses.put(item, timeout=0.1)
                    return True
                except queue.Full:
                    continue
            return False

        stream = process.stdout
        if stream is None:
            deliver(
                NativeComputerHelperProtocolError(
                    "Native helper did not expose stdout."
                )
            )
            return
        try:
            while True:
                line = stream.readline(self.max_message_bytes + 1)
                if not line:
                    deliver(None)
                    return
                if len(line) > self.max_message_bytes:
                    deliver(
                        NativeComputerHelperProtocolError(
                            "Native helper response exceeded the message-size cap."
                        )
                    )
                    return
                if not line.endswith(b"\n"):
                    deliver(
                        NativeComputerHelperProtocolError(
                            "Native helper emitted an unterminated response."
                        )
                    )
                    return
                if not deliver(line):
                    return
        except (OSError, ValueError) as exc:
            deliver(
                NativeComputerHelperProtocolError(
                    f"Native helper stdout failed: {exc}"
                )
            )

    def _start_locked(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        if self._process is not None:
            self._stop_locked()
        if self.executable is None:
            raise NativeComputerHelperError(
                "FridayComputerHelper is not built. Run its Swift build or set "
                "FRIDAY_COMPUTER_HELPER_PATH. Development .build binaries are "
                f"disabled unless {DEV_BINARY_ENV_FLAG}=1."
            )
        if self._require_signature:
            self._verify_executable_signature(self.executable)
        self._stdout_queue = queue.Queue(maxsize=1)
        self._reader_stop = threading.Event()
        self._stderr_chunks.clear()
        self._stderr_size = 0
        self._health = None
        process = subprocess.Popen(
            [str(self.executable)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=_minimal_environment(),
            close_fds=True,
        )
        self._process = process
        self._stdout_thread = threading.Thread(
            target=self._read_stdout,
            args=(process, self._stdout_queue, self._reader_stop),
            name="friday-helper-stdout",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(process,),
            name="friday-helper-stderr",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()
        try:
            health = self._call_locked("health", {}, ensure_started=False)
            if health.get("service") != EXPECTED_SERVICE:
                raise NativeComputerHelperProtocolError(
                    "Native helper health check returned an unexpected service."
                )
            if health.get("protocolVersion") != PROTOCOL_VERSION:
                raise NativeComputerHelperProtocolError(
                    "Native helper protocol version mismatch: "
                    f"expected {PROTOCOL_VERSION}, got "
                    f"{health.get('protocolVersion')!r}."
                )
            if health.get("transport") != "parent-process stdio":
                raise NativeComputerHelperProtocolError(
                    "Native helper health check returned an unexpected transport."
                )
            self._health = health
        except BaseException:
            self._stop_locked()
            raise

    @staticmethod
    def _codesign_metadata(path: Path) -> str:
        result = subprocess.run(
            ["/usr/bin/codesign", "-dv", "--verbose=4", str(path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            env=_minimal_environment(),
        )
        if result.returncode != 0:
            raise NativeComputerHelperError(
                "FridayComputerHelper does not have a valid code signature."
            )
        return (result.stdout or "") + "\n" + (result.stderr or "")

    def _verify_executable_signature(self, path: Path) -> None:
        verify = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", "--verbose=2", str(path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            env=_minimal_environment(),
        )
        if verify.returncode != 0:
            raise NativeComputerHelperError(
                "FridayComputerHelper signature verification failed."
            )
        metadata = self._codesign_metadata(path)
        if f"Identifier={EXPECTED_BUNDLE_ID}" not in metadata:
            raise NativeComputerHelperError(
                "FridayComputerHelper bundle identity is not trusted."
            )
        expected_team = os.environ.get("FRIDAY_EXPECTED_TEAM_ID", "").strip()
        if getattr(sys, "frozen", False) and not expected_team:
            host_metadata = self._codesign_metadata(Path(sys.executable))
            for line in host_metadata.splitlines():
                if line.startswith("TeamIdentifier="):
                    expected_team = line.split("=", 1)[1].strip()
                    break
        if expected_team and f"TeamIdentifier={expected_team}" not in metadata:
            raise NativeComputerHelperError(
                "FridayComputerHelper Team ID does not match the trusted host."
            )

    def start(self) -> None:
        with self._lock:
            self._start_locked()

    def call(
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        with self._lock:
            return self._call_locked(method, params or {})

    def _call_locked(
        self,
        method: str,
        params: dict[str, Any],
        *,
        ensure_started: bool = True,
    ) -> dict[str, Any]:
        if ensure_started:
            self._start_locked()
        process = self._process
        if process is None or process.stdin is None:
            raise NativeComputerHelperError(
                "Native helper did not expose its IPC pipes."
            )
        request_id = uuid.uuid4().hex
        request = (
            json.dumps(
                {"id": request_id, "method": method, "params": params},
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            + b"\n"
        )
        if len(request) > self.max_message_bytes:
            raise NativeComputerHelperProtocolError(
                "Native helper request exceeded the message-size cap."
            )
        try:
            process.stdin.write(request)
            process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            stderr = self._stderr_tail()
            self._stop_locked()
            raise NativeComputerHelperError(
                "Native helper pipe closed while sending a request"
                + (f": {stderr}" if stderr else ".")
            ) from exc
        try:
            item = self._stdout_queue.get(timeout=self.response_timeout)
        except queue.Empty as exc:
            stderr = self._stderr_tail()
            self._stop_locked()
            raise NativeComputerHelperTimeout(
                f"Native helper timed out after {self.response_timeout:.2f}s "
                f"while handling {method!r}"
                + (f": {stderr}" if stderr else ".")
            ) from exc
        if item is None:
            return_code = process.poll()
            stderr = self._stderr_tail()
            self._stop_locked()
            raise NativeComputerHelperError(
                "Native helper exited before replying"
                f" (exit={return_code})"
                + (f": {stderr}" if stderr else ".")
            )
        if isinstance(item, BaseException):
            self._stop_locked()
            raise item
        try:
            response = json.loads(item.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._stop_locked()
            raise NativeComputerHelperProtocolError(
                "Native helper returned invalid JSON."
            ) from exc
        if not isinstance(response, dict):
            self._stop_locked()
            raise NativeComputerHelperProtocolError(
                "Native helper response was not an object."
            )
        if response.get("id") != request_id:
            self._stop_locked()
            raise NativeComputerHelperProtocolError(
                "Native helper response ID did not match request."
            )
        if not response.get("ok"):
            raise NativeComputerHelperError(
                str(response.get("error") or "Native helper failed.")
            )
        result = response.get("result")
        return result if isinstance(result, dict) else {"value": result}

    def _stop_locked(self) -> None:
        process = self._process
        self._process = None
        self._health = None
        self._reader_stop.set()
        if process is None:
            return
        if process.stdin is not None:
            try:
                process.stdin.close()
            except OSError:
                pass
        if process.poll() is None:
            try:
                process.wait(timeout=self.shutdown_timeout)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=self.shutdown_timeout)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=self.shutdown_timeout)
                    except subprocess.TimeoutExpired:
                        pass
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        for thread in (self._stdout_thread, self._stderr_thread):
            if (
                thread is not None
                and thread is not threading.current_thread()
                and thread.is_alive()
            ):
                thread.join(timeout=self.shutdown_timeout)
        self._stdout_thread = None
        self._stderr_thread = None

    def close(self) -> None:
        with self._lock:
            self._stop_locked()

    def __enter__(self) -> "NativeComputerHelper":
        self.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


__all__ = [
    "NativeComputerHelper",
    "NativeComputerHelperError",
    "NativeComputerHelperProtocolError",
    "NativeComputerHelperTimeout",
]
