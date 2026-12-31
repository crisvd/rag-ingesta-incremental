import json
import os
import subprocess
import sys
import unittest

from helpers import ROOT, Base, small_corpus
from ragsync import synth
from ragsync.faults import Faults, InjectedCrash
from ragsync.query import search
from ragsync.store import Store
from ragsync.sync import rebuild, rollback, sync_folder
from ragsync.verify import fingerprint, verify

ALL = {"finance", "hr", "legal"}


def fp(store):
    return fingerprint(store, store.active_gen()["id"])


class CrashSafety(Base):
    """Start from a synced index, apply an edit+delete+rename, die at a point, re-run."""

    def scenario(self):
        corpus = small_corpus(14)
        self.old_corpus = corpus
        st, _, _ = self.synced(corpus)
        new = synth.rename_docs(synth.delete_docs(synth.small_edit(corpus, n=5), n=2), n=2)
        self.folder(new)
        # the reference: the same change applied without any crash
        ref = self.store("ref.db")
        sync_folder(ref, self.folder(corpus, "refdocs"), embedder_id="hash-v1")
        self.folder(new, "docs")
        clean = sync_folder(ref, self.tmp / "docs")
        return st, new, fp(ref), clean

    def crash_then_rerun(self, point, after=1):
        st, new, ref_fp, clean = self.scenario()
        with self.assertRaises(InjectedCrash):
            sync_folder(st, self.tmp / "docs", faults=Faults(point, after))
        # whatever state the crash left must already be safe to query: nothing that was edited
        # away or deleted may come back
        self.assertEqual(self.stale_hits(st, new), 0)
        again = sync_folder(st, self.tmp / "docs")
        return st, ref_fp, clean, again

    def stale_hits(self, st, new):
        old = {p for d in self.old_corpus.values() for p in d["paras"]}
        gone = sorted(old - {p for d in new.values() for p in d["paras"]})
        self.assertGreater(len(gone), 3)
        return sum(1 for p in gone for h in search(st, p, 20, ALL) if h["text"] == p)

    def test_crash_after_documents_commit_then_rerun_converges(self):
        st, ref_fp, clean, again = self.crash_then_rerun("after_docs_commit")
        self.assertEqual(fp(st), ref_fp)
        self.assertEqual(again["embedded"], clean["embedded"])
        self.assertTrue(verify(st, full=True)["ok"])

    def test_crash_between_embedding_batches_loses_no_embedding_work(self):
        st, new, ref_fp, clean = self.scenario()
        with self.assertRaises(InjectedCrash):
            sync_folder(st, self.tmp / "docs", faults=Faults("mid_embed", 1))
        again = sync_folder(st, self.tmp / "docs")
        self.assertGreater(clean["embedded"], 0)
        self.assertEqual(again["embedded"], 0)   # the batch committed before the crash is reused
        self.assertEqual(fp(st), ref_fp)
        self.assertTrue(verify(st)["ok"])

    def test_staged_embeddings_are_reused_after_a_crash_during_swap(self):
        st, ref_fp, clean, again = self.crash_then_rerun("before_apply_commit")
        self.assertEqual(clean["embedded"] > 0, True)
        self.assertEqual(again["embedded"], 0)           # everything was staged before the crash
        self.assertEqual(fp(st), ref_fp)
        self.assertTrue(verify(st, full=True)["ok"])

    def test_crash_in_the_middle_of_the_swap_rolls_the_whole_swap_back(self):
        st, ref_fp, clean, again = self.crash_then_rerun("mid_apply")
        self.assertEqual(again["embedded"], 0)
        self.assertEqual(fp(st), ref_fp)

    def test_rerunning_after_a_crash_is_itself_idempotent(self):
        st, ref_fp, clean, again = self.crash_then_rerun("before_apply_commit")
        third = sync_folder(st, self.tmp / "docs")
        self.assertEqual((third["embedded"], third["docs_replanned"]), (0, 0))
        self.assertEqual(fp(st), ref_fp)

    def test_hard_kill_of_the_process_then_rerun_converges(self):
        corpus = small_corpus(10)
        docs = self.folder(corpus)
        db = str(self.tmp / "k.db")
        run = lambda env: subprocess.run(  # noqa: E731
            [sys.executable, "-m", "ragsync", "--db", db, "sync", "--folder", str(docs)],
            cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True)
        self.assertEqual(run({}).returncode, 0)
        new = synth.small_edit(corpus, n=3)
        self.folder(new)
        killed = run({"RAGSYNC_CRASH_AT": "before_apply_commit"})
        self.assertEqual(killed.returncode, 137)
        self.assertEqual(run({}).returncode, 0)
        st = self.store("k.db")
        ref = self.store("ref.db")
        sync_folder(ref, docs, embedder_id="hash-v1")
        self.assertEqual(fp(st), fp(ref))
        self.assertTrue(verify(st)["ok"])

    def test_a_crash_cannot_make_a_deleted_document_retrievable(self):
        corpus = small_corpus(6)
        st, _, _ = self.synced(corpus)
        victim = sorted(corpus)[0]
        marker = next(p for p in corpus[victim]["paras"] if "ref-" in p)
        del corpus[victim]
        self.folder(corpus)
        with self.assertRaises(InjectedCrash):
            sync_folder(st, self.tmp / "docs", faults=Faults("after_docs_commit"))
        self.assertFalse(any(h["text"] == marker for h in search(st, marker, 20, ALL)))


class BlueGreen(Base):
    def test_rebuild_switches_atomically_to_the_new_model_and_old_one_is_kept(self):
        st, corpus, first = self.synced()
        r = rebuild(st, "hash-v2")
        self.assertEqual(r["embedded"], first["embedded"])           # every vector changes: no saving possible
        self.assertEqual(st.active_gen()["embedder_id"], "hash-v2")
        self.assertEqual([x[0] for x in st.conn.execute("SELECT status FROM generations ORDER BY id")], ["retired", "active"])
        self.assertTrue(search(st, "guideline", 3, ALL))
        self.assertTrue(verify(st, full=True)["ok"])

    def test_edits_after_the_switch_use_the_new_model(self):
        st, corpus, _ = self.synced()
        rebuild(st, "hash-v2")
        self.folder(synth.small_edit(corpus, n=3))
        s = sync_folder(st, self.tmp / "docs")
        self.assertEqual((s["embedded"], s["embedder"]), (3, "hash-v2"))

    def test_rollback_catches_the_old_generation_up_before_serving_it(self):
        st, corpus, _ = self.synced()
        rebuild(st, "hash-v2")
        self.folder(synth.small_edit(corpus, n=3))
        sync_folder(st, self.tmp / "docs")           # only the new generation sees this
        back = rollback(st)
        self.assertEqual(back["embedded"], 3)         # just the diff, with the OLD embedder
        self.assertEqual(st.active_gen()["embedder_id"], "hash-v1")
        self.assertTrue(verify(st, full=True)["ok"])

    def test_deleted_document_does_not_come_back_through_rollback(self):
        corpus = small_corpus(6)
        st, _, _ = self.synced(corpus)
        victim = sorted(corpus)[0]
        marker = next(p for p in corpus[victim]["paras"] if "ref-" in p)
        rebuild(st, "hash-v2")
        del corpus[victim]
        self.folder(corpus)
        sync_folder(st, self.tmp / "docs")
        rollback(st)
        self.assertFalse(any(h["text"] == marker for h in search(st, marker, 20, ALL)))

    def test_crash_before_the_switch_keeps_serving_the_old_generation_and_resumes(self):
        st, corpus, first = self.synced()
        with self.assertRaises(InjectedCrash):
            rebuild(st, "hash-v2", Faults("before_switch"))
        self.assertEqual(st.active_gen()["embedder_id"], "hash-v1")
        self.assertTrue(search(st, "guideline", 3, ALL))
        r = rebuild(st, "hash-v2")
        self.assertEqual(r["embedded"], 0)            # the interrupted build is resumed, its embeddings reused
        self.assertEqual(st.active_gen()["embedder_id"], "hash-v2")
        self.assertEqual(st.conn.execute("SELECT COUNT(*) FROM generations WHERE status='building'").fetchone()[0], 0)

    def test_rollback_without_a_previous_generation_is_an_error(self):
        st, _, _ = self.synced()
        with self.assertRaises(ValueError):
            rollback(st)

    def test_only_one_retired_generation_is_kept(self):
        st, _, _ = self.synced()
        rebuild(st, "hash-v2")
        rebuild(st, "hash-v1")
        n = st.conn.execute("SELECT COUNT(*) FROM generations").fetchone()[0]
        self.assertEqual(n, 2)

    def test_the_generation_kept_is_the_one_that_was_serving_not_the_newest(self):
        st, _, _ = self.synced()
        rebuild(st, "hash-v2")
        rollback(st)                                  # hash-v2 was rejected; hash-v1 (generation 1) serves again
        rebuild(st, "hash-v1")
        self.assertEqual([x[0] for x in st.conn.execute("SELECT id FROM generations WHERE status='retired'")], [1])
        rollback(st)
        self.assertEqual(st.active_gen()["embedder_id"], "hash-v1")

    def test_an_interrupted_build_is_removed_when_another_one_is_switched_in(self):
        st, _, _ = self.synced()
        with self.assertRaises(InjectedCrash):
            rebuild(st, "hash-v2", Faults("before_switch"))
        rebuild(st, "hash-v1")
        self.assertEqual([x[0] for x in st.conn.execute("SELECT status FROM generations ORDER BY id")], ["retired", "active"])


class Verification(Base):
    def test_verify_detects_a_missing_embedding(self):
        st, _, _ = self.synced()
        st.conn.execute("DELETE FROM embeddings WHERE rowid=(SELECT MIN(rowid) FROM embeddings)")
        codes = {i["code"] for i in verify(st)["issues"]}
        self.assertIn("missing_embedding", codes)
        self.assertFalse(verify(st)["ok"])

    def test_verify_detects_tampered_document_text(self):
        st, _, _ = self.synced()
        st.conn.execute("UPDATE docs SET text='tampered' WHERE doc_id=(SELECT MIN(doc_id) FROM docs)")
        codes = {i["code"] for i in verify(st)["issues"]}
        self.assertIn("hash_mismatch", codes)

    def test_verify_full_detects_an_index_that_is_not_equivalent(self):
        st, _, _ = self.synced()
        # swap two vectors: structurally valid, semantically wrong
        rows = st.conn.execute("SELECT chash, vec FROM embeddings LIMIT 2").fetchall()
        st.conn.execute("UPDATE embeddings SET vec=? WHERE chash=?", (rows[1]["vec"], rows[0]["chash"]))
        v = verify(st, full=True)
        self.assertFalse(v["ok"])
        self.assertFalse(v["full"]["fingerprint_equal"])

    def test_orphan_embeddings_are_a_warning_collected_by_the_next_sync(self):
        st, corpus, _ = self.synced()
        self.folder(synth.small_edit(corpus, n=2))
        with self.assertRaises(InjectedCrash):
            sync_folder(st, self.tmp / "docs", faults=Faults("before_apply_commit"))
        v = verify(st)
        self.assertIn("orphan_embeddings", {i["code"] for i in v["issues"]})
        # the interrupted sync also left the index behind the documents: verify says so (an error)
        self.assertIn("doc_not_indexed", {i["code"] for i in v["issues"]})
        sync_folder(st, self.tmp / "docs")
        self.assertEqual(verify(st)["issues"], [])

    def test_clean_index_has_no_issues(self):
        st, _, _ = self.synced()
        v = verify(st, full=True)
        self.assertEqual((v["ok"], v["issues"]), (True, []))


class Cli(Base):
    def cli(self, *args, env=None):
        return subprocess.run([sys.executable, "-m", "ragsync", "--db", str(self.tmp / "c.db"), *args], cwd=ROOT,
                              env={**os.environ, **(env or {})}, capture_output=True, text=True)

    def test_sync_status_query_verify_rebuild_rollback(self):
        self.folder(small_corpus(8))
        r = self.cli("sync", "--folder", str(self.tmp / "docs"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertGreater(json.loads(r.stdout)["embedded"], 0)
        self.assertEqual(json.loads(self.cli("sync", "--folder", str(self.tmp / "docs")).stdout)["embedded"], 0)
        self.assertEqual(json.loads(self.cli("status").stdout)["docs_live"], 8)
        hits = json.loads(self.cli("query", "guideline", "--json", "--tenant", "finance,hr,legal").stdout)
        self.assertTrue(hits)
        self.assertEqual(self.cli("verify", "--full").returncode, 0)
        self.assertEqual(self.cli("rebuild", "--embedder", "hash-v2").returncode, 0)
        self.assertEqual(self.cli("rollback").returncode, 0)

    def test_errors_are_reported_with_exit_code_2_and_verify_failure_with_1(self):
        self.assertEqual(self.cli("sync", "--folder", str(self.tmp / "missing")).returncode, 2)
        self.assertEqual(self.cli("sync", "--folder", str(self.folder(small_corpus(3))), "--embedder", "nope").returncode, 2)
        self.assertEqual(self.cli("query", "x").returncode, 2)  # empty index
        self.assertEqual(self.cli("sync", "--feed", str(self.tmp)).returncode, 2)  # an OSError: a folder, not a file
        self.assertEqual(self.cli("sync", "--folder", str(self.tmp / "docs")).returncode, 0)
        st = Store(self.tmp / "c.db")
        st.conn.execute("DELETE FROM embeddings")
        st.close()
        self.assertEqual(self.cli("verify").returncode, 1)

    def test_rejected_feed_lines_give_exit_code_1(self):
        p = self.feed(["{bad", {"op": "upsert", "id": "a", "ts": "t", "lsn": 1, "doc": {"text": "# A\n\nHi."}}])
        self.assertEqual(self.cli("sync", "--feed", str(p)).returncode, 1)
        self.assertEqual(self.cli("status").returncode, 0)


if __name__ == "__main__":
    unittest.main()
