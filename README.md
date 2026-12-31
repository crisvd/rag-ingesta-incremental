# rag-ingesta-incremental — Incremental, crash-safe ingestion for a RAG index: re-embed only what changed, never serve what was deleted, switch embedding models without downtime

![CI](https://github.com/crisvd/rag-ingesta-incremental/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.12-blue)
![Dependencies](https://img.shields.io/badge/dependencies-none%20(stdlib)-green)
![Cost](https://img.shields.io/badge/runs%20at-%240-green)

🇪🇸 Resumen en español: [README.es.md](README.es.md)

## The problem

Most RAG demos index a folder once. In production the corpus changes every day, and the naive answer ("re-embed everything nightly") is expensive, slow and, worse, wrong in subtle ways: a deleted document keeps being retrieved until the next rebuild, a crash halfway leaves a half-updated index, and changing the embedding model means downtime or a mixed index of incompatible vectors. This project is the **ingestion discipline** around a vector index, with every claim measured:

```text
 folder of .md/.txt  ─┐ snapshot diff                                     ┌─ query (ACL + version filtered, exact cosine)
                      ├─► Change{op,id,lsn,ts,doc} ─► A. documents table ─┤
 JSONL change feed   ─┘  (CDC-style, per-document lsn)   (1 transaction)   └─ verify  (+ full rebuild in memory, compared)
                                                          │
                              B. reconcile the index generation FROM STATE:
                                 plan (what chunks does each changed doc need)
                                 stage (embed only chunk hashes the generation lacks; commit per batch)
                                 swap  (replace chunk lists in ONE transaction, then garbage-collect)
```

* **Content-addressed chunks.** A chunk's id is the hash of its text, so an edit re-embeds one chunk, a paragraph inserted at the top (which shifts every position) re-embeds one chunk, a renamed file re-embeds nothing, and the same paragraph in 300 documents is embedded once.
* **Tombstones.** A delete removes the text, the chunk rows (in *every* generation) and the embeddings, keeps a content-free tombstone with its `lsn` so an older event that arrives late cannot resurrect it, and a test checks that the text is not even in the database file.
* **Blue/green model change.** `rebuild --embedder X` builds a *new generation* next to the serving one, verifies it, and switches atomically. The previous generation is kept for `rollback`, which first catches it up (with its own embedder) so it never serves stale or deleted content.
* **Crash safety.** Embeddings are *staged* and committed in batches; the swap is one transaction. The reconcile step derives its work from "documents vs index", not from "what changed", so any crash leaves a consistent index and a re-run converges. Tested with in-process faults at 5 points and with a real `os._exit(137)` of the process.
* **Per-document ACL at retrieval.** Deny by default: no tenant means public documents only. An ACL-only change costs zero embeddings and takes effect immediately.

## Measured (300 synthetic documents, 2,544 chunks, 2,245 unique)

Full table and method: [reports/evaluation.md](reports/evaluation.md). Cost = embeddings computed. "Full rebuild" = the same final corpus indexed from scratch. Every row ends in **the same index** as the full rebuild (identical chunk rows, ACLs and vector bytes) and **the same top-5** for 40 query × tenant combinations.

| Scenario | Incremental | Full rebuild | Saved | Stale hits |
|----------|------------:|-------------:|------:|-----------:|
| nothing changed | 0 | 2,245 | 100% | — |
| 1 paragraph reworded in 10 docs | **10** | 2,245 | 99.6% | 0 of 10 probes |
| new first paragraph in 30 docs (all positions shift) | **30** | 2,275 | 98.7% | — |
| 15 docs deleted | 0 | 2,129 | 100% | 0 of 40 probes |
| 20 docs renamed | 0 | 2,245 | 100% | — |
| ACL changed on 10 docs (text untouched) | 0 | 2,245 | 100% | — |
| **150 docs fully rewritten** | **1,145** | 2,246 | **49%** | 0 of 40 probes |
| **embedding model changed** | **2,245** (blue/green) | 2,245 | **0%** | — |

Two rows are there on purpose. When half the corpus is rewritten, half the cost is spent: incremental ingestion saves exactly as much as the edits are local, nothing more. And changing the embedding model saves nothing (every vector is different); what you get is an atomic, reversible switch, and a rollback that costs 0 embeddings.

A "stale probe" queries with a paragraph that existed before and no longer does; a hit is any returned chunk whose text equals it.

## What is NOT claimed

* **Retrieval quality.** The default embedder is a deterministic *hashing* embedder (bag of word unigrams and bigrams), chosen so cost and equivalence can be measured exactly, offline and for free. The results say nothing about how well a real model retrieves.
* **Real embedding cost.** "Embeddings computed" and "characters" are counted; converting them to money needs a provider's price and tokenizer.
* **Ollama.** `--embedder ollama:<model>` is implemented as a thin adapter and has **never been run** by the author or by CI (no model on the build machine).
* **Scale.** 300 documents on one machine. Search is an exact scan of all chunks in pure Python (fine for tens of thousands, not millions); there is no ANN index.
* **No overlap between chunks.** That is what makes edits local; with overlapping or context-enriched chunks, one edit touches its neighbours and the saving shrinks (see [DECISIONS](docs/DECISIONS.md)).
* **Single writer.** One sync at a time per database (SQLite write lock); there is no distributed coordination.
* **Deleted means deleted from this system.** Backups, the source system and any downstream copy are out of scope.

## Quick start

```bash
python -m ragsync --db idx.db sync --folder ./docs                # first run indexes everything, later runs only what changed
python -m ragsync --db idx.db sync --feed changes.jsonl            # {op: upsert|delete, id, ts, lsn, doc: {text, acl}}
python -m ragsync --db idx.db query "refund window" --tenant finance
python -m ragsync --db idx.db verify --full                        # integrity + rebuild-from-scratch comparison (exit 1 on error)
python -m ragsync --db idx.db rebuild --embedder hash-v2           # blue/green model change
python -m ragsync --db idx.db rollback
python -m ragsync evaluate --docs 300 --out reports                # regenerate the numbers above
python -m unittest discover -s tests                               # 64 tests, ~1.5 min
```

No dependencies: Python 3.12 standard library only. Document ACLs are an optional front-matter block (`---`, `acl: finance, hr`, `---`) at the top of the file. It fails closed: a file that opens with `---` but never closes it, or whose `acl` is empty, stops the sync with an error naming the file instead of being indexed as public. Documents: [RUNBOOK](docs/RUNBOOK.md) · [DECISIONS](docs/DECISIONS.md) · [AI-USAGE](AI-USAGE.md).

## Tests

64 tests, none of which needs a network, a model or Docker: chunking and embedder units; incremental behaviour (edits, insertion, rename, ACL-only, versions); stale-answer and deletion guarantees (including bytes in the database file); the change feed (replay, duplicates, out-of-order, tombstones, malformed lines); blue/green (switch, resume, rollback catch-up, deleted-doc-through-rollback); crash safety (5 injected points + a real process kill); verification (missing embedding, tampered text, swapped vectors); the CLI exit codes; and the measured claims of this README, which `tests/test_claims.py` re-runs and compares with `reports/evaluation.json`.

## Where this fits

Part of a portfolio on AI engineering and data engineering. It is the "incremental ingestion for RAG" counterpart of [lakehouse-chile](https://github.com/crisvd/lakehouse-chile) (idempotent landing, revisions) and of [rag-hibrido-pgvector](https://github.com/crisvd/rag-hibrido-pgvector) (retrieval): the change-feed format is the one a CDC pipeline would produce.
