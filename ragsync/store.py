"""SQLite store: documents (source of truth copy), generations of the index, chunks, embeddings."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .embedders import unpack

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS generations(
  id INTEGER PRIMARY KEY AUTOINCREMENT, embedder_id TEXT NOT NULL, chunker TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('building','active','retired')), created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS docs(
  doc_id TEXT PRIMARY KEY, source TEXT NOT NULL, version INTEGER NOT NULL, content_hash TEXT NOT NULL,
  text TEXT NOT NULL, acl TEXT NOT NULL, deleted INTEGER NOT NULL, last_lsn INTEGER NOT NULL,
  updated_ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS doc_versions(
  doc_id TEXT NOT NULL, version INTEGER NOT NULL, content_hash TEXT NOT NULL, op TEXT NOT NULL,
  lsn INTEGER NOT NULL, ts TEXT NOT NULL, PRIMARY KEY(doc_id, version));
CREATE TABLE IF NOT EXISTS chunks(chash TEXT PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS doc_chunks(
  gen INTEGER NOT NULL, doc_id TEXT NOT NULL, pos INTEGER NOT NULL, chash TEXT NOT NULL,
  version INTEGER NOT NULL, PRIMARY KEY(gen, doc_id, pos));
CREATE INDEX IF NOT EXISTS ix_dc_chash ON doc_chunks(gen, chash);
CREATE INDEX IF NOT EXISTS ix_dc_doc ON doc_chunks(doc_id);
CREATE TABLE IF NOT EXISTS embeddings(
  gen INTEGER NOT NULL, chash TEXT NOT NULL, vec BLOB NOT NULL, PRIMARY KEY(gen, chash));
CREATE TABLE IF NOT EXISTS sync_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, gen INTEGER, stats TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path=":memory:") -> None:
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        self.conn.row_factory = sqlite3.Row
        # overwrite freed pages, so deleted text does not linger in the file
        self.conn.execute("PRAGMA secure_delete=ON")
        self.conn.executescript(SCHEMA)
        self._vec: dict[tuple[int, str], tuple[float, ...]] = {}

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def txn(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else default

    def active_gen(self):
        return self.conn.execute("SELECT * FROM generations WHERE status='active'").fetchone()

    def gen(self, gen_id: int):
        return self.conn.execute("SELECT * FROM generations WHERE id=?", (gen_id,)).fetchone()

    def vec(self, gen: int, chash: str, blob: bytes) -> tuple[float, ...]:
        k = (gen, chash)
        v = self._vec.get(k)
        if v is None:
            v = self._vec[k] = unpack(blob)
        return v

    def log(self, kind: str, gen: int | None, stats: dict) -> None:
        self.conn.execute(
            "INSERT INTO sync_log(ts, kind, gen, stats) VALUES(?,?,?,?)",
            (now(), kind, gen, json.dumps(stats, sort_keys=True)),
        )
