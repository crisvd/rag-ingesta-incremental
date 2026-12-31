"""The sync engine.

Two phases, both restartable:
  A. apply_changes   documents table <- changes (one transaction; deletes purge chunks immediately)
  B. reconcile       index generation <- documents table:
       1. plan   which live documents have chunks at a stale version, what chunks they need
       2. stage  embed ONLY the chunk hashes the generation does not have yet; commit per batch
       3. swap   replace the documents' chunk lists in ONE transaction, then garbage-collect
Because B is derived from state (documents vs. index) and not from "what changed", a crash
anywhere leaves a consistent index and re-running converges; staged embeddings are reused.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from .chunking import CHUNKER, chunk_hash, chunks_of, content_hash, normalize
from .embedders import Embedder, get_embedder, pack
from .faults import Faults
from .sources import Change, folder_snapshot, parse_feed
from .store import Store, now

DEFAULT_EMBEDDER = "hash-v1"


# ---------------------------------------------------------------- phase A
def apply_changes(store: Store, changes: list[Change], faults: Faults, meta: dict | None = None) -> Counter:
    st: Counter = Counter()
    with store.txn() as c:
        for ch in changes:
            row = c.execute("SELECT * FROM docs WHERE doc_id=?", (ch.id,)).fetchone()
            if row and ch.lsn <= row["last_lsn"]:
                st["events_stale"] += 1  # replayed, duplicate or out of order: never goes backwards
                continue
            if ch.op == "delete":
                if row is None:
                    c.execute("INSERT INTO docs VALUES(?,?,?,?,?,?,?,?,?)",
                              (ch.id, ch.source, 1, "", "", "", 1, ch.lsn, ch.ts))
                    c.execute("INSERT INTO doc_versions VALUES(?,?,?,?,?,?)", (ch.id, 1, "", "delete", ch.lsn, ch.ts))
                    st["delete_unknown"] += 1  # a tombstone, so an older upsert arriving late cannot resurrect it
                elif row["deleted"]:
                    c.execute("UPDATE docs SET last_lsn=?, updated_ts=? WHERE doc_id=?", (ch.lsn, ch.ts, ch.id))
                    st["delete_noop"] += 1
                else:
                    v = row["version"] + 1
                    c.execute("UPDATE docs SET version=?, content_hash='', text='', acl='', deleted=1, "
                              "last_lsn=?, updated_ts=? WHERE doc_id=?", (v, ch.lsn, ch.ts, ch.id))
                    c.execute("DELETE FROM doc_chunks WHERE doc_id=?", (ch.id,))  # every generation
                    c.execute("INSERT OR REPLACE INTO doc_versions VALUES(?,?,?,?,?,?)", (ch.id, v, "", "delete", ch.lsn, ch.ts))
                    st["docs_deleted"] += 1
                continue
            text = normalize(ch.text)
            h = content_hash(text)
            acl = ",".join(sorted({a.strip() for a in ch.acl if a.strip()}))
            if row and not row["deleted"] and row["content_hash"] == h and row["acl"] == acl:
                st["docs_unchanged"] += 1
                if ch.source == "feed":
                    c.execute("UPDATE docs SET last_lsn=? WHERE doc_id=?", (ch.lsn, ch.id))
                continue
            if row is None:
                v, kind = 1, "docs_new"
            else:
                v = row["version"] + 1
                kind = ("docs_revived" if row["deleted"]
                        else "docs_acl_only" if row["content_hash"] == h else "docs_updated")
            c.execute(
                "INSERT INTO docs VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(doc_id) DO UPDATE SET source=excluded.source, "
                "version=excluded.version, content_hash=excluded.content_hash, text=excluded.text, acl=excluded.acl, "
                "deleted=0, last_lsn=excluded.last_lsn, updated_ts=excluded.updated_ts",
                (ch.id, ch.source, v, h, text, acl, 0, ch.lsn, ch.ts))
            c.execute("INSERT OR REPLACE INTO doc_versions VALUES(?,?,?,?,?,?)", (ch.id, v, h, "upsert", ch.lsn, ch.ts))
            st[kind] += 1
        # chunk text of deleted/replaced content is not kept (embeddings are collected in phase B, so a rename can reuse them)
        c.execute("DELETE FROM chunks WHERE chash NOT IN (SELECT chash FROM doc_chunks)")
        for k, val in (meta or {}).items():
            c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(val)))
    faults.hit("after_docs_commit")
    return st


# ---------------------------------------------------------------- phase B
def reconcile(store: Store, gen: int, embedder: Embedder, faults: Faults, batch: int = 32) -> Counter:
    c = store.conn
    st: Counter = Counter()
    live = c.execute("SELECT doc_id, version, text FROM docs WHERE deleted=0").fetchall()
    have_ver = {r[0]: (r[1], r[2]) for r in
                c.execute("SELECT doc_id, MIN(version), MAX(version) FROM doc_chunks WHERE gen=? GROUP BY doc_id", (gen,))}
    plan: dict[str, tuple[int, list[tuple[str, str]]]] = {}
    needed: dict[str, str] = {}
    for d in live:
        hv = have_ver.get(d["doc_id"])
        if hv and hv[0] == hv[1] == d["version"]:
            continue
        ch = chunks_of(d["text"])
        plan[d["doc_id"]] = (d["version"], ch)
        for h, t in ch:
            needed[h] = t
    live_ids = {d["doc_id"] for d in live}
    stale = [i for i in have_ver if i not in live_ids]
    have = {r[0] for r in c.execute("SELECT chash FROM embeddings WHERE gen=?", (gen,))}
    todo = sorted(h for h in needed if h not in have)
    st["docs_replanned"] = len(plan)
    st["plan_chunks"] = sum(len(v[1]) for v in plan.values())
    st["embedded"] = len(todo)
    st["reused"] = st["plan_chunks"] - len(todo)
    st["embed_chars"] = sum(len(needed[h]) for h in todo)

    for i in range(0, len(todo), batch):          # STAGE: committed per batch, harmless if we die here
        part = todo[i:i + batch]
        vecs = embedder.embed([needed[h] for h in part])
        with store.txn() as cx:
            cx.executemany("INSERT OR REPLACE INTO embeddings VALUES(?,?,?)",
                           [(gen, h, pack(v)) for h, v in zip(part, vecs)])
        faults.hit("mid_embed")

    with store.txn() as cx:                        # SWAP: all-or-nothing
        n = 0
        half = max(1, len(plan) // 2)
        for doc_id, (ver, ch) in plan.items():
            cx.execute("DELETE FROM doc_chunks WHERE gen=? AND doc_id=?", (gen, doc_id))
            cx.executemany("INSERT INTO doc_chunks VALUES(?,?,?,?,?)",
                           [(gen, doc_id, pos, h, ver) for pos, (h, _) in enumerate(ch)])
            cx.executemany("INSERT OR IGNORE INTO chunks VALUES(?,?)", ch)
            n += 1
            if n == half:
                faults.hit("mid_apply")
        cx.executemany("DELETE FROM doc_chunks WHERE gen=? AND doc_id=?", [(gen, i) for i in stale])
        faults.hit("before_apply_commit")
        # retired generations too: nothing else would ever collect the vectors of a document deleted since they retired
        cx.execute("DELETE FROM embeddings WHERE (gen=? OR gen IN (SELECT id FROM generations WHERE status='retired')) "
                   "AND NOT EXISTS (SELECT 1 FROM doc_chunks dc WHERE dc.gen=embeddings.gen AND dc.chash=embeddings.chash)", (gen,))
        cx.execute("DELETE FROM chunks WHERE chash NOT IN (SELECT chash FROM doc_chunks)")
        # an unfinished build has no chunk lists yet: there, a vector goes when its text is gone everywhere
        cx.execute("DELETE FROM embeddings WHERE gen IN (SELECT id FROM generations WHERE status='building') AND gen<>? "
                   "AND chash NOT IN (SELECT chash FROM chunks)", (gen,))
    return st


# ---------------------------------------------------------------- generations
def ensure_active(store: Store, embedder_id: str | None) -> int:
    g = store.active_gen()
    if g is None:
        get_embedder(embedder_id or DEFAULT_EMBEDDER)  # validates
        with store.txn() as c:
            cur = c.execute("INSERT INTO generations(embedder_id, chunker, status, created) VALUES(?,?,?,?)",
                            (embedder_id or DEFAULT_EMBEDDER, CHUNKER, "active", now()))
        return cur.lastrowid
    if embedder_id and embedder_id != g["embedder_id"]:
        raise ValueError(f"index uses {g['embedder_id']}, not {embedder_id}: changing the embedding model is a "
                         f"controlled operation, use `rebuild --embedder {embedder_id}`")
    if g["chunker"] != CHUNKER:
        raise ValueError(f"index was built with chunker {g['chunker']}, code has {CHUNKER}: run `rebuild`")
    return g["id"]


def _finish(store: Store, kind: str, gen: int, stats: Counter, embedder: Embedder) -> dict:
    out = dict(stats)
    out["embed_calls"] = embedder.calls
    out["embed_chars_total"] = embedder.chars
    out["embedder"] = embedder.id
    with store.txn():
        store.log(kind, gen, out)
    return out


def sync_changes(store: Store, changes: list[Change], *, kind: str, embedder_id: str | None = None,
                 faults: Faults | None = None, meta: dict | None = None, embedder: Embedder | None = None) -> dict:
    faults = faults or Faults()
    gen = ensure_active(store, embedder_id)
    emb = embedder or get_embedder(store.gen(gen)["embedder_id"])
    st = apply_changes(store, changes, faults, meta)
    st.update(reconcile(store, gen, emb, faults))
    return _finish(store, kind, gen, st, emb)


def sync_folder(store: Store, root: str | Path, **kw) -> dict:
    snap = folder_snapshot(root)
    seq = int(store.get_meta("folder_seq", "0")) + 1
    ts = now()
    changes = [Change("upsert", i, seq, ts, "folder", text, acl) for i, (text, acl) in snap.items()]
    known = store.conn.execute("SELECT doc_id FROM docs WHERE source='folder' AND deleted=0").fetchall()
    changes += [Change("delete", r[0], seq, ts, "folder") for r in known if r[0] not in snap]
    return sync_changes(store, changes, kind="folder", meta={"folder_seq": seq}, **kw)


def sync_feed(store: Store, path: str | Path, **kw) -> dict:
    changes, rejects = parse_feed(path)
    out = sync_changes(store, changes, kind="feed", **kw)
    out["rejected_events"] = [{"line": n, "reason": r} for n, r in rejects]
    return out


def rebuild(store: Store, embedder_id: str | None = None, faults: Faults | None = None) -> dict:
    """Blue/green: build a NEW generation next to the serving one, check it, switch atomically."""
    from .verify import check_generation
    faults = faults or Faults()
    cur = store.active_gen()
    target_id = embedder_id or (cur["embedder_id"] if cur else DEFAULT_EMBEDDER)
    emb = get_embedder(target_id)
    b = store.conn.execute("SELECT id FROM generations WHERE status='building' AND embedder_id=? AND chunker=?",
                           (target_id, CHUNKER)).fetchone()
    if b:
        gen = b[0]   # resume a build that was interrupted
    else:
        with store.txn() as c:
            gen = c.execute("INSERT INTO generations(embedder_id, chunker, status, created) VALUES(?,?,?,?)",
                            (target_id, CHUNKER, "building", now())).lastrowid
    st = reconcile(store, gen, emb, faults)
    faults.hit("before_switch")
    errors = [i for i in check_generation(store, gen) if i["level"] == "error"]
    if errors:
        raise RuntimeError(f"new generation {gen} failed verification, NOT switched: {errors[0]['msg']}")
    _switch(store, gen)
    return _finish(store, "rebuild", gen, st, emb)


def rollback(store: Store, faults: Faults | None = None) -> dict:
    """Go back to the previous generation. It is first caught up (with ITS OWN embedder) so it
    does not serve stale or deleted content, then switched atomically."""
    from .verify import check_generation
    faults = faults or Faults()
    r = store.conn.execute("SELECT * FROM generations WHERE status='retired' ORDER BY id DESC").fetchone()
    if r is None:
        raise ValueError("nothing to roll back to: there is no retired generation")
    emb = get_embedder(r["embedder_id"])
    st = reconcile(store, r["id"], emb, faults)
    errors = [i for i in check_generation(store, r["id"]) if i["level"] == "error"]
    if errors:
        raise RuntimeError(f"generation {r['id']} failed verification, NOT switched: {errors[0]['msg']}")
    _switch(store, r["id"])
    return _finish(store, "rollback", r["id"], st, emb)


def _switch(store: Store, gen: int) -> None:
    """Serve `gen`. Of the others only the one that was serving until now is kept (the rollback target); older ones and
    builds that were interrupted and never resumed are deleted."""
    prev = store.active_gen()
    keep = prev["id"] if prev else None
    with store.txn() as c:
        c.execute("UPDATE generations SET status='retired' WHERE status='active'")
        c.execute("UPDATE generations SET status='active' WHERE id=?", (gen,))
        for (old,) in c.execute("SELECT id FROM generations WHERE id<>? AND id IS NOT ?", (gen, keep)).fetchall():
            c.execute("DELETE FROM doc_chunks WHERE gen=?", (old,))
            c.execute("DELETE FROM embeddings WHERE gen=?", (old,))
            c.execute("DELETE FROM generations WHERE id=?", (old,))
        c.execute("DELETE FROM chunks WHERE chash NOT IN (SELECT chash FROM doc_chunks)")
    store._vec.clear()


__all__ = ["sync_folder", "sync_feed", "sync_changes", "rebuild", "rollback", "reconcile", "apply_changes",
           "ensure_active", "chunk_hash"]
