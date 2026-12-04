# Runbook

All commands take `--db <file>` (default `ragsync.db`). Exit codes: 0 ok, 1 verification failed or feed lines rejected, 2 usage/operational error.

## Daily operation

| Situation | What to do |
|-----------|------------|
| Normal update | `sync --folder DIR` or `sync --feed FILE`. Safe to run repeatedly; unchanged documents cost nothing |
| See what happened | `status` (documents, tombstones, generations, last 3 syncs with their embedding counts) |
| Feed lines rejected (exit 1) | The JSON output lists `rejected_events` with line numbers and reasons. Valid lines were applied; fix the producer, the rest is idempotent |
| Check integrity | `verify`. Add `--full` for a rebuild-from-scratch comparison (costs a full re-embed in memory: run it off-peak or on a copy) |

## Incidents

| Symptom | Likely cause | Action |
|---------|--------------|--------|
| A sync was killed or crashed | Anything | Run `sync` again. It converges; embeddings staged before the crash are reused. Until then queries never return stale or deleted text (an edited document may be temporarily missing) |
| `verify`: `doc_not_indexed` | An interrupted sync | `sync` again |
| `verify`: `orphan_embeddings` / `orphan_chunks` (warning) | Embeddings staged by an interrupted sync | Collected by the next sync; harmless |
| `verify`: `missing_embedding`, `hash_mismatch`, `chunk_hash_mismatch`, `not_equivalent`, `topk_differs` | Corruption or manual edits to the database | Restore from backup, or `rebuild` (the source documents are kept in `docs`, so a rebuild needs no re-read of the source). Investigate how it happened |
| `error: index uses X, not Y` | `sync --embedder` differs from the index | Intended. Changing the model is `rebuild --embedder Y` |
| `error: index was built with chunker …` | The code's chunking changed | `rebuild` (same model) |

## Changing the embedding model

1. `rebuild --embedder NEW` builds a new generation next to the serving one (cost = a full re-embed). Queries keep being served from the old one. If it dies, run it again: the interrupted build resumes and its embeddings are reused.
2. The new generation is verified and switched atomically. The old one becomes `retired`.
3. Something wrong with the new model? `rollback`: the retired generation is first brought up to date with its own model (cost: only what changed since), then switched back.
4. A third `rebuild` deletes the oldest retired generation: only one is kept.

## Deleting data (erasure requests)

`sync` with the document removed from the folder, or a `delete` event. The text, chunks and embeddings are removed from every generation at once and a content-free tombstone remains. The SQLite file uses `secure_delete`; run `compact` (VACUUM) to also shrink the file. Backups, the source system and downstream copies are **not** touched.

## Fault injection (for drills)

`RAGSYNC_CRASH_AT=<point>[:<n>]` kills the process (`os._exit(137)`) the n-th time it reaches the point. Points: `after_docs_commit`, `mid_embed`, `mid_apply`, `before_apply_commit`, `before_switch`.

```bash
RAGSYNC_CRASH_AT=before_apply_commit python -m ragsync --db idx.db sync --folder docs   # dies
python -m ragsync --db idx.db query "anything" ; python -m ragsync --db idx.db sync --folder docs   # converges
```

## Limits to remember

One writer at a time. Exact search scans every chunk. The Ollama adapter is untested. Hashing embeddings say nothing about retrieval quality.
