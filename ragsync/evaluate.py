"""Evaluation: cost of incremental sync vs a full rebuild, and proof that they end in the same index.

Retrieval QUALITY is not measured and not claimed: the default embedder is a hashing embedder.
What is measured is (1) how many embeddings (and characters) each edit costs, and (2) that the
index after an incremental sync is identical, bit for bit and in retrieval, to one rebuilt from scratch.
"""
from __future__ import annotations

import json
import random
import shutil
import tempfile
from pathlib import Path

from . import synth
from .chunking import split
from .query import search
from .store import Store
from .sync import rebuild, rollback, sync_folder
from .verify import verify


def _stale_probe(store: Store, old: dict, new: dict, limit: int = 40) -> dict:
    """Query with paragraphs that existed before and are gone now. None may come back."""
    now = {p for d in new.values() for p in d["paras"]}
    gone = sorted({p for d in old.values() for p in d["paras"]} - now)
    random.Random(0).shuffle(gone)
    tags = {"finance", "hr", "legal"}
    hits = 0
    for p in gone[:limit]:
        hits += sum(1 for h in search(store, p, 10, tags) if h["text"] == p)
    return {"probed": min(limit, len(gone)), "stale_hits": hits}


def run_evaluation(n_docs: int = 300, seed: int = 7) -> dict:
    base = synth.generate(n_docs, seed)
    out: dict = {"docs": n_docs, "seed": seed, "scenarios": []}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        synth.write_folder(tmp / "base", base)
        base_db = tmp / "base.db"
        st = Store(base_db)
        first = sync_folder(st, tmp / "base", embedder_id="hash-v1")
        out["initial"] = {"embedded": first["embedded"], "chunks": first["plan_chunks"],
                          "unique_chunks": first["embedded"], "chars": first["embed_chars"]}
        st.close()
        for name, fn in synth.SCENARIOS.items():
            db = tmp / "work.db"
            shutil.copy(base_db, db)
            store = Store(db)
            new = fn(base)
            synth.write_folder(tmp / "new", new)
            s = sync_folder(store, tmp / "new")
            v = verify(store, full=True)
            full = v["full"]
            probe = _stale_probe(store, base, new)
            out["scenarios"].append({
                "name": name,
                "incremental_embeds": s["embedded"],
                "incremental_chars": s["embed_chars"],
                "full_rebuild_embeds": full["full_rebuild_embeds"],
                "full_rebuild_chars": full["full_rebuild_chars"],
                "chunks_reused_in_replanned_docs": s["reused"],
                "docs_replanned": s["docs_replanned"],
                "docs": {k: s.get(k, 0) for k in ("docs_new", "docs_updated", "docs_unchanged", "docs_deleted", "docs_acl_only")},
                "equivalent_index": full["fingerprint_equal"],
                "equivalent_topk": full["topk_equal"],
                "topk_queries": full["queries"],
                "verify_ok": v["ok"],
                "stale_probed": probe["probed"],
                "stale_hits": probe["stale_hits"],
            })
            store.close()
        # model change: blue/green rebuild, then rollback
        shutil.copy(base_db, tmp / "work.db")
        store = Store(tmp / "work.db")
        rb = rebuild(store, "hash-v2")
        v = verify(store, full=True)
        back = rollback(store)
        v2 = verify(store, full=True)
        out["model_change"] = {
            "rebuild_embeds": rb["embedded"], "full_rebuild_embeds_new_model": v["full"]["full_rebuild_embeds"],
            "verify_ok_after_switch": v["ok"], "rollback_embeds": back["embedded"], "verify_ok_after_rollback": v2["ok"],
            "chunks_total": sum(1 for d in base.values() for _ in split("\n\n".join(d["paras"]))),
        }
        store.close()
    return out


def to_markdown(r: dict) -> str:
    lines = [
        "# Evaluation: incremental sync vs full rebuild", "",
        f"Corpus: {r['docs']} synthetic documents (seed {r['seed']}), "
        f"{r['initial']['chunks']} chunks, {r['initial']['unique_chunks']} unique. "
        f"Initial load: {r['initial']['embedded']} embeddings.", "",
        "Embedder: deterministic hashing (`hash-v1`). Retrieval quality is NOT measured; cost and equivalence are.", "",
        "| Scenario | Incremental embeds | Full rebuild embeds | Saved | Same index | Same top-k | Stale hits |",
        "|----------|-------------------:|--------------------:|------:|:----------:|:----------:|-----------:|",
    ]
    for s in r["scenarios"]:
        full = s["full_rebuild_embeds"]
        saved = 100 * (1 - s["incremental_embeds"] / full) if full else 0.0
        lines.append(f"| {s['name']} | {s['incremental_embeds']} | {full} | {saved:.1f}% | "
                     f"{'yes' if s['equivalent_index'] else 'NO'} | {'yes' if s['equivalent_topk'] else 'NO'} | "
                     f"{s['stale_hits']} of {s['stale_probed']} probes |")
    m = r["model_change"]
    lines += ["", "## Changing the embedding model (blue/green)", "",
              f"- New generation built next to the serving one: **{m['rebuild_embeds']} embeddings** "
              f"(a full rebuild with the new model costs {m['full_rebuild_embeds_new_model']}: no saving is possible, "
              "every vector changes; the gain is that the switch is atomic and reversible).",
              f"- Verified after the switch: {'ok' if m['verify_ok_after_switch'] else 'FAILED'}.",
              f"- Rollback to the previous generation: **{m['rollback_embeds']} embeddings** "
              f"(it was kept), verified: {'ok' if m['verify_ok_after_rollback'] else 'FAILED'}.", ""]
    return "\n".join(lines)


def write_reports(directory: str | Path, n_docs: int = 300, seed: int = 7) -> dict:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    r = run_evaluation(n_docs, seed)
    (d / "evaluation.json").write_text(json.dumps(r, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (d / "evaluation.md").write_text(to_markdown(r), encoding="utf-8")
    return r
