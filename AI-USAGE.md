# How AI was used in this repository

This project was built in a pair-programming session with an AI assistant (Claude, Anthropic), working from the repository owner's goals; the commit history declares it with `Co-Authored-By` trailers.

**What the AI did:** proposed the design (content-addressed chunks, two-phase sync with a state-derived reconcile, blue/green generations, tombstones with per-document lsn), wrote the engine, the synthetic corpus and edit scenarios, the failure injection and the evaluation, ran them and interpreted the results (including the two rows where incremental ingestion saves little or nothing).

**What the owner did:** chose the project and scope (incremental ingestion for RAG, as the follow-up to the data-engineering projects), the constraints (zero cost, local, standard library only, public repository) and reviewed the results.

**How correctness is checked, independently of who wrote the code:** 64 tests including in-process faults at five points and a real process kill; an independent check that rebuilds the index from scratch and compares it, vector by vector and top-k by top-k, with the incrementally maintained one; probes that query with text that was edited away or deleted; and a test that re-runs the evaluation and compares it with the committed report, so the numbers in the README cannot drift. If you are evaluating this repository, run `python -m ragsync evaluate`, read `docs/DECISIONS.md`, and ask the owner what a hashing embedder can and cannot say about retrieval quality.
