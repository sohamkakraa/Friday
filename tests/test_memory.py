from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from friday.core.memory_retrieval import render_memory_block, retrieve
from friday.core.memory_store import MemoryStore
from friday.core.memory_types import MemoryKind, MemoryRecord
from friday.core.task_router import user_requested_surface, visual_lane
from friday.core.tool_specs import ExecutionLane, get_tool_spec


class MemoryStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "memory.sqlite3"
        self.store = MemoryStore(self.path, key=b"k" * 32)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_encrypted_restart_persistence_and_search(self) -> None:
        record = self.store.put(
            MemoryRecord.create(
                MemoryKind.PREFERENCE,
                "User prefers Spotify for music",
                canonical_key="preference:music-app",
                entities=("Spotify", "music"),
                pinned=True,
            )
        )
        self.assertNotIn(b"User prefers Spotify", self.path.read_bytes())
        reopened = MemoryStore(self.path, key=b"k" * 32)
        self.assertEqual(reopened.get(record.memory_id).summary, record.summary)
        results = retrieve(reopened, "play music")
        self.assertEqual(results[0].record.memory_id, record.memory_id)
        self.assertIn("Spotify", render_memory_block(results))
        reopened.close()

    def test_canonical_update_supersedes_old_memory(self) -> None:
        first = self.store.put(
            MemoryRecord.create(
                MemoryKind.PREFERENCE,
                "Use Music",
                canonical_key="preference:music-app",
            )
        )
        second = self.store.put(
            MemoryRecord.create(
                MemoryKind.PREFERENCE,
                "Use Spotify",
                canonical_key="preference:music-app",
            )
        )
        active = self.store.list(MemoryKind.PREFERENCE)
        self.assertEqual([item.memory_id for item in active], [second.memory_id])
        self.assertEqual(self.store.get(first.memory_id).status.value, "superseded")

    def test_expiry_does_not_remove_durable_memory(self) -> None:
        episode = self.store.put(
            MemoryRecord.create(
                MemoryKind.EPISODE, "Temporary task", expires_at=time.time() - 1
            )
        )
        durable = self.store.put(
            MemoryRecord.create(MemoryKind.FACT, "Durable fact", pinned=True)
        )
        self.assertEqual(self.store.purge_expired(), 1)
        self.assertEqual(self.store.get(episode.memory_id).status.value, "deleted")
        self.assertEqual(self.store.get(durable.memory_id).status.value, "active")


class RoutingTests(unittest.TestCase):
    def test_surface_intent_and_background_default(self) -> None:
        self.assertTrue(user_requested_surface("open Spotify and play music"))
        self.assertFalse(user_requested_surface("play music"))
        self.assertEqual(
            visual_lane("play music", True), ExecutionLane.TARGETED_BACKGROUND
        )
        self.assertEqual(
            visual_lane("show me Spotify", True), ExecutionLane.SHARED_FOREGROUND
        )
        self.assertEqual(
            get_tool_spec("perform_ui_action").lane,
            ExecutionLane.TARGETED_BACKGROUND,
        )


try:
    from PyQt6.QtWidgets import QApplication
    from friday.ui.memory_dialog import MemoryDialog
    HAS_QT = True
except ModuleNotFoundError:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PyQt6 not installed")
class MemoryDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_dialog_renders_and_forgets_memory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "memory.sqlite3", key=b"m" * 32)
            record = store.put(
                MemoryRecord.create(MemoryKind.PREFERENCE, "Prefers Spotify")
            )
            with patch("friday.ui.memory_dialog.get_store", return_value=store):
                dialog = MemoryDialog()
                dialog.show()
                self.app.processEvents()
                self.assertTrue(dialog.isVisible())
                store.delete(record.memory_id)
                self.app.processEvents()
                self.assertEqual(store.list(), [])
                dialog.close()


if __name__ == "__main__":
    unittest.main()
