# Decisions and findings

## Decisions

| Decision | Why |
|----------|-----|
| **Chunk id = hash of the chunk text** | Identity by content means positions can shift, files can be renamed and boilerplate can repeat without re-embedding. The embedding key is `(generation, chunk hash)` |
| **Paragraph chunking, no overlap, no neighbour context** | An edit then touches exactly one chunk. The price is retrieval context: overlapping windows or "contextual" chunk prefixes often retrieve better, but every edit would then re-embed its neighbours. A deliberate trade-off, stated rather than hidden |
| **Two phases: A (documents) then B (reconcile the index from state)** | B compares "what each live document should have" with "what the generation has". It does not replay changes, so a crash anywhere leaves something B can finish. The cost: between A and B the index is behind the documents |
| **Retrieval joins on the document's current version** | Because of that gap, a chunk is served only if built from the document's *current* version and the document is live. A crash can make an edited document temporarily absent; it cannot make old text or a deleted document appear |
| **Stage embeddings (commit per batch), swap chunk lists in one transaction** | Embeddings are the expensive part: a crash must not lose them. Pointing documents at them is cheap and must be all-or-nothing. Staged but unreferenced embeddings are a warning in `verify` and are collected by the next sync |
| **Per-document `lsn`, not a global cursor** | CDC streams are ordered per key, not globally. An event is applied only if its `lsn` is above the document's last one: replays, duplicates and late events are harmless |
| **Deletes keep a content-free tombstone** | Without it, an older upsert arriving after the delete would bring the document back. The tombstone holds the id, version and lsn only |
| **Deletes purge every generation immediately; edits only the active one** | A deleted document must not return through a rollback. A superseded *version* of a live document may linger in the retired generation until a rollback catches it up; documented, and it is never served while retired |
| **`PRAGMA secure_delete=ON` and a test on the raw file** | SQLite normally leaves deleted content in free pages. "Deleted" is verified on the bytes, not only through queries. (The file is still not an encrypted or forensic-grade store) |
| **Blue/green generations, one retired kept** | A model change cannot be done in place (vectors are incompatible, and a half-migrated index is wrong). Build next to the serving generation, verify, switch in one transaction. One previous generation is kept for rollback; more would double storage for little benefit |
| **Rollback catches the old generation up before switching** | Otherwise it would serve whatever was true when it was retired. The catch-up uses the *old* embedder, and costs only the diff |
| **Changing the model without `rebuild` is refused** | Silently mixing vectors from two models in one index is the classic failure; it must be an explicit operation |
| **Hashing embedder as the default, with a call counter** | The goal is to measure cost and prove equivalence exactly and for free, not retrieval quality. Using a real model would add noise and a dependency to the very thing being measured |
| **`verify --full` rebuilds in memory and compares** | The strongest evidence that incremental == full is to compute both and compare bytes and top-k. It also costs a full rebuild, so it is an audit, not something to run on every sync |
| **Standard library only (sqlite3, pure-Python cosine)** | Nothing to install, nothing to break in CI. The price is an exact scan; fine for tens of thousands of chunks, not millions |
| **Malformed feed events are rejected with a reason and the exit code is 1** | A bad line must neither abort the batch nor vanish |

## Findings

1. **Incremental ingestion saves exactly as much as edits are local.** One reworded paragraph per document: 99.6% saved. Half the corpus rewritten: 49%. A model change: 0%. The headline number depends entirely on the edit pattern; quote the pattern with it.
2. **A paragraph inserted at the top is the case that breaks position-based chunk ids.** Here it costs one embedding per document because identity is content, not position. This is the single most valuable design choice and the easiest to verify.
3. **Renames and ACL changes are free** (0 embeddings), which is easy to get wrong when the file path or the metadata is part of the chunk identity.
4. **The failure that matters is not a crash; it is what is served after one.** The version join in the query is what guarantees that a crash between phases cannot surface stale text. Testing "re-run converges" is not enough; the tests also query *in the crashed state*.
5. **Deleted data hides in more places than the table:** chunk text, embeddings, other generations, free pages of the file. Each one needed its own handling and its own test.
6. **`verify` reports an index that is behind the documents as an error** (`doc_not_indexed`), because after an interrupted sync that is precisely what it is. It is not an inconsistency in the data, it is an unfinished job; the fix is running `sync` again.
7. **Open problems.** Only one writer; `verify --full` is O(corpus); the retired generation holds old versions of edited documents until rollback; no real model was run; chunk size changes need a `rebuild` (the chunker version is recorded per generation and a mismatch is refused).
