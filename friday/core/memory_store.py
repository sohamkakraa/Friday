"""Encrypted local SQLite persistence for Friday memory."""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .memory_types import MemoryKind, MemoryRecord, MemoryStatus
from .privacy import redact_text, sensitivity

DEFAULT_PATH = Path.home() / ".friday" / "memory.sqlite3"
KEYCHAIN_SERVICE = "ai.prosus.friday.memory"
LEGACY_KEYCHAIN_SERVICE = "com.friday.memory"
_SENSITIVITY_RANK = {"normal": 0, "personal": 1, "secret": 2}
_PAYLOAD_V2 = b"F2"


def _read_keychain_key(service: str) -> bytes | None:
    account = getpass.getuser()
    found = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
        capture_output=True, text=True, check=False,
    )
    if found.returncode == 0 and found.stdout.strip():
        try:
            key = base64.b64decode(found.stdout.strip())
            return key if len(key) == 32 else None
        except (ValueError, TypeError):
            return None
    return None


def _store_keychain_key(service: str, key: bytes) -> None:
    account = getpass.getuser()
    encoded = base64.b64encode(key).decode()
    created = subprocess.run(
        ["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", encoded],
        capture_output=True, text=True, check=False,
    )
    if created.returncode != 0:
        raise RuntimeError("Could not store Friday memory key in macOS Keychain.")


def _keychain_candidates() -> list[tuple[str, bytes]]:
    candidates: list[tuple[str, bytes]] = []
    for service in (KEYCHAIN_SERVICE, LEGACY_KEYCHAIN_SERVICE):
        key = _read_keychain_key(service)
        if key is not None and all(existing != key for _, existing in candidates):
            candidates.append((service, key))
    if not candidates:
        key = secrets.token_bytes(32)
        _store_keychain_key(KEYCHAIN_SERVICE, key)
        candidates.append((KEYCHAIN_SERVICE, key))
    return candidates


class MemoryStore:
    def __init__(self, path: Path | str = DEFAULT_PATH, key: bytes | None = None) -> None:
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        self._lock = threading.RLock()
        self._subscribers: list[Callable[[], None]] = []
        if key is not None:
            self._key = key
            if len(self._key) != 32:
                raise ValueError("Memory encryption key must be 32 bytes.")
            self._migrate()
            self._validate_key()
            return

        last_error: Exception | None = None
        for service, candidate in _keychain_candidates():
            self._key = candidate
            try:
                self._migrate()
                self._validate_key()
                if service != KEYCHAIN_SERVICE:
                    _store_keychain_key(KEYCHAIN_SERVICE, candidate)
                return
            except (InvalidTag, UnicodeDecodeError, json.JSONDecodeError) as exc:
                last_error = exc
                continue
        raise RuntimeError(
            "Friday memory could not be decrypted with the available Keychain "
            "keys. The database was preserved."
        ) from last_error

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("PRAGMA foreign_keys=ON")
        self._harden_file_permissions()
        return conn

    def _harden_file_permissions(self) -> None:
        for candidate in (
            self.path,
            self.path.with_name(f"{self.path.name}-wal"),
            self.path.with_name(f"{self.path.name}-shm"),
        ):
            try:
                if candidate.exists():
                    os.chmod(candidate, 0o600)
            except OSError:
                pass

    def _validate_key(self) -> None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM memories LIMIT 1"
            ).fetchone()
        if row is not None:
            self._decrypt_bundle(
                str(row["memory_id"]), bytes(row["payload"]), row
            )

    def _migrate(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    memory_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL, canonical_key TEXT NOT NULL DEFAULT '',
                    payload BLOB NOT NULL, search_text TEXT NOT NULL,
                    entities TEXT NOT NULL DEFAULT '[]', confidence REAL NOT NULL,
                    salience REAL NOT NULL, use_count INTEGER NOT NULL DEFAULT 0,
                    success_count INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0,
                    injectable INTEGER NOT NULL DEFAULT 1, sensitivity TEXT NOT NULL,
                    provenance TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    last_accessed_at REAL NOT NULL DEFAULT 0, expires_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_memory_status_kind ON memories(status, kind);
                CREATE INDEX IF NOT EXISTS idx_memory_expiry ON memories(expires_at);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_canonical_active
                    ON memories(kind, canonical_key) WHERE canonical_key != '' AND status='active';
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                    memory_id UNINDEXED, search_text, entities
                );
                CREATE TABLE IF NOT EXISTS memory_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id TEXT NOT NULL, event_type TEXT NOT NULL,
                    metadata TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL
                );
                """
            )
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version < 2:
                rows = conn.execute("SELECT * FROM memories").fetchall()
                for row in rows:
                    payload = bytes(row["payload"])
                    if payload.startswith(_PAYLOAD_V2):
                        continue
                    summary = self._decrypt(payload)
                    bundle = {
                        "summary": summary,
                        "search_text": row["search_text"],
                        "entities": json.loads(row["entities"] or "[]"),
                        "canonical_key": row["canonical_key"],
                        "provenance": row["provenance"],
                    }
                    memory_id = str(row["memory_id"])
                    canonical_hash = self._blind_index(
                        str(bundle["canonical_key"])
                    )
                    conn.execute(
                        "UPDATE memories SET payload=?, canonical_key=?, "
                        "search_text='', entities='[]', provenance='' "
                        "WHERE memory_id=?",
                        (
                            self._encrypt_bundle(memory_id, bundle),
                            canonical_hash,
                            memory_id,
                        ),
                    )
                    conn.execute(
                        "DELETE FROM memory_fts WHERE memory_id=?",
                        (memory_id,),
                    )
                    tokens = self._search_tokens(
                        str(bundle["search_text"])
                        + " "
                        + " ".join(bundle["entities"])
                    )
                    conn.execute(
                        "INSERT INTO memory_fts(memory_id,search_text,entities) "
                        "VALUES(?,?,?)",
                        (memory_id, " ".join(tokens), ""),
                    )
                conn.execute("PRAGMA user_version=2")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def subscribe(self, callback: Callable[[], None]) -> None:
        self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[], None]) -> None:
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def _notify(self) -> None:
        for callback in list(self._subscribers):
            try:
                callback()
            except Exception:
                pass

    def _encrypt(self, text: str) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(self._key).encrypt(nonce, text.encode(), None)

    def _decrypt(self, payload: bytes) -> str:
        return AESGCM(self._key).decrypt(payload[:12], payload[12:], None).decode()

    def _blind_index(self, value: str) -> str:
        normalized = str(value or "").strip().casefold()
        if not normalized:
            return ""
        return hmac.new(
            self._key,
            normalized.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _search_tokens(self, value: str) -> list[str]:
        words = re.findall(r"[a-z0-9]{2,}", str(value or "").casefold())
        return [self._blind_index(word) for word in dict.fromkeys(words[:512])]

    def _encrypt_bundle(self, memory_id: str, bundle: dict[str, object]) -> bytes:
        nonce = secrets.token_bytes(12)
        plaintext = json.dumps(
            bundle, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        ciphertext = AESGCM(self._key).encrypt(
            nonce, plaintext, memory_id.encode("utf-8")
        )
        return _PAYLOAD_V2 + nonce + ciphertext

    def _decrypt_bundle(
        self, memory_id: str, payload: bytes, row: sqlite3.Row
    ) -> dict[str, object]:
        if payload.startswith(_PAYLOAD_V2):
            plaintext = AESGCM(self._key).decrypt(
                payload[2:14],
                payload[14:],
                memory_id.encode("utf-8"),
            )
            return json.loads(plaintext.decode("utf-8"))
        return {
            "summary": self._decrypt(payload),
            "search_text": row["search_text"],
            "entities": json.loads(row["entities"] or "[]"),
            "canonical_key": row["canonical_key"],
            "provenance": row["provenance"],
        }

    def put(self, record: MemoryRecord) -> MemoryRecord:
        raw_for_sensitivity = "\n".join(
            (record.summary, record.search_text, *record.entities)
        )
        clean_search = redact_text(record.search_text, 4_000)
        clean_summary = redact_text(record.summary)
        clean_entities = tuple(redact_text(entity, 500) for entity in record.entities)
        detected = sensitivity(raw_for_sensitivity)
        normalized_sensitivity = str(record.sensitivity or "").casefold()
        declared = (
            normalized_sensitivity
            if normalized_sensitivity in _SENSITIVITY_RANK
            else "normal"
        )
        final_sensitivity = max(
            (declared, detected), key=_SENSITIVITY_RANK.__getitem__
        )
        record = MemoryRecord(**{
            **record.__dict__,
            "summary": clean_summary,
            "search_text": clean_search,
            "entities": clean_entities,
            "sensitivity": final_sensitivity,
        })
        if record.provenance.startswith("execution:"):
            try:
                from friday.core import settings

                configured = settings.get()
                if (
                    not getattr(configured, "memory_enabled", False)
                    or not getattr(configured, "memory_capture_summaries", False)
                ):
                    return record
            except Exception:
                # Automatic capture is fail-closed; explicit user memories do
                # not use execution provenance and remain available.
                return record

        with self._lock, self._connect() as conn:
            canonical_hash = self._blind_index(record.canonical_key)
            if record.canonical_key:
                conn.execute(
                    "UPDATE memories SET status='superseded', updated_at=? "
                    "WHERE kind=? AND canonical_key=? AND status='active'",
                    (time.time(), record.kind.value, canonical_hash),
                )
            bundle: dict[str, object] = {
                "summary": clean_summary,
                "search_text": clean_search,
                "entities": list(clean_entities),
                "canonical_key": record.canonical_key,
                "provenance": record.provenance,
            }
            conn.execute(
                """INSERT OR REPLACE INTO memories VALUES
                (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.memory_id, record.kind.value, canonical_hash,
                    self._encrypt_bundle(record.memory_id, bundle), "",
                    "[]", record.confidence, record.salience,
                    record.use_count, record.success_count, int(record.pinned),
                    int(record.injectable), record.sensitivity, "",
                    record.status.value, record.created_at, record.updated_at,
                    record.last_accessed_at, record.expires_at,
                ),
            )
            conn.execute("DELETE FROM memory_fts WHERE memory_id=?", (record.memory_id,))
            conn.execute(
                "INSERT INTO memory_fts(memory_id,search_text,entities) VALUES(?,?,?)",
                (
                    record.memory_id,
                    " ".join(
                        self._search_tokens(
                            clean_search + " " + " ".join(clean_entities)
                        )
                    ),
                    "",
                ),
            )
            conn.execute(
                "INSERT INTO memory_events(memory_id,event_type,created_at) VALUES(?,?,?)",
                (record.memory_id, "put", time.time()),
            )
        self._notify()
        return record

    def _row(self, row: sqlite3.Row) -> MemoryRecord:
        memory_id = str(row["memory_id"])
        bundle = self._decrypt_bundle(
            memory_id, bytes(row["payload"]), row
        )
        return MemoryRecord(
            memory_id=memory_id, kind=MemoryKind(row["kind"]),
            summary=str(bundle.get("summary") or ""),
            search_text=str(bundle.get("search_text") or ""),
            canonical_key=str(bundle.get("canonical_key") or ""),
            entities=tuple(bundle.get("entities") or ()),
            confidence=row["confidence"], salience=row["salience"],
            use_count=row["use_count"], success_count=row["success_count"],
            pinned=bool(row["pinned"]), injectable=bool(row["injectable"]),
            sensitivity=row["sensitivity"],
            provenance=str(bundle.get("provenance") or ""),
            status=MemoryStatus(row["status"]), created_at=row["created_at"],
            updated_at=row["updated_at"], last_accessed_at=row["last_accessed_at"],
            expires_at=row["expires_at"],
        )

    def get(self, memory_id: str) -> MemoryRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM memories WHERE memory_id=?", (memory_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, kind: MemoryKind | None = None, include_inactive: bool = False) -> list[MemoryRecord]:
        clauses, args = [], []
        if not include_inactive:
            clauses.append("status='active'")
        if kind:
            clauses.append("kind=?"); args.append(kind.value)
        sql = "SELECT * FROM memories" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        sql += " ORDER BY pinned DESC, updated_at DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [self._row(row) for row in rows]

    def search_rows(self, query: str, limit: int = 20) -> list[tuple[MemoryRecord, float]]:
        tokens = self._search_tokens(redact_text(query))
        if not tokens:
            return [(record, 0.0) for record in self.list()[:limit]]
        match = " OR ".join(f'"{token}"' for token in tokens[:12])
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT m.*, bm25(memory_fts) AS rank FROM memory_fts
                JOIN memories m USING(memory_id)
                WHERE memory_fts MATCH ? AND m.status='active'
                AND (m.expires_at IS NULL OR m.expires_at>?)
                ORDER BY rank LIMIT ?""",
                (match, time.time(), limit),
            ).fetchall()
        return [(self._row(row), float(row["rank"])) for row in rows]

    def mark_used(self, memory_id: str, success: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE memories SET use_count=use_count+1, success_count=success_count+?, "
                "last_accessed_at=?, updated_at=? WHERE memory_id=?",
                (int(success), time.time(), time.time(), memory_id),
            )

    def delete(self, memory_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE memories SET status='deleted', payload=?, search_text='', "
                "entities='[]', canonical_key='', provenance='' WHERE memory_id=?",
                (
                    self._encrypt_bundle(
                        memory_id,
                        {
                            "summary": "[deleted]",
                            "search_text": "",
                            "entities": [],
                            "canonical_key": "",
                            "provenance": "",
                        },
                    ),
                    memory_id,
                ),
            )
            conn.execute("DELETE FROM memory_fts WHERE memory_id=?", (memory_id,))
            conn.execute("INSERT INTO memory_events(memory_id,event_type,created_at) VALUES(?,?,?)",
                         (memory_id, "delete", time.time()))
        self.close()
        self._notify()

    def set_pinned(self, memory_id: str, pinned: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE memories SET pinned=?, updated_at=? WHERE memory_id=?",
                (int(pinned), time.time(), memory_id),
            )
        self._notify()

    def purge_expired(self, now: float | None = None) -> int:
        now = now or time.time()
        with self._lock, self._connect() as conn:
            ids = [row[0] for row in conn.execute(
                "SELECT memory_id FROM memories WHERE status='active' AND pinned=0 "
                "AND expires_at IS NOT NULL AND expires_at<=?", (now,)
            )]
            for memory_id in ids:
                conn.execute("DELETE FROM memory_fts WHERE memory_id=?", (memory_id,))
                conn.execute(
                    "UPDATE memories SET status='deleted', payload=?, search_text='', "
                    "entities='[]', canonical_key='', provenance='' WHERE memory_id=?",
                    (
                        self._encrypt_bundle(
                            memory_id,
                            {
                                "summary": "[expired]",
                                "search_text": "",
                                "entities": [],
                                "canonical_key": "",
                                "provenance": "",
                            },
                        ),
                        memory_id,
                    ),
                )
        self.close()
        if ids:
            self._notify()
        return len(ids)

    def close(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


_STORE: MemoryStore | None = None
_STORE_LOCK = threading.Lock()


def get_store() -> MemoryStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            path = Path(os.environ.get("FRIDAY_MEMORY_PATH") or DEFAULT_PATH)
            _STORE = MemoryStore(path)
        return _STORE


__all__ = ["MemoryStore", "get_store", "DEFAULT_PATH"]
