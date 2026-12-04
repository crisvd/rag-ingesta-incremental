"""Command line: python -m ragsync sync|status|query|verify|rebuild|rollback|compact|evaluate"""
from __future__ import annotations

import argparse
import json
import sys

from .faults import Faults
from .query import search
from .store import Store
from .sync import rebuild, rollback, sync_feed, sync_folder
from .verify import verify


def _print(obj, as_json: bool) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True) if as_json else obj)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ragsync", description=__doc__)
    ap.add_argument("--db", default="ragsync.db")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="ingest a folder snapshot or a JSONL change feed (incremental)")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--folder")
    g.add_argument("--feed")
    s.add_argument("--embedder", default=None, help="only for the first sync: hash-v1 (default), hash-v2, ollama:<model>")
    sub.add_parser("status")
    q = sub.add_parser("query")
    q.add_argument("text")
    q.add_argument("-k", type=int, default=5)
    q.add_argument("--tenant", default="", help="comma-separated ACL tags the caller holds (none = public only)")
    q.add_argument("--json", action="store_true")
    v = sub.add_parser("verify")
    v.add_argument("--full", action="store_true", help="also rebuild from scratch in memory and compare")
    r = sub.add_parser("rebuild", help="blue/green: build a new generation, check it, switch")
    r.add_argument("--embedder", default=None)
    sub.add_parser("rollback")
    sub.add_parser("compact", help="VACUUM the database file")
    e = sub.add_parser("evaluate")
    e.add_argument("--docs", type=int, default=300)
    e.add_argument("--out", default="reports")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "evaluate":
            from .evaluate import write_reports
            res = write_reports(a.out, a.docs)
            for sc in res["scenarios"]:
                print(f"{sc['name']:<45} incremental {sc['incremental_embeds']:>5}  full {sc['full_rebuild_embeds']:>5}  "
                      f"same index {sc['equivalent_index']}  same top-k {sc['equivalent_topk']}  stale {sc['stale_hits']}")
            return 0
        store = Store(a.db)
        faults = Faults.from_env()
        if a.cmd == "sync":
            res = (sync_folder(store, a.folder, embedder_id=a.embedder, faults=faults) if a.folder
                   else sync_feed(store, a.feed, embedder_id=a.embedder, faults=faults))
            _print(res, True)
            return 1 if res.get("rejected_events") else 0
        if a.cmd == "status":
            c = store.conn
            g = store.active_gen()
            info = {
                "active_generation": dict(g) if g else None,
                "generations": [dict(x) for x in c.execute("SELECT * FROM generations ORDER BY id")],
                "docs_live": c.execute("SELECT COUNT(*) FROM docs WHERE deleted=0").fetchone()[0],
                "docs_deleted_tombstones": c.execute("SELECT COUNT(*) FROM docs WHERE deleted=1").fetchone()[0],
                "chunks_active": c.execute("SELECT COUNT(*) FROM doc_chunks WHERE gen=?", (g["id"] if g else -1,)).fetchone()[0],
                "unique_chunks": c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
                "last_syncs": [dict(x) for x in c.execute("SELECT ts, kind, gen, stats FROM sync_log ORDER BY id DESC LIMIT 3")],
            }
            _print(info, True)
            return 0
        if a.cmd == "query":
            hits = search(store, a.text, a.k, {t.strip() for t in a.tenant.split(",") if t.strip()})
            if a.json:
                _print(hits, True)
            else:
                for h in hits:
                    print(f"{h['score']:.4f}  {h['doc_id']}#{h['pos']}  {h['text'][:100]}")
            return 0
        if a.cmd == "verify":
            res = verify(store, full=a.full)
            _print(res, True)
            return 0 if res["ok"] else 1
        if a.cmd == "rebuild":
            _print(rebuild(store, a.embedder, faults), True)
            return 0
        if a.cmd == "rollback":
            _print(rollback(store, faults), True)
            return 0
        if a.cmd == "compact":
            store.conn.execute("VACUUM")
            print("compacted")
            return 0
    except (ValueError, FileNotFoundError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 2
