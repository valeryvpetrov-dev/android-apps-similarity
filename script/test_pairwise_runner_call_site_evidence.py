"""Pairwise передаёт штатные decoded dirs в evidence-only канал вызова."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pairwise_runner
from test_call_site_evidence import CALL, CALLER_CLASS, CALLER_SIGNATURE, _build_pair


class PairwiseCallSiteEvidenceTests(unittest.TestCase):
    def test_main_path_uses_decoded_dirs_without_changing_scores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            decoded_a, decoded_b = _build_pair(
                root,
                ["invoke-direct {p0}, Ljava/lang/Object;-><init>()V", "return-void"],
                ["invoke-direct {p0}, Ljava/lang/Object;-><init>()V", CALL, "return-void"],
            )
            apk_a, apk_b = root / "a.apk", root / "b.apk"
            apk_a.touch()
            apk_b.touch()
            candidate = {
                "app_a": {"app_id": "a", "apk_path": str(apk_a), "decoded_dir": str(decoded_a)},
                "app_b": {"app_id": "b", "apk_path": str(apk_b), "decoded_dir": str(decoded_b)},
            }
            bundles = [{"code": {"same"}}, {"code": {"same"}}]
            with mock.patch.object(pairwise_runner, "extract_all_features", side_effect=bundles), \
                 mock.patch.object(pairwise_runner, "_attach_semantic_multiview_check"), \
                 mock.patch.object(pairwise_runner, "collect_signature_match", return_value={}), \
                 mock.patch.object(pairwise_runner, "build_packaging_evidence_fields", return_value={}):
                result = pairwise_runner._compute_pair_row_with_caches(
                    candidate, selected_layers=["code"], metric="jaccard", threshold=0.1,
                    ins_block_sim_threshold=0.8, ged_timeout_sec=1, processes_count=1,
                    threads_count=1, layer_cache={}, code_cache={}, apk_discovery_cache={},
                )

        self.assertEqual(result["full_similarity_score"], 1.0)
        self.assertEqual(result["library_reduced_score"], 1.0)
        evidence = result["added_call_site_evidence"]
        self.assertEqual(evidence["status"], "success")
        self.assertEqual(evidence["caller"]["class_descriptor"], CALLER_CLASS)
        self.assertEqual(evidence["caller"]["method_signature"], CALLER_SIGNATURE)
        self.assertEqual(
            len([item for item in result["evidence"] if item["signal_type"] == "added_call_site"]),
            1,
        )

    def test_shortcut_reports_unknown_without_scanning(self) -> None:
        with mock.patch.object(pairwise_runner, "build_added_call_site_evidence") as build:
            build.return_value = {"signal_type": "added_call_site", "status": "unknown"}
            result = pairwise_runner._build_shortcut_pair_row(
                {"app_a": "a", "app_b": "b", "retrieval_score": 0.95}, ["code"], 0,
            )
        build.assert_called_once_with(None, None, reason="shortcut_without_decoded_scan")
        self.assertEqual(result["added_call_site_evidence"]["status"], "unknown")
        self.assertEqual(result["full_similarity_score"], 0.95)

    def test_disabled_code_layer_does_not_scan_decoded_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apk_a, apk_b = root / "a.apk", root / "b.apk"
            apk_a.touch()
            apk_b.touch()
            candidate = {
                "app_a": {"app_id": "a", "apk_path": str(apk_a), "decoded_dir": str(root / "decoded-a")},
                "app_b": {"app_id": "b", "apk_path": str(apk_b), "decoded_dir": str(root / "decoded-b")},
            }
            bundles = [{"resource": {"same"}}, {"resource": {"same"}}]
            unknown = {"signal_type": "added_call_site", "status": "unknown"}
            with mock.patch.object(pairwise_runner, "extract_all_features", side_effect=bundles), \
                 mock.patch.object(pairwise_runner, "build_added_call_site_evidence", return_value=unknown) as build, \
                 mock.patch.object(pairwise_runner, "_attach_semantic_multiview_check"), \
                 mock.patch.object(pairwise_runner, "collect_signature_match", return_value={}), \
                 mock.patch.object(pairwise_runner, "build_packaging_evidence_fields", return_value={}):
                result = pairwise_runner._compute_pair_row_with_caches(
                    candidate, selected_layers=["resource"], metric="jaccard", threshold=0.1,
                    ins_block_sim_threshold=0.8, ged_timeout_sec=1, processes_count=1,
                    threads_count=1, layer_cache={}, code_cache={}, apk_discovery_cache={},
                )

        build.assert_called_once_with(None, None, reason="code_layer_not_selected")
        self.assertEqual(result["added_call_site_evidence"]["status"], "unknown")


if __name__ == "__main__":
    unittest.main()
