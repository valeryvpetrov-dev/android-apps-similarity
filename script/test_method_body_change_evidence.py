"""Именованное свидетельство изменения тела без вывода о полноте извлечения."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pairwise_runner
import evidence_formatter


METHOD = "Lcom/phd/manifestcases/AlternateActivity;-><init>()V"
FP_A = "B:0123456789abcdef"
FP_B = "B:fedcba9876543210"


def views(methods, mode="v4", **spec):
    return {"code_" + mode: {
        "mode": mode, "method_fingerprints": methods,
        "total_methods": len(methods), **spec,
    }}


class MethodBodyChangeEvidenceTests(unittest.TestCase):
    def compare(self, left, right, selected=None):
        builder = getattr(pairwise_runner, "build_method_body_change_evidence", None)
        self.assertTrue(callable(builder), "Отсутствует канал изменения тела метода")
        return builder(left, right, ["code"] if selected is None else selected)

    def test_names_same_signature_with_changed_fingerprint(self):
        result = self.compare(views({METHOD: FP_A}), views({METHOD: FP_B}))
        self.assertEqual(result["changed_methods"], [{
            "method_id": METHOD, "left_fingerprint": FP_A,
            "right_fingerprint": FP_B, "backend": "B",
        }])
        self.assertEqual(result["representation"], "code_v4")
        self.assertEqual(result.get("representation_parameters"), {})
        self.assertEqual(result["compared_method_count"], 1)
        self.assertEqual(result["extraction_status"], "unknown")
        self.assertFalse(result["absence_claimed"])
        self.assertFalse(result["score_included"])
        self.assertEqual(result["score_effect"], "none")

    def test_added_removed_and_renamed_methods_are_not_body_changes(self):
        result = self.compare(views({METHOD: FP_A}), views({"Lrenamed/A;->x()V": FP_B}))
        self.assertEqual(result["changed_methods"], [])
        self.assertEqual(result["compared_method_count"], 0)
        self.assertFalse(result["absence_claimed"])

    def test_equal_fingerprints_do_not_claim_unchanged_code(self):
        result = self.compare(views({METHOD: FP_A}), views({METHOD: FP_A}))
        self.assertEqual(result["changed_methods"], [])
        text = evidence_formatter.format_hint_from_evidence([result])
        self.assertIn("В сравниваемых отпечатках методов различия не найдены", text)
        self.assertNotIn("код не измен", text.lower())

    def test_missing_or_unavailable_input_never_means_absence(self):
        for right in ({}, views({}, mode="v4_unavailable"), views({})):
            with self.subTest(right=right):
                result = self.compare(views({METHOD: FP_A}), right)
                self.assertEqual(result["comparison_status"], "unavailable")
                self.assertEqual(result["changed_methods"], [])
                self.assertFalse(result["absence_claimed"])
                self.assertTrue(result["reason"])

    def test_different_representation_or_backend_is_not_body_change(self):
        for right in (views({METHOD: FP_B}, mode="v4_shingled"), views({METHOD: "S:fedcba9876543210"})):
            with self.subTest(right=right):
                result = self.compare(views({METHOD: FP_A}), right)
                self.assertEqual(result["changed_methods"], [])
                self.assertEqual(result["compared_method_count"], 0)

    def test_different_parameters_are_not_compared(self):
        result = self.compare(
            views({METHOD: FP_A}, mode="v4_shingled", shingle_size=3),
            views({METHOD: FP_B}, mode="v4_shingled", shingle_size=4),
        )
        self.assertEqual(result["comparison_status"], "unavailable")
        self.assertEqual(result["changed_methods"], [])

    def test_unknown_shingle_parameters_are_not_assumed(self):
        result = self.compare(
            views({METHOD: FP_A}, mode="v4_shingled"),
            views({METHOD: FP_B}, mode="v4_shingled"),
        )
        self.assertEqual(result["comparison_status"], "unavailable")

    def test_explicit_matching_shingle_parameters_are_reported(self):
        result = self.compare(
            views({METHOD: FP_A}, mode="v4_shingled", shingle_size=4),
            views({METHOD: FP_B}, mode="v4_shingled", shingle_size=4),
        )
        self.assertEqual(result["changed_methods"][0]["method_id"], METHOD)
        self.assertEqual(result.get("representation_parameters"), {"shingle_size": 4})

    def test_explicit_failure_and_malformed_fingerprints_are_not_compared(self):
        for right in (views({METHOD: FP_B}, extraction_status="failed"),
                      views({METHOD: "B:not-a-fingerprint"})):
            with self.subTest(right=right):
                result = self.compare(views({METHOD: FP_A}), right)
                self.assertEqual(result["comparison_status"], "unavailable")
                self.assertEqual(result["changed_methods"], [])

    def test_common_v4_used_when_only_one_shingled_view_is_available(self):
        left = views({METHOD: FP_A}, mode="v4_shingled") | views({METHOD: FP_A})
        result = self.compare(left, views({METHOD: FP_B}))
        self.assertEqual(result["representation"], "code_v4")
        self.assertEqual(result["changed_methods"][0]["method_id"], METHOD)

    def test_disabled_code_layer_does_not_report_changes(self):
        result = self.compare(views({METHOD: FP_A}), views({METHOD: FP_B}), ["resource"])
        self.assertEqual(result["comparison_status"], "unavailable")
        self.assertEqual(result["changed_methods"], [])

    def test_formatter_names_method_in_text_hint_and_markdown(self):
        result = self.compare(views({METHOD: FP_A}), views({METHOD: FP_B}))
        items = evidence_formatter.collect_evidence_from_pairwise({"method_body_change_evidence": result})
        self.assertEqual(items, [result])
        self.assertIn(METHOD, " ".join(evidence_formatter.format_evidence_as_text(items)))
        self.assertIn(METHOD, evidence_formatter.format_hint_from_evidence(items))
        markdown = evidence_formatter.render_single_evidence(result)
        self.assertIn("&lt;init&gt;()V", markdown)
        self.assertNotIn("<init>", markdown)

    def test_markdown_escapes_identifier_without_changing_plain_text(self):
        method_id = "Lexample/A&B|C;-><init>()V"
        result = self.compare(views({method_id: FP_A}), views({method_id: FP_B}))
        markdown = evidence_formatter.render_single_evidence(result)
        self.assertIn("Lexample/A&amp;B&#124;C;-&gt;&lt;init&gt;()V", markdown)
        self.assertEqual(markdown.count("|"), 5)
        self.assertIn(method_id, evidence_formatter.format_hint_from_evidence([result]))
        self.assertEqual(result["changed_methods"][0]["method_id"], method_id)


if __name__ == "__main__":
    unittest.main()
