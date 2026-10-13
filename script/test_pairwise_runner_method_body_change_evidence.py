"""Основной и короткий пути именованного свидетельства без APK-эксперимента."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pairwise_runner
from test_method_body_change_evidence import METHOD, FP_A, FP_B, views


class PairwiseMethodBodyChangeTests(unittest.TestCase):
    def test_main_path_reuses_extracted_views_without_changing_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            left, right = Path(tmp) / "left.apk", Path(tmp) / "right.apk"
            left.touch()
            right.touch()
            bundles = [{"code": {"same"}, **views({METHOD: fp})} for fp in (FP_A, FP_B)]
            candidate = {"app_a": {"app_id": "left", "apk_path": str(left)},
                         "app_b": {"app_id": "right", "apk_path": str(right)}}
            with mock.patch.object(pairwise_runner, "extract_all_features", side_effect=bundles) as extract, \
                 mock.patch.object(pairwise_runner, "_attach_semantic_multiview_check"), \
                 mock.patch.object(pairwise_runner, "collect_signature_match", return_value={}), \
                 mock.patch.object(pairwise_runner, "build_packaging_evidence_fields", return_value={}):
                result = pairwise_runner._compute_pair_row_with_caches(
                    candidate, selected_layers=["code"], metric="jaccard", threshold=0.1,
                    ins_block_sim_threshold=0.8, ged_timeout_sec=1, processes_count=1,
                    threads_count=1, layer_cache={}, code_cache={}, apk_discovery_cache={},
                )
            self.assertEqual(extract.call_count, 2)
        self.assertEqual(result["full_similarity_score"], 1.0)
        self.assertEqual(result["library_reduced_score"], 1.0)
        self.assertIn("method_body_change_evidence", result)
        self.assertEqual(result["method_body_change_evidence"]["changed_methods"][0]["method_id"], METHOD)
        self.assertEqual(len([x for x in result["evidence"] if x["signal_type"] == "method_body_change"]), 1)

    def test_shortcut_explicitly_reports_unknown_without_extraction(self):
        with mock.patch.object(pairwise_runner, "extract_all_features") as extract:
            result = pairwise_runner._build_shortcut_pair_row(
                {"app_a": "a", "app_b": "b", "retrieval_score": 0.95}, ["code"], 0,
            )
        extract.assert_not_called()
        self.assertIn("method_body_change_evidence", result)
        item = result["method_body_change_evidence"]
        self.assertEqual(item["comparison_status"], "unavailable")
        self.assertEqual(item["extraction_status"], "unknown")
        self.assertFalse(item["absence_claimed"])
        self.assertEqual(item["changed_methods"], [])
        self.assertEqual(result["full_similarity_score"], 0.95)


if __name__ == "__main__":
    unittest.main()
