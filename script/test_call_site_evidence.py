"""Точный адрес единственного добавленного вызова в декодированных APK."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import call_site_evidence
import evidence_formatter


CALLER_CLASS = "Lcom/example/AlternateActivity;"
CALLER_SIGNATURE = "<init>()V"
CALLEE_CLASS = "Lcom/example/Payload;"
CALLEE_SIGNATURE = "observe()V"
CALL = "invoke-static {{}}, {}->{}".format(CALLEE_CLASS, CALLEE_SIGNATURE)


def _method(class_descriptor: str, signature: str, instructions: list[str]) -> str:
    return "\n".join(
        [
            ".class public {}".format(class_descriptor),
            ".super Ljava/lang/Object;",
            "",
            ".method public {}".format(signature),
            "    .locals 2",
            *["    {}".format(line) for line in instructions],
            ".end method",
            "",
        ]
    )


def _write_class(
    decoded: Path,
    class_descriptor: str,
    signature: str,
    instructions: list[str],
    dex_dir: str = "smali",
) -> None:
    relative = class_descriptor[1:-1] + ".smali"
    target = decoded / dex_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_method(class_descriptor, signature, instructions), encoding="utf-8")


def _build_pair(
    root: Path,
    left_instructions: list[str],
    right_instructions: list[str],
) -> tuple[Path, Path]:
    left, right = root / "left", root / "right"
    _write_class(left, CALLER_CLASS, CALLER_SIGNATURE, left_instructions)
    _write_class(right, CALLER_CLASS, CALLER_SIGNATURE, right_instructions)
    for decoded in (left, right):
        _write_class(decoded, CALLEE_CLASS, CALLEE_SIGNATURE, ["return-void"])
    return left, right


class AddedCallSiteEvidenceTests(unittest.TestCase):
    def compare(self, left: Path | str | None, right: Path | str | None) -> dict:
        return call_site_evidence.build_added_call_site_evidence(left, right)

    def test_finds_exact_added_call_without_journal_or_test_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            left, right = _build_pair(
                Path(tmp),
                [
                    "invoke-direct {p0}, Ljava/lang/Object;-><init>()V",
                    "return-void",
                ],
                [
                    "invoke-direct {p0}, Ljava/lang/Object;-><init>()V",
                    CALL,
                    "return-void",
                ],
            )
            result = self.compare(left, right)

        self.assertEqual(result["schema_version"], "added-call-site-evidence-v1")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["change_type"], "added_call")
        self.assertEqual(result["caller"], {
            "dex_entry": "classes.dex",
            "class_descriptor": CALLER_CLASS,
            "method_signature": CALLER_SIGNATURE,
        })
        self.assertEqual(result["instruction"], {
            "instruction_index": 1,
            "index_basis": "decoded_smali_executable_instruction_index_0_based",
            "canonical_smali": CALL,
        })
        self.assertEqual(result["callee"], {
            "dex_entry": "classes.dex",
            "class_descriptor": CALLEE_CLASS,
            "method_signature": CALLEE_SIGNATURE,
        })
        self.assertEqual(result["magnitude"], 1.0)
        self.assertEqual(result["extraction_status"], "unknown")
        self.assertEqual(result["score_effect"], "none")
        self.assertFalse(result["score_included"])
        self.assertFalse(result["absence_claimed"])

    def test_labels_comments_directives_and_payload_do_not_shift_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            left, right = _build_pair(
                Path(tmp),
                [
                    ":start",
                    "# before the constructor",
                    ".line 7",
                    ".local v0, \"value\":I",
                    "invoke-direct {p0}, Ljava/lang/Object;-><init>()V # inline",
                    "packed-switch v0, :payload",
                    "return-void",
                    ":payload",
                    ".packed-switch 0x0",
                    "    :case_0",
                    ".end packed-switch",
                ],
                [
                    ":start",
                    ".line 99",
                    ".local v0, \"renamed\":I",
                    "invoke-direct {p0}, Ljava/lang/Object;-><init>()V",
                    CALL,
                    "packed-switch v0, :payload",
                    "return-void",
                    ":payload",
                    ".packed-switch 0x0",
                    "    :case_0",
                    ".end packed-switch",
                ],
            )
            result = self.compare(left, right)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["instruction"]["instruction_index"], 1)

    def test_method_annotation_is_unknown_instead_of_fake_instruction_index(self) -> None:
        annotation = [
            ".annotation runtime Lcom/example/Marker;",
            "value = \"x\"",
            ".end annotation",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            left, right = _build_pair(
                Path(tmp),
                [*annotation, "return-void"],
                [*annotation, CALL, "return-void"],
            )
            result = self.compare(left, right)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "unsupported_method_annotation")
        self.assertIsNone(result["instruction"])

    def test_identical_methods_are_bounded_no_change_without_absence_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            instructions = ["const/4 v0, 0x0", "return-void"]
            left, right = _build_pair(Path(tmp), instructions, instructions)
            result = self.compare(left, right)

        self.assertEqual(result["status"], "no_change")
        self.assertEqual(result["reason"], "added_call_not_found_in_compared_instruction_sequences")
        self.assertEqual(result["extraction_status"], "unknown")
        self.assertFalse(result["absence_claimed"])
        self.assertIsNone(result["caller"])
        self.assertIsNone(result["instruction"])
        self.assertIsNone(result["callee"])

    def test_replacement_deletion_move_and_operand_change_are_unknown(self) -> None:
        cases = [
            (["const/4 v0, 0x0", "return-void"], ["const/4 v1, 0x1", "return-void"]),
            ([CALL, "return-void"], ["return-void"]),
            ([CALL, "const/4 v0, 0x0", "return-void"], ["const/4 v0, 0x0", CALL, "return-void"]),
            (["const/4 v0, 0x0", "return-void"], ["const/4 v1, 0x1", CALL, "return-void"]),
            (["invoke-static {{v0}}, {}->{}".format(CALLEE_CLASS, CALLEE_SIGNATURE), "return-void"],
             ["invoke-static {{v1}}, {}->{}".format(CALLEE_CLASS, CALLEE_SIGNATURE), "return-void"]),
        ]
        for left_instructions, right_instructions in cases:
            with self.subTest(right=right_instructions), tempfile.TemporaryDirectory() as tmp:
                left, right = _build_pair(Path(tmp), left_instructions, right_instructions)
                result = self.compare(left, right)
                self.assertEqual(result["status"], "unknown")
                self.assertIsNone(result["caller"])

    def test_added_or_removed_method_identifier_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            left, right = _build_pair(root, ["return-void"], ["return-void"])
            _write_class(right, "Lcom/example/Extra;", "run()V", ["return-void"])
            result = self.compare(left, right)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "method_identifier_set_changed")

    def test_method_move_between_dex_entries_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            left, right = root / "left", root / "right"
            _write_class(left, CALLER_CLASS, CALLER_SIGNATURE, ["return-void"])
            _write_class(right, CALLER_CLASS, CALLER_SIGNATURE, [CALL, "return-void"], "smali_classes2")
            for decoded in (left, right):
                _write_class(decoded, CALLEE_CLASS, CALLEE_SIGNATURE, ["return-void"])
            result = self.compare(left, right)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "method_dex_entry_changed")

    def test_repeated_insert_position_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            left, right = _build_pair(Path(tmp), [CALL, "return-void"], [CALL, CALL, "return-void"])
            result = self.compare(left, right)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "ambiguous_insertion_position")

    def test_ambiguous_callee_declaration_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            left, right = _build_pair(Path(tmp), ["return-void"], [CALL, "return-void"])
            _write_class(right, CALLEE_CLASS, CALLEE_SIGNATURE, ["return-void"], "smali_classes2")
            result = self.compare(left, right)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "callee_declaration_not_unique")
        self.assertIsNone(result["instruction"])

    def test_callee_duplicate_in_classes10_is_not_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            left, right = _build_pair(Path(tmp), ["return-void"], [CALL, "return-void"])
            _write_class(right, CALLEE_CLASS, CALLEE_SIGNATURE, ["return-void"], "smali_classes10")
            result = self.compare(left, right)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "callee_declaration_not_unique")

    def test_caller_duplicate_in_classes10_is_not_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            left, right = _build_pair(Path(tmp), ["return-void"], [CALL, "return-void"])
            _write_class(
                right,
                CALLER_CLASS,
                CALLER_SIGNATURE,
                [CALL, "return-void"],
                "smali_classes10",
            )
            result = self.compare(left, right)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "caller_declaration_not_unique")

    def test_unique_insertion_scan_does_not_slice_sequences(self) -> None:
        class NoSliceSequence:
            def __init__(self, values):
                self.values = tuple(values)

            def __len__(self):
                return len(self.values)

            def __getitem__(self, key):
                if isinstance(key, slice):
                    raise AssertionError("insertion scan must stay linear and avoid slices")
                return self.values[key]

        left = NoSliceSequence(("a", "b", "c"))
        right = NoSliceSequence(("a", "b", CALL, "c"))
        self.assertEqual(call_site_evidence._unique_insertion(left, right), (2, CALL))

    def test_missing_empty_and_malformed_input_are_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty = root / "empty"
            empty.mkdir()
            malformed = root / "malformed"
            target = malformed / "smali" / "Bad.smali"
            target.parent.mkdir(parents=True)
            target.write_text(".class public LBad;\n.method public bad()V\nreturn-void\n", encoding="utf-8")
            for left, right in ((None, empty), (empty, empty), (malformed, malformed)):
                with self.subTest(left=left, right=right):
                    result = self.compare(left, right)
                    self.assertEqual(result["status"], "unknown")
                    self.assertEqual(result["extraction_status"], "unknown")
                    self.assertIsNone(result["caller"])

    def test_plain_and_markdown_formatters_expose_exact_address_safely(self) -> None:
        record = {
            "schema_version": "added-call-site-evidence-v1",
            "source_stage": "pairwise",
            "signal_type": "added_call_site",
            "ref": "R_added_call_site",
            "role": "evidence_only",
            "evidence_role": "evidence_only",
            "score_effect": "none",
            "score_included": False,
            "extraction_status": "observed",
            "absence_claimed": False,
            "magnitude": 1.0,
            "status": "success",
            "change_type": "added_call",
            "reason": None,
            "completeness": "bounded",
            "caller": {"dex_entry": "classes.dex", "class_descriptor": "Lexample/A&B|C;", "method_signature": "<init>()V"},
            "instruction": {"instruction_index": 1, "index_basis": "decoded_smali_executable_instruction_index_0_based", "canonical_smali": "invoke-static {}, Lexample/Payload;->observe()V"},
            "callee": {"dex_entry": "classes2.dex", "class_descriptor": "Lexample/Payload;", "method_signature": "observe()V"},
        }
        pair_items = evidence_formatter.collect_evidence_from_pairwise({"added_call_site_evidence": record})
        self.assertEqual(pair_items, [record])
        plain = evidence_formatter.format_evidence_as_text(pair_items)[0]
        self.assertIn("classes.dex:Lexample/A&B|C;-><init>()V", plain)
        self.assertIn("индекс инструкции 1 (от нуля в декодированном smali)", plain)
        self.assertIn("classes2.dex:Lexample/Payload;->observe()V", plain)
        markdown = evidence_formatter.render_single_evidence(record)
        self.assertIn("A&amp;B&#124;C", markdown)
        self.assertIn("&lt;init&gt;", markdown)
        self.assertEqual(markdown.count("|"), 5)

        no_change = dict(record, status="no_change", magnitude=0.0, caller=None, instruction=None, callee=None)
        self.assertEqual(
            evidence_formatter.format_hint_from_evidence([no_change]),
            "В сравниваемых последовательностях инструкций добавленный вызов не найден",
        )


if __name__ == "__main__":
    unittest.main()
