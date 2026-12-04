"""Verification. `check_generation` = structural integrity; `verify` adds corpus-level checks and,
with full=True, rebuilds the index from scratch in memory and compares it with the live one."""
from __future__ import annotations

import hashlib

from .chunking import chunk_hash, chunks_of, content_hash
from .embedders import get_embedder
from .faults import Faults
from .store import Store


def _issue(level: str, code: str, msg: str) -> dict:
    return {"level": level, "code": code, "msg": msg}


def check_generation(store: Store, gen: int) -> list[dict]:
    c = store.conn
    out: list[dict] = []
    for d in c.execute("SELECT doc_id, version, text FROM docs WHERE deleted=0"):
        rows = c.execute("SELECT pos, chash, version FROM doc_chunks WHERE gen=? AND doc_id=? ORDER BY pos",
                         (gen, d["doc_id"])).fetchall()
        want = [h for h, _ in chunks_of(d["text"])]
        if [r["chash"] for r in rows] != want or any(r["version"] != d["version"] for r in rows):
            out.append(_issue("error", "doc_not_indexed", f"{d['doc_id']}: generation {gen} does not match the document"))
    dangling = c.execute("SELECT COUNT(*) FROM doc_chunks dc WHERE dc.gen=? AND NOT EXISTS "
                         "(SELECT 1 FROM embeddings e WHERE e.gen=dc.gen AND e.chash=dc.chash)", (gen,)).fetchone()[0]
    if dangling:
        out.append(_issue("error", "missing_embedding", f"{dangling} chunk(s) without an embedding in generation {gen}"))
    return out


def verify(store: Store, full: bool = False, queries: list[str] | None = None, k: int = 5) -> dict:
    c = store.conn
    issues: list[dict] = []
    g = store.active_gen()
    if g is None:
        return {"ok": False, "issues": [_issue("error", "no_active_generation", "no active generation")], "full": None}
    issues += check_generation(store, g["id"])
    for d in c.execute("SELECT doc_id, text, content_hash FROM docs WHERE deleted=0"):
        if content_hash(d["text"]) != d["content_hash"]:
            issues.append(_issue("error", "hash_mismatch", f"{d['doc_id']}: stored text does not match its hash"))
    for d in c.execute("SELECT doc_id, text, acl FROM docs WHERE deleted=1"):
        if d["text"] or d["acl"]:
            issues.append(_issue("error", "tombstone_has_content", f"{d['doc_id']}: deleted but still holds content"))
    n = c.execute("SELECT COUNT(*) FROM doc_chunks dc JOIN docs d ON d.doc_id=dc.doc_id WHERE d.deleted=1").fetchone()[0]
    if n:
        issues.append(_issue("error", "deleted_doc_indexed", f"{n} chunk row(s) of deleted documents"))
    for (ch, txt) in c.execute("SELECT chash, text FROM chunks"):
        if chunk_hash(txt) != ch:
            issues.append(_issue("error", "chunk_hash_mismatch", f"chunk {ch} text does not match its hash"))
    orphan_e = c.execute("SELECT COUNT(*) FROM embeddings e JOIN generations g ON g.id=e.gen WHERE g.status<>'building' "
                         "AND NOT EXISTS (SELECT 1 FROM doc_chunks dc WHERE dc.gen=e.gen AND dc.chash=e.chash)").fetchone()[0]
    if orphan_e:
        issues.append(_issue("warning", "orphan_embeddings", f"{orphan_e} staged embedding(s) not referenced (collected on the next sync)"))
    orphan_c = c.execute("SELECT COUNT(*) FROM chunks WHERE chash NOT IN (SELECT chash FROM doc_chunks)").fetchone()[0]
    if orphan_c:
        issues.append(_issue("warning", "orphan_chunks", f"{orphan_c} chunk text(s) not referenced"))
    res = {"generation": g["id"], "embedder": g["embedder_id"], "full": None}
    if full:
        res["full"] = full_rebuild_compare(store, queries, k)
        if not res["full"]["fingerprint_equal"]:
            issues.append(_issue("error", "not_equivalent", "incremental index differs from a full rebuild"))
        if not res["full"]["topk_equal"]:
            issues.append(_issue("error", "topk_differs", "retrieval differs from a full rebuild"))
    res["issues"] = issues
    res["ok"] = not any(i["level"] == "error" for i in issues)
    return res


def fingerprint(store: Store, gen: int) -> tuple[str, int]:
    rows = store.conn.execute(
        "SELECT dc.doc_id, dc.pos, dc.chash, d.acl, e.vec FROM doc_chunks dc "
        "JOIN docs d ON d.doc_id=dc.doc_id AND d.version=dc.version AND d.deleted=0 "
        "LEFT JOIN embeddings e ON e.gen=dc.gen AND e.chash=dc.chash WHERE dc.gen=? "
        "ORDER BY dc.doc_id, dc.pos", (gen,)).fetchall()
    h = hashlib.sha256()
    for r in rows:
        h.update(repr((r["doc_id"], r["pos"], r["chash"], r["acl"], hashlib.sha256(r["vec"] or b"").hexdigest())).encode())
    return h.hexdigest(), len(rows)


def default_queries(store: Store, n: int = 20) -> list[str]:
    docs = store.conn.execute("SELECT text FROM docs WHERE deleted=0 ORDER BY doc_id").fetchall()
    if not docs:
        return []
    step = max(1, len(docs) // n)
    out = []
    for d in docs[::step][:n]:
        ch = chunks_of(d["text"])
        if ch:
            out.append(ch[min(1, len(ch) - 1)][1][:120])
    return out


def full_rebuild_compare(store: Store, queries: list[str] | None = None, k: int = 5) -> dict:
    """Rebuild the same documents from scratch in a fresh in-memory store and compare."""
    from .query import search
    from .sync import ensure_active, reconcile
    g = store.active_gen()
    fresh = Store(":memory:")
    try:
        with fresh.txn() as c:
            for d in store.conn.execute("SELECT * FROM docs WHERE deleted=0"):
                c.execute("INSERT INTO docs VALUES(?,?,?,?,?,?,?,?,?)",
                          (d["doc_id"], d["source"], 1, d["content_hash"], d["text"], d["acl"], 0, 0, d["updated_ts"]))
        gid = ensure_active(fresh, g["embedder_id"])
        emb = get_embedder(g["embedder_id"])
        reconcile(fresh, gid, emb, Faults())
        fa, na = fingerprint(store, g["id"])
        fb, nb = fingerprint(fresh, gid)
        qs = queries if queries is not None else default_queries(store)
        tags = sorted({t for r in store.conn.execute("SELECT acl FROM docs WHERE deleted=0") for t in r[0].split(",") if t})
        tenants = [set(), set(tags)]
        same = True
        for q in qs:
            for t in tenants:
                a = [(h["doc_id"], h["pos"], h["chash"], h["score"]) for h in search(store, q, k, t)]
                b = [(h["doc_id"], h["pos"], h["chash"], h["score"]) for h in search(fresh, q, k, t)]
                same = same and a == b
        return {"fingerprint_equal": fa == fb, "chunk_rows_live": na, "chunk_rows_rebuilt": nb,
                "topk_equal": same, "queries": len(qs) * len(tenants), "full_rebuild_embeds": emb.calls,
                "full_rebuild_chars": emb.chars}
    finally:
        fresh.close()
