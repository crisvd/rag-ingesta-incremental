# Evaluation: incremental sync vs full rebuild

Corpus: 300 synthetic documents (seed 7), 2544 chunks, 2245 unique. Initial load: 2245 embeddings.

Embedder: deterministic hashing (`hash-v1`). Retrieval quality is NOT measured; cost and equivalence are.

| Scenario | Incremental embeds | Full rebuild embeds | Saved | Same index | Same top-k | Stale hits |
|----------|-------------------:|--------------------:|------:|:----------:|:----------:|-----------:|
| no_change | 0 | 2245 | 100.0% | yes | yes | 0 of 0 probes |
| small_edit (10 docs, 1 paragraph each) | 10 | 2245 | 99.6% | yes | yes | 0 of 10 probes |
| insert_top (30 docs, new first paragraph) | 30 | 2275 | 98.7% | yes | yes | 0 of 0 probes |
| delete (15 docs) | 0 | 2129 | 100.0% | yes | yes | 0 of 40 probes |
| rename (20 docs) | 0 | 2245 | 100.0% | yes | yes | 0 of 0 probes |
| acl_change (10 docs, text untouched) | 0 | 2245 | 100.0% | yes | yes | 0 of 0 probes |
| rewrite_half (150 docs fully rewritten) | 1145 | 2246 | 49.0% | yes | yes | 0 of 40 probes |

## Changing the embedding model (blue/green)

- New generation built next to the serving one: **2245 embeddings** (a full rebuild with the new model costs 2245: no saving is possible, every vector changes; the gain is that the switch is atomic and reversible).
- Verified after the switch: ok.
- Rollback to the previous generation: **0 embeddings** (it was kept), verified: ok.
