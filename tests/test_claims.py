"""The numbers in the README are asserted here: if the cost or equivalence changes, CI fails until the
report and the README are regenerated and reviewed."""
import json
import unittest

from helpers import ROOT  # noqa: F401
from ragsync.evaluate import run_evaluation


class Claims(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = run_evaluation(300, 7)

    def test_committed_report_matches_a_fresh_run(self):
        committed = json.loads((ROOT / "reports" / "evaluation.json").read_text(encoding="utf-8"))
        self.assertEqual(committed, self.result)

    def test_every_scenario_ends_in_the_same_index_as_a_full_rebuild(self):
        for s in self.result["scenarios"]:
            self.assertTrue(s["equivalent_index"] and s["equivalent_topk"] and s["verify_ok"], s["name"])

    def test_no_scenario_returns_stale_text(self):
        self.assertTrue(all(s["stale_hits"] == 0 for s in self.result["scenarios"]))
        self.assertGreater(sum(s["stale_probed"] for s in self.result["scenarios"]), 50)

    def test_local_edits_are_almost_free_and_mass_rewrites_are_not(self):
        by = {s["name"].split(" ")[0]: s for s in self.result["scenarios"]}
        for k in ("no_change", "delete", "rename", "acl_change"):
            self.assertEqual(by[k]["incremental_embeds"], 0, k)
        self.assertEqual(by["small_edit"]["incremental_embeds"], 10)
        self.assertEqual(by["insert_top"]["incremental_embeds"], 30)
        self.assertGreater(by["rewrite_half"]["incremental_embeds"] / by["rewrite_half"]["full_rebuild_embeds"], 0.4)

    def test_model_change_costs_a_full_rebuild_and_rollback_is_free(self):
        m = self.result["model_change"]
        self.assertEqual(m["rebuild_embeds"], m["full_rebuild_embeds_new_model"])
        self.assertEqual(m["rollback_embeds"], 0)


if __name__ == "__main__":
    unittest.main()
