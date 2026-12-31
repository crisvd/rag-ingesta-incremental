import unittest

from helpers import Base  # noqa: F401  (sets sys.path)
from ragsync import chunking
from ragsync.embedders import get_embedder, quantize, unpack, pack
from ragsync.faults import Faults, InjectedCrash
from ragsync.sources import parse_doc


class Chunking(unittest.TestCase):
    def test_paragraphs_and_stable_hash(self):
        a = chunking.chunks_of("# T\n\nfirst para.\n\nsecond para.")
        self.assertEqual([t for _, t in a], ["# T", "first para.", "second para."])
        self.assertEqual(a, chunking.chunks_of("# T\r\n\r\nfirst para.   \r\n\r\nsecond para.\r\n"))

    def test_same_paragraph_same_id_wherever_it_is(self):
        before = {h for h, _ in chunking.chunks_of("A.\n\nB.\n\nC.")}
        after = {h for h, _ in chunking.chunks_of("NEW.\n\nA.\n\nB.\n\nC.")}
        self.assertEqual(len(after - before), 1)  # only the inserted paragraph is new

    def test_long_paragraph_is_split_under_the_limit(self):
        text = " ".join(f"Sentence number {i} is here." for i in range(100))
        parts = chunking.split(text)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= chunking.MAX_CHARS for p in parts))
        self.assertEqual(" ".join(parts), text)

    def test_unbroken_text_is_hard_split(self):
        parts = chunking.split("x" * 2000)
        self.assertTrue(all(len(p) <= chunking.MAX_CHARS for p in parts))
        self.assertEqual("".join(parts), "x" * 2000)

    def test_empty_text_has_no_chunks(self):
        self.assertEqual(chunking.split(" \n\n \n"), [])


class Embedders(unittest.TestCase):
    def test_deterministic_unit_norm_and_counted(self):
        e = get_embedder("hash-v1")
        v1 = e.embed(["the quick brown fox"])[0]
        v2 = get_embedder("hash-v1").embed(["the quick brown fox"])[0]
        self.assertEqual(v1, v2)
        self.assertAlmostEqual(sum(x * x for x in v1), 1.0, places=9)
        e.embed(["a", "bb"])
        self.assertEqual((e.calls, e.chars), (3, 19 + 3))

    def test_versions_differ_and_quantisation_is_stable(self):
        a = get_embedder("hash-v1").embed(["same text"])[0]
        b = get_embedder("hash-v2").embed(["same text"])[0]
        self.assertNotEqual(len(a), len(b))
        q = quantize(a)
        self.assertEqual(unpack(pack(q)), q)

    def test_unknown_embedder(self):
        with self.assertRaises(ValueError):
            get_embedder("gpt-9000")


class Misc(unittest.TestCase):
    def test_front_matter_acl(self):
        body, acl = parse_doc("---\nacl: finance, hr\n---\nHello\n")
        self.assertEqual((body, acl), ("Hello\n", ("finance", "hr")))
        self.assertEqual(parse_doc("no front matter")[1], ())

    def test_acl_survives_a_bom_and_stray_whitespace(self):
        for raw in ("\ufeff---\nacl: hr\n---\nx\n", "--- \nacl: hr\n---\nx\n", "---\nacl: hr\n--- \nx\n",
                    "\n---\nacl: hr\n---\nx\n", "---\r\nacl: hr\r\n---\r\nx\r\n"):
            self.assertEqual(parse_doc(raw), ("x\n", ("hr",)), repr(raw))
        self.assertEqual(parse_doc("---\nacl: hr\n---"), ("", ("hr",)))    # no newline after the closing fence

    def test_front_matter_that_cannot_be_read_is_refused_not_public(self):
        for raw in ("---\nacl: hr\nno closing fence", "---\nacl: hr\n----\nx", "---\nacl:\n  - hr\n---\nx"):
            with self.assertRaises(ValueError, msg=repr(raw)):
                parse_doc(raw)

    def test_fault_fires_on_the_nth_hit_only(self):
        f = Faults("mid_embed", after=2)
        f.hit("mid_embed")
        f.hit("other")
        with self.assertRaises(InjectedCrash):
            f.hit("mid_embed")
        f.hit("mid_embed")  # third hit: already past, no second crash

    def test_unknown_fault_point_is_rejected(self):
        with self.assertRaises(ValueError):
            Faults("nowhere")


if __name__ == "__main__":
    unittest.main()
