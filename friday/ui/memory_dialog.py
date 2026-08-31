"""Review, pin, and forget Friday's local encrypted memory."""

from __future__ import annotations

import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from friday.core.memory_store import get_store
from friday.ui import theme


class MemoryDialog(QDialog):
    refresh_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store = get_store()
        self.setWindowTitle("Friday — Local Memory")
        self.resize(620, 560)
        self.setStyleSheet(f"QDialog {{ background: {theme.BG_COLOR}; color: white; }}")
        root = QVBoxLayout(self)
        title = QLabel("Local memory")
        title.setStyleSheet("font-size: 18px; font-weight: 650; color: white;")
        notice = QLabel(
            "Encrypted on this Mac. Only memories selected for a turn are sent to the model."
        )
        notice.setWordWrap(True)
        notice.setStyleSheet("color: rgba(255,255,255,0.52);")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search preferences, routines, mappings, and episodes…")
        self.search.setStyleSheet(
            f"background:{theme.INPUT_BG_COLOR};color:white;padding:7px;border-radius:8px;"
        )
        self.search.textChanged.connect(self._schedule)
        root.addWidget(title); root.addWidget(notice); root.addWidget(self.search)
        self.scroll = QScrollArea(); self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea{border:none;background:transparent;}")
        self.host = QWidget(); self.layout = QVBoxLayout(self.host)
        self.scroll.setWidget(self.host); root.addWidget(self.scroll, 1)
        actions = QHBoxLayout()
        purge = QPushButton("Delete expired")
        clear = QPushButton("Delete all…")
        purge.clicked.connect(self._purge); clear.clicked.connect(self._clear)
        actions.addStretch(1); actions.addWidget(purge); actions.addWidget(clear)
        root.addLayout(actions)
        self.refresh_requested.connect(self._rebuild)
        self._store_callback = self.refresh_requested.emit
        self.store.subscribe(self._store_callback)
        self._timer = QTimer(self); self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._rebuild)
        self._rebuild()

    def _schedule(self) -> None:
        self._timer.start(80)

    def _rebuild(self) -> None:
        while self.layout.count():
            item = self.layout.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        query = self.search.text().strip().casefold()
        records = self.store.list()
        if query:
            records = [
                r for r in records
                if query in r.summary.casefold() or query in r.kind.value
            ]
        for record in records:
            card = QWidget()
            card.setStyleSheet(
                f"background:{theme.INPUT_BG_COLOR};border:1px solid rgba(255,255,255,.08);border-radius:9px;"
            )
            col = QVBoxLayout(card)
            header = QHBoxLayout()
            kind = QLabel(record.kind.value.replace("_", " ").upper())
            kind.setStyleSheet("color:#a78bfa;font-size:10px;font-weight:700;")
            date = QLabel(time.strftime("%Y-%m-%d", time.localtime(record.updated_at)))
            date.setStyleSheet("color:rgba(255,255,255,.38);")
            pin = QPushButton("Unpin" if record.pinned else "Pin")
            delete = QPushButton("Forget")
            pin.clicked.connect(
                lambda _=False, mid=record.memory_id, state=not record.pinned:
                self.store.set_pinned(mid, state)
            )
            delete.clicked.connect(
                lambda _=False, mid=record.memory_id: self.store.delete(mid)
            )
            header.addWidget(kind); header.addWidget(date); header.addStretch(1)
            header.addWidget(pin); header.addWidget(delete)
            body = QLabel(record.summary); body.setWordWrap(True)
            body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            body.setStyleSheet("color:rgba(255,255,255,.88);")
            meta = QLabel(
                f"confidence {record.confidence:.2f} · used {record.use_count} · {record.provenance}"
            )
            meta.setStyleSheet("color:rgba(255,255,255,.38);font-size:10px;")
            col.addLayout(header); col.addWidget(body); col.addWidget(meta)
            self.layout.addWidget(card)
        self.layout.addStretch(1)

    def _purge(self) -> None:
        self.store.purge_expired()

    def _clear(self) -> None:
        if QMessageBox.question(
            self, "Delete all memory?", "Forget every active local memory?"
        ) != QMessageBox.StandardButton.Yes:
            return
        for record in self.store.list():
            self.store.delete(record.memory_id)

    def closeEvent(self, event) -> None:  # noqa: N802
        # MemoryStore subscribers are lightweight; remove this dialog callback
        # explicitly so deleted Qt objects are never signalled.
        try:
            self.store.unsubscribe(self._store_callback)
        except AttributeError:
            pass
        super().closeEvent(event)


__all__ = ["MemoryDialog"]
