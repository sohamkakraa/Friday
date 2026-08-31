from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from friday.core.memory_store import MemoryStore
from friday.core.memory_types import MemoryKind, MemoryRecord


def test_memory_content_and_metadata_are_not_plaintext() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "memory.sqlite3"
        store = MemoryStore(path, key=b"p" * 32)
        record = store.put(
            MemoryRecord.create(
                MemoryKind.ACCOUNT_MAPPING,
                "Use the confidential work account",
                canonical_key="account:confidential-work",
                entities=("Confidential Person", "Internal Project"),
                provenance="explicit-user-private",
            )
        )
        store.close()

        raw = path.read_bytes()
        for value in (
            b"confidential work account",
            b"account:confidential-work",
            b"Confidential Person",
            b"Internal Project",
            b"explicit-user-private",
        ):
            assert value not in raw

        reopened = MemoryStore(path, key=b"p" * 32)
        loaded = reopened.get(record.memory_id)
        assert loaded is not None
        assert loaded.canonical_key == "account:confidential-work"
        assert loaded.entities == ("Confidential Person", "Internal Project")
        matches = reopened.search_rows("confidential project")
        assert matches and matches[0][0].memory_id == record.memory_id
        reopened.close()


def test_existing_database_uses_legacy_key_and_rebinds_new_service() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "memory.sqlite3"
        legacy_key = b"l" * 32
        store = MemoryStore(path, key=legacy_key)
        record = store.put(
            MemoryRecord.create(MemoryKind.FACT, "Legacy encrypted fact")
        )
        store.close()

        rebound: list[tuple[str, bytes]] = []
        with (
            patch(
                "friday.core.memory_store._keychain_candidates",
                return_value=[
                    ("ai.prosus.friday.memory", b"n" * 32),
                    ("com.friday.memory", legacy_key),
                ],
            ),
            patch(
                "friday.core.memory_store._store_keychain_key",
                side_effect=lambda service, key: rebound.append(
                    (service, key)
                ),
            ),
        ):
            reopened = MemoryStore(path)
        loaded = reopened.get(record.memory_id)
        assert loaded is not None
        assert loaded.summary == "Legacy encrypted fact"
        assert rebound == [("ai.prosus.friday.memory", legacy_key)]
        reopened.close()
