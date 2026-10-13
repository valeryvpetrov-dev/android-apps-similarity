#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from script import evidence_formatter
from script import pairwise_runner


def _record(*, magnitude: float = 1.0, status: str = "complete") -> dict:
    record = {
        "source_stage": "pairwise",
        "signal_type": "manifest_permission_delta",
        "ref": "R_manifest_permission_delta",
        "magnitude": magnitude,
        "evidence_role": "evidence_only",
        "score_effect": "none",
        "score_included": False,
        "extraction_status": status,
        "permission_elements": ["uses-permission", "uses-permission-sdk-23"],
        "added": ["android.permission.VIBRATE"] if magnitude else [],
        "removed": [],
        "left_sha256": "a" * 64,
        "right_sha256": "b" * 64,
    }
    if status == "failed":
        record["extraction_error"] = "right: invalid_binary_axml"
    return record


class NamedPermissionFormatterIntegrationTest(unittest.TestCase):
    def test_collects_permission_delta_for_success_and_failed_pair(self) -> None:
        complete = _record()
        failed = _record(magnitude=0.0, status="failed")

        self.assertIn(
            complete,
            evidence_formatter.collect_evidence_from_pairwise(
                {
                    "status": "success",
                    "views_used": [],
                    "manifest_permission_delta": complete,
                }
            ),
        )
        self.assertEqual(
            evidence_formatter.collect_evidence_from_pairwise(
                {
                    "status": "analysis_failed",
                    "manifest_permission_delta": failed,
                }
            ),
            [failed],
        )

    def test_text_hint_and_final_markdown_name_exact_permission(self) -> None:
        record = _record()

        line = evidence_formatter.format_evidence_as_text([record])[0]
        hint = evidence_formatter.format_hint_from_evidence([record])
        row = evidence_formatter.render_single_evidence(record)
        markdown = evidence_formatter.evidence_to_markdown_block([record])

        for rendered in (line, hint, row, markdown):
            self.assertIn(
                "Добавлены имена запрошенных разрешений",
                rendered,
            )
            self.assertIn("android.permission.VIBRATE", rendered)
        self.assertNotIn("предоставлен", markdown.lower())
        self.assertNotIn("полный манифест", markdown.lower())

    def test_control_and_failure_wording_are_explicit(self) -> None:
        unchanged = evidence_formatter.format_evidence_as_text(
            [_record(magnitude=0.0)]
        )[0]
        failed = evidence_formatter.format_evidence_as_text(
            [_record(magnitude=0.0, status="failed")]
        )[0]

        self.assertIn(
            "Набор имён запрошенных разрешений не изменился",
            unchanged,
        )
        self.assertIn("не удалось", failed.lower())

    def test_permission_delta_is_not_cut_by_default_limit(self) -> None:
        records = [
            {
                "source_stage": "pairwise",
                "signal_type": "other_{}".format(index),
                "ref": "other",
                "magnitude": 1.0,
            }
            for index in range(25)
        ]
        records.append(_record())

        lines = evidence_formatter.format_evidence_as_text(records)

        self.assertEqual(len(lines), 20)
        self.assertTrue(
            any("android.permission.VIBRATE" in line for line in lines)
        )


class NamedPermissionRunnerIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.left = self.root / "left.apk"
        self.right = self.root / "right.apk"
        self.left.write_bytes(b"left")
        self.right.write_bytes(b"right")
        self.candidate = {
            "app_a": {"app_id": "A", "apk_path": str(self.left)},
            "app_b": {"app_id": "B", "apk_path": str(self.right)},
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _compute(self, candidate: dict) -> dict:
        return pairwise_runner._compute_pair_row_with_caches(
            candidate=candidate,
            selected_layers=["component"],
            metric="jaccard",
            threshold=0.5,
            ins_block_sim_threshold=0.8,
            ged_timeout_sec=1,
            processes_count=1,
            threads_count=1,
            layer_cache={},
            code_cache={},
            apk_discovery_cache={},
        )

    def test_normal_path_adds_delta_without_changing_scores(self) -> None:
        with mock.patch.object(
            pairwise_runner,
            "calculate_pair_scores",
            return_value=(0.75, 0.625, ["component"]),
        ), mock.patch.object(
            pairwise_runner,
            "collect_signature_match",
            return_value={"score": 0.0, "status": "missing"},
        ), mock.patch.object(
            pairwise_runner,
            "_attach_semantic_multiview_check",
        ), mock.patch.object(
            pairwise_runner,
            "build_packaging_evidence_fields",
            return_value={},
        ), mock.patch.object(
            pairwise_runner,
            "build_manifest_permission_delta",
            return_value=_record(),
        ) as build_delta:
            row = self._compute(self.candidate)

        build_delta.assert_called_once_with(str(self.left), str(self.right))
        self.assertEqual(row["full_similarity_score"], 0.75)
        self.assertEqual(row["library_reduced_score"], 0.625)
        self.assertEqual(row["manifest_permission_delta"], _record())
        self.assertIn(_record(), row["evidence"])

    def test_shortcut_path_adds_delta_without_changing_score(self) -> None:
        candidate = dict(self.candidate)
        candidate.update(
            {
                "shortcut_applied": True,
                "shortcut_reason": "high_confidence_signature_match",
                "signature_match": {"score": 1.0, "status": "match"},
                "retrieval_score": 0.93,
            }
        )
        with mock.patch.object(
            pairwise_runner,
            "build_manifest_permission_delta",
            return_value=_record(),
        ) as build_delta:
            row = self._compute(candidate)

        build_delta.assert_called_once_with(str(self.left), str(self.right))
        self.assertEqual(row["full_similarity_score"], 0.93)
        self.assertEqual(row["library_reduced_score"], 0.93)
        self.assertIn(_record(), row["evidence"])


if __name__ == "__main__":
    unittest.main()
