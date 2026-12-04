"""Retrieval: exact cosine over the ACTIVE generation, filtered by version and ACL.

Safety properties enforced here, independently of the sync engine:
  * a chunk is returned only if its document is live AND the chunk was built from the
    document's current version (so a crash between "document edited" and "index updated"
    can only make content temporarily absent, never stale);
  * a document with an ACL is returned only to a caller holding at least one of its tags;
    no tenant means public documents only (deny by default).
"""
from __future__ import annotations

from .embedders import get_embedder, quantize
from .store import Store


def allowed(acl_csv: str, tenant: set[str]) -> bool:
    if not acl_csv:
        return True
    return bool(set(acl_csv.split(",")) & tenant)


def search(store: Store, text: str, k: int = 5, tenant=None, embedder=None) -> list[dict]:
    g = store.active_gen()
    if g is None:
        raise ValueError("the index is empty: run `sync` first")
    emb = embedder or get_embedder(g["embedder_id"])
    q = quantize(emb.embed([text])[0])
    tenant = set(tenant or ())
    rows = store.conn.execute(
        "SELECT dc.doc_id, dc.pos, dc.chash, c.text, e.vec, d.acl, d.version "
        "FROM doc_chunks dc "
        "JOIN docs d ON d.doc_id=dc.doc_id AND d.version=dc.version AND d.deleted=0 "
        "JOIN embeddings e ON e.gen=dc.gen AND e.chash=dc.chash "
        "JOIN chunks c ON c.chash=dc.chash WHERE dc.gen=?", (g["id"],)).fetchall()
    scored = []
    for r in rows:
        if not allowed(r["acl"], tenant):
            continue
        v = store.vec(g["id"], r["chash"], r["vec"])
        score = sum(a * b for a, b in zip(q, v))
        scored.append((-score, r["doc_id"], r["pos"], r["chash"], r["text"], r["version"]))
    scored.sort(key=lambda s: (s[0], s[1], s[2]))
    return [{"doc_id": d, "pos": p, "chash": h, "score": round(-s, 9), "text": t, "version": v}
            for s, d, p, h, t, v in scored[:k]]
