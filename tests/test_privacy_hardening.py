from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from friday.core.audio_manager import (
    AudioManager,
    CHANNELS,
    CHUNK_SAMPLES,
    _resample_pcm16,
)
from friday.core.context_service import ContextService
from friday.core.memory_store import MemoryStore
from friday.core.memory_types import MemoryKind, MemoryRecord
from friday.core.privacy import redact_text, sanitize_provider_url, sensitivity
from friday.core.settings import Settings, SettingsStore


class PrivacyHardeningTests(unittest.TestCase):
    def test_provider_url_keeps_only_safe_origin_and_path(self) -> None:
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturevalue"
        clean = sanitize_provider_url(
            f"https://alice:password@example.com/oauth/callback/{jwt}"
            "?code=oauth-secret&state=private#fragment"
        )
        self.assertEqual(clean, "https://example.com/oauth/callback")
        self.assertNotIn("alice", clean)
        self.assertNotIn("oauth-secret", clean)
        self.assertEqual(
            sanitize_provider_url("javascript:alert(1)"),
            "",
        )

    def test_embedded_credentials_keys_and_jwts_are_redacted(self) -> None:
        private_key = (
            "-----BEGIN PRIVATE KEY-----\nraw-private-material\n"
            "-----END PRIVATE KEY-----"
        )
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturevalue"
        raw = (
            '{"client_secret": "inside-json"} '
            "--password command-secret "
            "https://user:url-secret@example.com/private?access_token=query-secret "
            "postgres://dbuser:database-secret@localhost/app "
            f"{jwt}\n{private_key}"
        )
        clean = redact_text(raw)
        for secret in (
            "inside-json",
            "command-secret",
            "url-secret",
            "query-secret",
            "database-secret",
            "signaturevalue",
            "raw-private-material",
        ):
            self.assertNotIn(secret, clean)
        self.assertIn("https://example.com/private", clean)
        self.assertEqual(sensitivity(jwt), "secret")
        self.assertEqual(sensitivity(private_key), "secret")

    def test_context_snapshot_sanitizes_browser_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "memory.sqlite3", key=b"u" * 32)
            service = ContextService(store)
            with (
                patch(
                    "friday.core.context_service.browser.get_current_tab",
                    return_value=(
                        "Safari current tab: "
                        "https://user:pass@example.com/account?token=raw#fragment"
                    ),
                ),
                patch(
                    "friday.core.context_service.apps.get_frontmost_app",
                    return_value="Safari",
                ),
                patch(
                    "friday.core.context_service.runtime_context.build_runtime_context",
                    return_value={},
                ),
                patch(
                    "friday.core.context_service.EXECUTION_STORE.active_run",
                    return_value=None,
                ),
            ):
                snapshot = service.snapshot()
            self.assertEqual(snapshot.current_tab, "https://example.com/account")
            store.close()


class AudioSchedulingTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_48khz_audio_is_resampled_to_realtime_24khz(self) -> None:
        source = np.arange(2048, dtype=np.int16).reshape(-1, 1)
        rendered = _resample_pcm16(source, 48_000, 24_000)
        self.assertEqual(rendered.shape, (1024, 1))
        self.assertEqual(int(rendered[10, 0]), int(source[20, 0]))

    async def test_capture_callbacks_are_bounded_and_drainable(self) -> None:
        streams: list[object] = []

        class FakeInputStream:
            def __init__(self, **kwargs: object) -> None:
                self.callback = kwargs["callback"]
                self.started = False
                self.stopped = False
                self.closed = False
                streams.append(self)

            def start(self) -> None:
                self.started = True

            def stop(self) -> None:
                self.stopped = True

            def close(self) -> None:
                self.closed = True

        gate = asyncio.Event()
        delivered: list[str] = []

        async def receive(chunk: str) -> None:
            delivered.append(chunk)
            await gate.wait()

        manager = AudioManager(max_pending_capture_callbacks=2)
        with patch("friday.core.audio_manager.sd.InputStream", FakeInputStream):
            manager.start_capture(receive)
            stream = streams[0]
            data = np.zeros((CHUNK_SAMPLES, CHANNELS), dtype=np.int16)
            for _ in range(10):
                stream.callback(data, CHUNK_SAMPLES, None, None)
            self.assertEqual(manager.pending_capture_count, 2)
            for _ in range(10):
                await asyncio.sleep(0)
                if len(delivered) == 2:
                    break
            self.assertEqual(len(delivered), 2)
            gate.set()
            self.assertTrue(await manager.drain_capture_callbacks(timeout=1.0))
            self.assertEqual(manager.pending_callback_count, 0)
            manager.stop_capture()
            self.assertTrue(stream.stopped)
            self.assertTrue(stream.closed)

    async def test_stop_cancels_pending_callbacks_without_audio_hardware(self) -> None:
        streams: list[object] = []

        class FakeInputStream:
            def __init__(self, **kwargs: object) -> None:
                self.callback = kwargs["callback"]
                self.stopped = False
                self.closed = False
                streams.append(self)

            def start(self) -> None:
                pass

            def stop(self) -> None:
                self.stopped = True

            def close(self) -> None:
                self.closed = True

        never = asyncio.Event()

        async def receive(_chunk: str) -> None:
            await never.wait()

        manager = AudioManager(max_pending_capture_callbacks=1)
        with patch("friday.core.audio_manager.sd.InputStream", FakeInputStream):
            manager.start_capture(receive)
            data = np.zeros((CHUNK_SAMPLES, CHANNELS), dtype=np.int16)
            streams[0].callback(data, CHUNK_SAMPLES, None, None)
            await asyncio.sleep(0)
            manager.stop_capture()
            self.assertTrue(await manager.drain_capture_callbacks(timeout=1.0))
            await asyncio.sleep(0)
        self.assertEqual(manager.pending_capture_count, 0)
        self.assertTrue(streams[0].stopped)
        self.assertTrue(streams[0].closed)


class MemoryPrivacyTests(unittest.TestCase):
    @staticmethod
    def _policy(**overrides: object) -> SimpleNamespace:
        values = {
            "memory_enabled": True,
            "memory_auto_retrieve": True,
            "memory_inject_personal": False,
            "memory_capture_summaries": True,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_secret_sensitivity_wins_and_redacted_data_is_stored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "memory.sqlite3", key=b"m" * 32)
            jwt = (
                "eyJhbGciOiJIUzI1NiJ9."
                "eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturevalue"
            )
            record = store.put(
                MemoryRecord.create(
                    MemoryKind.FACT,
                    f"Login proof {jwt}",
                    entities=(f"credential={jwt}",),
                )
            )
            self.assertEqual(record.sensitivity, "secret")
            self.assertNotIn("signaturevalue", record.summary)
            self.assertNotIn("signaturevalue", record.entities[0])
            declared = store.put(
                MemoryRecord.create(
                    MemoryKind.FACT,
                    "Opaque private fact",
                    sensitivity="secret",
                )
            )
            self.assertEqual(declared.sensitivity, "secret")
            store.close()

    def test_automatic_capture_honors_summary_setting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "memory.sqlite3", key=b"c" * 32)
            record = MemoryRecord.create(
                MemoryKind.EPISODE,
                "Execution summary",
                provenance="execution:run-1",
            )
            with patch(
                "friday.core.settings.get",
                return_value=self._policy(memory_capture_summaries=False),
            ):
                store.put(record)
            self.assertIsNone(store.get(record.memory_id))
            with patch(
                "friday.core.settings.get",
                return_value=self._policy(memory_capture_summaries=True),
            ):
                store.put(record)
            self.assertIsNotNone(store.get(record.memory_id))
            store.close()

    def test_hot_and_automatic_retrieval_are_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "memory.sqlite3", key=b"r" * 32)
            for summary, declared in (
                ("Normal music preference", "normal"),
                ("Personal music preference", "personal"),
                ("Secret music preference", "secret"),
            ):
                store.put(
                    MemoryRecord.create(
                        MemoryKind.PREFERENCE,
                        summary,
                        sensitivity=declared,
                        pinned=True,
                    )
                )
            service = ContextService(store)

            with patch(
                "friday.core.settings.get",
                return_value=self._policy(memory_enabled=False),
            ):
                self.assertEqual(service.hot_memory_block(), "")
                self.assertEqual(service.retrieve("music", automatic=True), [])
            with patch(
                "friday.core.settings.get",
                return_value=self._policy(memory_auto_retrieve=False),
            ):
                self.assertEqual(service.hot_memory_block(), "")
                self.assertEqual(service.retrieve("music", automatic=True), [])
            with patch(
                "friday.core.settings.get",
                return_value=self._policy(memory_inject_personal=False),
            ):
                block = service.hot_memory_block()
                self.assertIn("Normal music preference", block)
                self.assertNotIn("Personal music preference", block)
                self.assertNotIn("Secret music preference", block)
            with patch(
                "friday.core.settings.get",
                return_value=self._policy(memory_inject_personal=True),
            ):
                block = service.hot_memory_block()
                self.assertIn("Personal music preference", block)
                self.assertNotIn("Secret music preference", block)
            store.close()


class SettingsHardeningTests(unittest.TestCase):
    def test_production_defaults_are_privacy_preserving(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            configured = Settings()
        self.assertEqual(configured.computer_use_mode, "foreground")
        self.assertFalse(configured.memory_enabled)
        self.assertFalse(configured.memory_auto_retrieve)
        self.assertFalse(configured.auto_approve_actions)

    def test_dangerous_values_are_rejected_atomically(self) -> None:
        direct = Settings(
            computer_use_mode="unrestricted",
            computer_use_max_steps=10_000_000,
            auto_approve_actions="yes",  # type: ignore[arg-type]
        )
        self.assertEqual(direct.computer_use_mode, "foreground")
        self.assertEqual(direct.computer_use_max_steps, 20)
        self.assertFalse(direct.auto_approve_actions)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {}, clear=True
        ):
            store = SettingsStore(Path(tmp) / "settings.json")
            original_steps = store.settings.computer_use_max_steps
            with self.assertRaises(ValueError):
                store.update(
                    {
                        "computer_use_max_steps": 10_000_000,
                        "memory_enabled": True,
                    }
                )
            self.assertEqual(store.settings.computer_use_max_steps, original_steps)
            self.assertFalse(store.settings.memory_enabled)
            with self.assertRaises(ValueError):
                store.update({"computer_use_mode": "unrestricted"})
            with self.assertRaises(ValueError):
                store.update({"auto_approve_actions": "not-a-boolean"})
            self.assertEqual(
                store.update({"auto_approve_actions": "false"}),
                set(),
            )

    def test_invalid_persisted_values_are_safe_and_not_logged_raw(self) -> None:
        sentinel = "raw-secret-setting-value"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {}, clear=True
        ):
            path = Path(tmp) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "computer_use_mode": sentinel,
                        "computer_use_max_steps": -1,
                    }
                ),
                encoding="utf-8",
            )
            with self.assertLogs("friday.core.settings", level="WARNING") as logs:
                store = SettingsStore(path)
            self.assertEqual(store.settings.computer_use_mode, "foreground")
            self.assertEqual(store.settings.computer_use_max_steps, 20)
            self.assertNotIn(sentinel, "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
