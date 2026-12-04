"""Deterministic synthetic corpus and edit scenarios (no network, no data to license).

A corpus is {path: {"acl": [...], "paras": [...]}}. Every document has a title paragraph,
4-9 body paragraphs each carrying a unique reference token, and one boilerplate footer that
is identical in every document (so chunk deduplication across documents is exercised).
"""
from __future__ import annotations

import copy
import random
import shutil
from pathlib import Path

TOPICS = {
    "billing": ["invoice", "payment", "refund", "ledger", "tax certificate", "credit note"],
    "hiring": ["candidate", "offer", "interview", "contract", "onboarding plan", "reference check"],
    "security": ["access key", "audit log", "incident", "firewall rule", "backup", "password policy"],
    "logistics": ["shipment", "warehouse", "carrier", "delivery slot", "pallet", "customs form"],
    "support": ["ticket", "escalation", "service level", "customer", "knowledge article", "callback"],
    "legal": ["clause", "amendment", "counterparty", "disclosure", "retention schedule", "signature"],
    "product": ["release", "feature flag", "roadmap item", "beta cohort", "changelog", "deprecation"],
    "finance": ["budget", "forecast", "accrual", "cost centre", "variance", "approval limit"],
}
ADJ = ["standard", "revised", "regional", "quarterly", "internal", "priority", "pending", "approved"]
VERB = ["register", "review", "archive", "confirm", "reconcile", "escalate", "validate", "publish"]
WHEN = ["the end of the month", "the next audit", "the weekly review", "any external request", "the close of the period"]
FOOTER = ("This document is internal. Do not forward it outside the company. "
          "Questions about it go to the owning team through the usual channel.")


def generate(n_docs: int = 300, seed: int = 7) -> dict:
    rng = random.Random(seed)
    names = list(TOPICS)
    corpus: dict[str, dict] = {}
    for i in range(n_docs):
        topic = names[i % len(names)]
        nouns = TOPICS[topic]
        paras = [f"# {topic.title()} guideline {i:03d}"]
        for j in range(rng.randint(4, 9)):
            sents = []
            for s in range(3):
                sents.append(f"The {rng.choice(ADJ)} {rng.choice(nouns)} must {rng.choice(VERB)} the "
                             f"{rng.choice(nouns)} before {rng.choice(WHEN)}.")
            sents[rng.randrange(3)] += f" See ref-{i:03d}-{j}-{rng.randrange(10**4):04d}."
            paras.append(" ".join(sents))
        paras.append(FOOTER)
        acl: list[str] = []
        if i % 11 == 0:
            acl = ["finance", "legal"]
        elif i % 7 == 0:
            acl = ["hr"]
        elif i % 5 == 0:
            acl = ["finance"]
        corpus[f"{topic}/doc-{i:03d}.md"] = {"acl": acl, "paras": paras}
    return corpus


def render(doc: dict) -> str:
    head = f"---\nacl: {', '.join(doc['acl'])}\n---\n" if doc["acl"] else ""
    return head + "\n\n".join(doc["paras"]) + "\n"


def write_folder(root: str | Path, corpus: dict) -> None:
    root = Path(root)
    if root.exists():
        shutil.rmtree(root)
    for path, doc in corpus.items():
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render(doc), encoding="utf-8", newline="\n")


# ------------------------------------------------------------------ edit scenarios (pure functions)
def _pick(corpus: dict, n: int, seed: int) -> list[str]:
    return random.Random(seed).sample(sorted(corpus), min(n, len(corpus)))


def small_edit(corpus: dict, seed: int = 1, n: int = 10) -> dict:
    """One body paragraph reworded in n documents."""
    out = copy.deepcopy(corpus)
    for k, path in enumerate(_pick(out, n, seed)):
        paras = out[path]["paras"]
        j = 1 + (k % (len(paras) - 2))
        paras[j] = paras[j].replace(" must ", " shall ", 1) + f" Revised in cycle {seed}-{k}."
    return out


def insert_top(corpus: dict, seed: int = 2, n: int = 30) -> dict:
    """A new paragraph inserted at the very top of n documents: every other chunk shifts position."""
    out = copy.deepcopy(corpus)
    for k, path in enumerate(_pick(out, n, seed)):
        out[path]["paras"].insert(0, f"Notice {seed}-{k}: this document was reviewed by the policy office.")
    return out


def delete_docs(corpus: dict, seed: int = 3, n: int = 15) -> dict:
    out = copy.deepcopy(corpus)
    for path in _pick(out, n, seed):
        del out[path]
    return out


def rename_docs(corpus: dict, seed: int = 4, n: int = 20) -> dict:
    out = copy.deepcopy(corpus)
    for path in _pick(out, n, seed):
        out["archive/" + path.split("/", 1)[1]] = out.pop(path)
    return out


def rewrite_half(corpus: dict, seed: int = 5) -> dict:
    """Mass change: half of the documents rewritten from the title down (nothing reusable inside them)."""
    out = copy.deepcopy(corpus)
    for k, path in enumerate(sorted(out)):
        if k % 2 == 0:
            doc = out[path]
            doc["paras"] = [f"{p} [rewritten {seed}]" for p in doc["paras"]]
    return out


def acl_change(corpus: dict, seed: int = 6, n: int = 10) -> dict:
    """Metadata only: the text does not change, the audience does."""
    out = copy.deepcopy(corpus)
    for path in _pick(out, n, seed):
        out[path]["acl"] = ["legal"] if out[path]["acl"] != ["legal"] else []
    return out


SCENARIOS = {
    "no_change": lambda c: c,
    "small_edit (10 docs, 1 paragraph each)": small_edit,
    "insert_top (30 docs, new first paragraph)": insert_top,
    "delete (15 docs)": delete_docs,
    "rename (20 docs)": rename_docs,
    "acl_change (10 docs, text untouched)": acl_change,
    "rewrite_half (150 docs fully rewritten)": rewrite_half,
}


def events_from_diff(old: dict, new: dict, start_lsn: int = 1) -> list[dict]:
    """A CDC-style feed for the difference between two corpora (for tests and demos)."""
    ev, lsn = [], start_lsn
    for path in sorted(new):
        if path not in old or old[path] != new[path]:
            ev.append({"op": "upsert", "id": path, "ts": f"2026-01-01T00:00:{lsn % 60:02d}Z", "lsn": lsn,
                       "doc": {"text": "\n\n".join(new[path]["paras"]), "acl": new[path]["acl"]}})
            lsn += 1
    for path in sorted(old):
        if path not in new:
            ev.append({"op": "delete", "id": path, "ts": f"2026-01-01T00:00:{lsn % 60:02d}Z", "lsn": lsn})
            lsn += 1
    return ev
