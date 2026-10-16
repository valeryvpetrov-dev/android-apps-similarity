#!/usr/bin/env python3
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from script import evidence_formatter
from script import pairwise_runner


def _record(*, magnitude: int = 1, status: str = "complete") -> dict:
    record = {
        "source_stage": "pairwise",
        "signal_type": "manifest_filter_delta",
        "ref": "R_manifest_filter_delta",
        "magnitude": magnitude,
        "evidence_role": "evidence_only",
        "score_effect": "none",
        "score_included": False,
        "extraction_status": status,
        "comparison_scope": "direct_component_filter_structure_v1",
        "component_types": ["activity", "activity-alias", "service", "receiver"],
        "added": (
            [
                {
                    "parent_type": "activity",
                    "parent_name": "com.example.Main",
                    "actions": ["android.intent.action.VIEW"],
                    "categories": ["android.intent.category.DEFAULT"],
                    "data": [
                        {"{http://schemas.android.com/apk/res/android}scheme": "https"}
                    ],
                    "attributes": {
                        "{http://schemas.android.com/apk/res/android}priority": "1"
                    },
                    "count": 1,
                }
            ]
            if magnitude
            else []
        ),
        "removed": [],
        "left_sha256": "a" * 64,
        "right_sha256": "b" * 64,
    }

    record.update(classification_status=("unknown" if status != "complete" else "observed" if magnitude else "unchanged"),
                  classification_scope="single_filter_structural_transition_v1",
                  atomic_changes=[])
    if status == "complete" and magnitude:
        record["atomic_changes"] = [{"operator_id": "manifest.filter.add", "before": None,
                                     "after": {key: value for key, value in record["added"][0].items() if key != "count"}}]
    return record


class NamedFilterFormatterIntegrationTest(unittest.TestCase):
    def test_collector_keeps_complete_control_and_failed_record(self) -> None:
        control = _record(magnitude=0)
        failed = _record(magnitude=0, status="failed")
        failed["extraction_error"] = "right: unsupported_filter_child"

        self.assertIn(
            control,
            evidence_formatter.collect_evidence_from_pairwise(
                {
                    "status": "success",
                    "views_used": [],
                    "manifest_filter_delta": control,
                }
            ),
        )
        self.assertEqual(
            evidence_formatter.collect_evidence_from_pairwise(
                {"status": "analysis_failed", "manifest_filter_delta": failed}
            ),
            [failed],
        )

    def test_text_hint_and_final_markdown_show_named_filter_details(self) -> None:
        record = _record()
        rendered = [
            evidence_formatter.format_evidence_as_text([record])[0],
            evidence_formatter.format_hint_from_evidence([record]),
            evidence_formatter.render_single_evidence(record),
            evidence_formatter.evidence_to_markdown_block([record]),
        ]

        for text in rendered:
            self.assertIn("добавлен intent-filter", text.lower())
            self.assertIn("activity com.example.Main", text)
            self.assertIn("android.intent.action.VIEW", text)
            self.assertIn("android.intent.category.DEFAULT", text)
            self.assertIn("scheme", text)
            self.assertIn("priority", text)

    def test_legacy_structural_delta_does_not_claim_edit_operations(self) -> None:
        record = _record()
        record.pop("classification_status")
        record.pop("atomic_changes")
        record["removed"] = [dict(record["added"][0], actions=["old.ACTION"])]
        for text in (evidence_formatter.format_evidence_as_text([record])[0],
                     evidence_formatter.format_hint_from_evidence([record]),
                     evidence_formatter.render_single_evidence(record),
                     evidence_formatter.evidence_to_markdown_block([record])):
            self.assertIn("Тип изменения intent-filter не установлен", text)
            self.assertNotIn("Добавлен intent-filter", text)
            self.assertNotIn("Удалён intent-filter", text)
            self.assertIn("old.ACTION", text)

    def test_control_and_failure_do_not_claim_absence_outside_scope(self) -> None:
        control = evidence_formatter.format_evidence_as_text(
            [_record(magnitude=0)]
        )[0]
        failed_record = _record(magnitude=0, status="failed")
        failed_record["extraction_error"] = "right: unsupported_filter_child"
        failed = evidence_formatter.format_evidence_as_text([failed_record])[0]

        self.assertIn("в заявленной области не изменилась", control)
        self.assertIn("не удалось", failed.lower())
        self.assertNotIn("нет intent-filter", failed.lower())

    def test_positive_delta_has_limit_priority(self) -> None:
        records = [
            {
                "source_stage": "pairwise",
                "signal_type": f"other_{index}",
                "ref": "x",
                "magnitude": 1,
            }
            for index in range(25)
        ]
        records.append(_record())

        lines = evidence_formatter.format_evidence_as_text(records)

        self.assertEqual(len(lines), 20)
        self.assertTrue(any("com.example.Main" in line for line in lines))


class NamedFilterRunnerIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.left = root / "left.apk"
        self.right = root / "right.apk"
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

    def test_regular_and_shortcut_paths_attach_filter_without_score_change(self) -> None:
        with mock.patch.object(
            pairwise_runner,
            "calculate_pair_scores",
            return_value=(0.75, 0.625, ["component"]),
        ), mock.patch.object(
            pairwise_runner,
            "collect_signature_match",
            return_value={"score": 0, "status": "missing"},
        ), mock.patch.object(
            pairwise_runner, "_attach_semantic_multiview_check"
        ), mock.patch.object(
            pairwise_runner,
            "build_packaging_evidence_fields",
            return_value={},
        ), mock.patch.object(
            pairwise_runner, "build_manifest_filter_delta", return_value=_record()
        ) as build_filter:
            regular = self._compute(self.candidate)

        self.assertEqual(
            (
                regular["full_similarity_score"],
                regular["library_reduced_score"],
            ),
            (0.75, 0.625),
        )
        self.assertEqual(regular["manifest_filter_delta"], _record())
        self.assertIn(_record(), regular["evidence"])

        shortcut_candidate = dict(self.candidate)
        shortcut_candidate.update(
            {
                "shortcut_applied": True,
                "shortcut_reason": "high_confidence_signature_match",
                "signature_match": {"score": 1.0, "status": "match"},
                "retrieval_score": 0.93,
            }
        )
        with mock.patch.object(
            pairwise_runner, "build_manifest_filter_delta", return_value=_record()
        ) as shortcut_build_filter:
            shortcut = self._compute(shortcut_candidate)

        build_filter.assert_called_once_with(str(self.left), str(self.right))
        shortcut_build_filter.assert_called_once_with(str(self.left), str(self.right))
        self.assertEqual(
            (
                shortcut["full_similarity_score"],
                shortcut["library_reduced_score"],
            ),
            (0.93, 0.93),
        )
        self.assertIn(_record(), shortcut["evidence"])


if __name__ == "__main__":
    unittest.main()
