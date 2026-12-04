import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ragsync import synth  # noqa: E402
from ragsync.store import Store  # noqa: E402
from ragsync.sync import sync_folder  # noqa: E402


def small_corpus(n=12, seed=3):
    return synth.generate(n, seed)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.stores = []

    def tearDown(self):
        for s in self.stores:
            try:
                s.close()
            except Exception:
                pass
        self._tmp.cleanup()

    def store(self, name="idx.db"):
        s = Store(self.tmp / name)
        self.stores.append(s)
        return s

    def folder(self, corpus, name="docs"):
        synth.write_folder(self.tmp / name, corpus)
        return self.tmp / name

    def synced(self, corpus=None, name="idx.db"):
        corpus = corpus or small_corpus()
        st = self.store(name)
        stats = sync_folder(st, self.folder(corpus), embedder_id="hash-v1")
        return st, corpus, stats

    def feed(self, events, name="feed.jsonl"):
        p = self.tmp / name
        p.write_text("\n".join(e if isinstance(e, str) else json.dumps(e) for e in events) + "\n", encoding="utf-8")
        return p


def ev_upsert(id_, text, lsn, acl=()):
    return {"op": "upsert", "id": id_, "ts": "2026-01-01T00:00:00Z", "lsn": lsn, "doc": {"text": text, "acl": list(acl)}}


def ev_delete(id_, lsn):
    return {"op": "delete", "id": id_, "ts": "2026-01-01T00:00:00Z", "lsn": lsn}
