import copy
import unittest

from helpers import Base, ev_delete, ev_upsert, small_corpus
from ragsync import synth
from ragsync.faults import Faults, InjectedCrash
from ragsync.query import search
from ragsync.sync import rebuild, sync_feed, sync_folder
from ragsync.verify import verify

ALL = {"finance", "hr", "legal"}


class IncrementalFolder(Base):
    def test_first_sync_embeds_each_unique_chunk_once(self):
        st, corpus, stats = self.synced()
        total = sum(len(d["paras"]) for d in corpus.values())
        self.assertEqual(stats["plan_chunks"], total)
        self.assertLess(stats["embedded"], total)          # the shared footer is embedded once
        self.assertEqual(stats["embedded"], len({p for d in corpus.values() for p in d["paras"]}))
        self.assertTrue(verify(st)["ok"])

    def test_rerun_without_changes_embeds_nothing_and_changes_nothing(self):
        st, corpus, _ = self.synced()
        before = verify(st, full=True)
        again = sync_folder(st, self.tmp / "docs")
        self.assertEqual((again["embedded"], again["docs_replanned"], again["docs_unchanged"]), (0, 0, len(corpus)))
        self.assertTrue(before["full"]["fingerprint_equal"])

    def test_small_edit_embeds_only_the_edited_paragraphs(self):
        st, corpus, _ = self.synced()
        new = synth.small_edit(corpus, n=4)
        self.folder(new)
        s = sync_folder(st, self.tmp / "docs")
        self.assertEqual(s["embedded"], 4)
        self.assertEqual(s["docs_updated"], 4)
        v = verify(st, full=True)
        self.assertTrue(v["ok"] and v["full"]["topk_equal"])

    def test_paragraph_inserted_at_top_shifts_positions_but_costs_one_embedding(self):
        st, corpus, _ = self.synced()
        new = synth.insert_top(corpus, n=5)
        self.folder(new)
        s = sync_folder(st, self.tmp / "docs")
        self.assertEqual(s["embedded"], 5)
        self.assertGreater(s["reused"], 5 * 3)  # the shifted chunks were re-linked, not re-embedded
        self.assertTrue(verify(st, full=True)["ok"])

    def test_rename_is_free_and_the_old_path_disappears(self):
        st, corpus, _ = self.synced()
        new = synth.rename_docs(corpus, n=3)
        self.folder(new)
        s = sync_folder(st, self.tmp / "docs")
        self.assertEqual((s["embedded"], s["docs_deleted"], s["docs_new"]), (0, 3, 3))
        self.assertTrue(verify(st, full=True)["ok"])

    def test_acl_only_change_costs_nothing_and_takes_effect_at_once(self):
        corpus = {"a.md": {"acl": [], "paras": ["# A", "The secret clause ref-xyz is here."]}}
        st, _, _ = self.synced(corpus)
        self.assertEqual(len(search(st, "secret clause", 5, set())), 2)
        corpus["a.md"]["acl"] = ["legal"]
        self.folder(corpus)
        s = sync_folder(st, self.tmp / "docs")
        self.assertEqual((s["embedded"], s["docs_acl_only"]), (0, 1))
        self.assertEqual(search(st, "secret clause", 5, set()), [])
        self.assertEqual(len(search(st, "secret clause", 5, {"legal"})), 2)

    def test_versions_are_recorded_per_document(self):
        corpus = {"a.md": {"acl": [], "paras": ["# A", "one."]}}
        st, _, _ = self.synced(corpus)
        corpus["a.md"]["paras"][1] = "two."
        self.folder(corpus)
        sync_folder(st, self.tmp / "docs")
        rows = st.conn.execute("SELECT version, op FROM doc_versions WHERE doc_id='a.md' ORDER BY version").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(1, "upsert"), (2, "upsert")])
        self.assertEqual(st.conn.execute("SELECT version FROM docs WHERE doc_id='a.md'").fetchone()[0], 2)

    def test_changing_the_model_without_rebuild_is_refused(self):
        st, _, _ = self.synced()
        with self.assertRaises(ValueError):
            sync_folder(st, self.tmp / "docs", embedder_id="hash-v2")

    def test_missing_folder_is_an_error_not_an_empty_index(self):
        st, _, _ = self.synced()
        with self.assertRaises(FileNotFoundError):
            sync_folder(st, self.tmp / "nope")
        self.assertGreater(st.conn.execute("SELECT COUNT(*) FROM docs WHERE deleted=0").fetchone()[0], 0)


class StaleAndDeleted(Base):
    def test_old_text_is_never_returned_after_an_edit(self):
        corpus = {"a.md": {"acl": [], "paras": ["# A", "The refund window is thirty days."]}}
        st, _, _ = self.synced(corpus)
        corpus["a.md"]["paras"][1] = "The refund window is fourteen days."
        self.folder(corpus)
        sync_folder(st, self.tmp / "docs")
        texts = [h["text"] for h in search(st, "The refund window is thirty days.", 10)]
        self.assertNotIn("The refund window is thirty days.", texts)
        self.assertIn("The refund window is fourteen days.", texts)

    def test_deleted_document_cannot_be_retrieved_and_leaves_no_trace(self):
        corpus = small_corpus(6)
        st, _, _ = self.synced(corpus)
        victim = sorted(corpus)[2]
        marker = next(p for p in corpus[victim]["paras"] if "ref-" in p)
        self.assertTrue(any(h["doc_id"] == victim for h in search(st, marker, 5, ALL)))
        del corpus[victim]
        self.folder(corpus)
        s = sync_folder(st, self.tmp / "docs")
        self.assertEqual(s["docs_deleted"], 1)
        self.assertFalse(any(h["text"] == marker for h in search(st, marker, 10, ALL)))
        c = st.conn
        self.assertEqual(c.execute("SELECT COUNT(*) FROM doc_chunks WHERE doc_id=?", (victim,)).fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM chunks WHERE text=?", (marker,)).fetchone()[0], 0)
        row = c.execute("SELECT text, acl, deleted FROM docs WHERE doc_id=?", (victim,)).fetchone()
        self.assertEqual(tuple(row), ("", "", 1))  # a tombstone, no content
        self.assertTrue(verify(st, full=True)["ok"])

    def test_deleted_text_is_gone_from_the_database_file(self):
        corpus = {"a.md": {"acl": [], "paras": ["# A", "UNIQUE-MARKER-QZX-9917 must vanish."]},
                  "b.md": {"acl": [], "paras": ["# B", "Another paragraph stays."]}}
        st, _, _ = self.synced(corpus)
        del corpus["a.md"]
        self.folder(corpus)
        sync_folder(st, self.tmp / "docs")
        st.close()
        self.assertNotIn(b"UNIQUE-MARKER-QZX-9917", (self.tmp / "idx.db").read_bytes())

    def test_deleting_a_document_removes_its_embeddings_from_every_generation(self):
        st, corpus, _ = self.synced(small_corpus(6))
        rebuild(st, "hash-v2")                           # hash-v1 is now the retired generation
        del corpus[sorted(corpus)[2]]
        self.folder(corpus)
        sync_folder(st, self.tmp / "docs")
        orphans = st.conn.execute("SELECT COUNT(*) FROM embeddings e WHERE NOT EXISTS (SELECT 1 FROM doc_chunks dc "
                                  "WHERE dc.gen=e.gen AND dc.chash=e.chash)").fetchone()[0]
        self.assertEqual(orphans, 0)
        self.assertEqual(verify(st)["issues"], [])

    def test_deleting_a_document_removes_its_embeddings_from_an_unfinished_build(self):
        st, corpus, _ = self.synced(small_corpus(6))
        with self.assertRaises(InjectedCrash):
            rebuild(st, "hash-v2", Faults("mid_embed", after=2))
        staged = "SELECT chash FROM embeddings WHERE gen=(SELECT id FROM generations WHERE status='building')"
        victim = st.conn.execute(f"SELECT doc_id, chash FROM doc_chunks WHERE chash IN ({staged}) GROUP BY chash "
                                 "HAVING COUNT(*)=1").fetchone()
        del corpus[victim["doc_id"]]
        self.folder(corpus)
        sync_folder(st, self.tmp / "docs")
        left = {r[0] for r in st.conn.execute(staged)}
        self.assertNotIn(victim["chash"], left)
        self.assertTrue(left)                            # the rest of the interrupted build is still there to resume

    def test_only_folder_documents_are_deleted_by_a_folder_snapshot(self):
        st, corpus, _ = self.synced(small_corpus(4))
        sync_feed(st, self.feed([ev_upsert("feed-doc", "# F\n\nFrom the feed.", 1)]))
        sync_folder(st, self.tmp / "docs")
        self.assertEqual(st.conn.execute("SELECT deleted FROM docs WHERE doc_id='feed-doc'").fetchone()[0], 0)


class Feed(Base):
    def test_upsert_edit_delete_through_the_feed(self):
        st = self.store()
        sync_feed(st, self.feed([ev_upsert("d1", "# D\n\nFirst version text.", 1)]), embedder_id="hash-v1")
        s = sync_feed(st, self.feed([ev_upsert("d1", "# D\n\nSecond version text.", 2)]))
        self.assertEqual((s["docs_updated"], s["embedded"]), (1, 1))
        s = sync_feed(st, self.feed([ev_delete("d1", 3)]))
        self.assertEqual(s["docs_deleted"], 1)
        self.assertEqual(search(st, "version text", 5), [])

    def test_replaying_the_whole_feed_is_idempotent(self):
        st = self.store()
        events = [ev_upsert("d1", "# D\n\nOne.", 1), ev_upsert("d2", "# E\n\nTwo.", 2), ev_delete("d1", 3)]
        sync_feed(st, self.feed(events), embedder_id="hash-v1")
        fp = verify(st, full=True)
        again = sync_feed(st, self.feed(events))
        self.assertEqual((again["embedded"], again["events_stale"]), (0, 3))
        self.assertTrue(fp["ok"] and verify(st)["ok"])

    def test_out_of_order_and_duplicate_events_never_go_backwards(self):
        st = self.store()
        s = sync_feed(st, self.feed([ev_upsert("d1", "# D\n\nNewer.", 5), ev_upsert("d1", "# D\n\nOlder.", 2),
                                     ev_upsert("d1", "# D\n\nNewer.", 5)]), embedder_id="hash-v1")
        self.assertEqual(s["events_stale"], 2)
        self.assertEqual(st.conn.execute("SELECT text FROM docs WHERE doc_id='d1'").fetchone()[0], "# D\n\nNewer.")

    def test_a_tombstone_blocks_a_late_older_upsert_and_a_newer_one_revives(self):
        st = self.store()
        sync_feed(st, self.feed([ev_upsert("d1", "# D\n\nAlive.", 1), ev_delete("d1", 4)]), embedder_id="hash-v1")
        sync_feed(st, self.feed([ev_upsert("d1", "# D\n\nLate arrival.", 3)]))
        self.assertEqual(search(st, "Late arrival", 5), [])
        s = sync_feed(st, self.feed([ev_upsert("d1", "# D\n\nBack again.", 9)]))
        self.assertEqual(s["docs_revived"], 1)
        self.assertEqual(search(st, "Back again", 1)[0]["text"], "Back again.")

    def test_delete_of_an_unknown_id_leaves_a_tombstone(self):
        st = self.store()
        s = sync_feed(st, self.feed([ev_delete("ghost", 7), ev_upsert("ghost", "# G\n\nTrying.", 5)]), embedder_id="hash-v1")
        self.assertEqual((s["delete_unknown"], s["events_stale"]), (1, 1))

    def test_bad_lines_are_rejected_with_a_reason_and_the_rest_is_applied(self):
        st = self.store()
        s = sync_feed(st, self.feed([
            "{not json", ev_upsert("ok", "# O\n\nGood.", 1),
            {"op": "merge", "id": "x", "ts": "t", "lsn": 1},
            {"op": "upsert", "id": "y", "ts": "t", "lsn": -1, "doc": {"text": "x"}},
            {"op": "upsert", "id": "z", "ts": "t", "lsn": 1},
        ]), embedder_id="hash-v1")
        self.assertEqual(len(s["rejected_events"]), 4)
        self.assertEqual(s["docs_new"], 1)
        self.assertIn("unknown op", s["rejected_events"][1]["reason"])


class AclAtRetrieval(Base):
    def test_no_tenant_sees_only_public_and_tags_open_documents(self):
        corpus = {"pub.md": {"acl": [], "paras": ["# P", "Policy handbook rules."]},
                  "fin.md": {"acl": ["finance"], "paras": ["# F", "Policy budget rules."]},
                  "multi.md": {"acl": ["hr", "legal"], "paras": ["# M", "Policy contract rules."]}}
        st, _, _ = self.synced(corpus)
        docs = lambda t: {h["doc_id"] for h in search(st, "policy rules", 20, t)}  # noqa: E731
        self.assertEqual(docs(set()), {"pub.md"})
        self.assertEqual(docs({"finance"}), {"pub.md", "fin.md"})
        self.assertEqual(docs({"legal"}), {"pub.md", "multi.md"})
        self.assertEqual(docs({"other"}), {"pub.md"})


if __name__ == "__main__":
    unittest.main()
