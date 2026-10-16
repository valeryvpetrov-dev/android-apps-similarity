#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from script import manifest_filter_evidence


ANDROID_NS = "http://schemas.android.com/apk/res/android"
ANDROID_NAME = "{" + ANDROID_NS + "}name"
ANDROID_PRIORITY = "{" + ANDROID_NS + "}priority"


class _FakeApk:
    manifests: dict[str, object] = {}

    def __init__(self, path: str) -> None:
        payload = self.manifests[Path(path).name]
        if isinstance(payload, Exception):
            raise payload
        self.payload = payload

    def is_valid_APK(self) -> bool:
        return bool(self.payload.get("valid_apk", True))

    def get_android_manifest_axml(self) -> object:
        class _Axml:
            def __init__(self, valid: bool) -> None:
                self.valid = valid

            def is_valid(self) -> bool:
                return self.valid

        return _Axml(bool(self.payload.get("valid_axml", True)))

    def get_android_manifest_xml(self) -> ET.Element | None:
        return self.payload.get("manifest")


def _filter(*children: ET.Element, **attributes: str) -> ET.Element:
    node = ET.Element("intent-filter", attributes)
    node.extend(children)
    return node


def _named(tag: str, name: str | None, **attributes: str) -> ET.Element:
    attrs = dict(attributes)
    if name is not None:
        attrs[ANDROID_NAME] = name
    return ET.Element(tag, attrs)


def _data(**attributes: str) -> ET.Element:
    return ET.Element("data", attributes)


def _manifest(*components: ET.Element, package: str = "com.example") -> ET.Element:
    root = ET.Element("manifest", {"package": package})
    application = ET.SubElement(root, "application")
    application.extend(components)
    return root


def _component(tag: str, name: str | None, *filters: ET.Element) -> ET.Element:
    attrs = {} if name is None else {ANDROID_NAME: name}
    node = ET.Element(tag, attrs)
    node.extend(filters)
    return node


class ManifestFilterEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.left = self.root / "left.apk"
        self.right = self.root / "right.apk"
        self.left.write_bytes(b"left-apk")
        self.right.write_bytes(b"right-apk")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _build(self, left: ET.Element, right: ET.Element) -> dict:
        _FakeApk.manifests = {
            "left.apk": {"manifest": left},
            "right.apk": {"manifest": right},
        }
        with mock.patch.object(
            manifest_filter_evidence, "_load_apk_class", return_value=_FakeApk
        ):
            return manifest_filter_evidence.build_manifest_filter_delta(
                self.left, self.right
            )

    def test_atomic_child_changes_preserve_raw_delta_without_claiming_filter_add(self) -> None:
        for tag in ("action", "category", "data"):
            for direction in ("add", "remove"):
                with self.subTest(tag=tag, direction=direction):
                    child = (_data(**{"{" + ANDROID_NS + "}scheme": "https"})
                             if tag == "data" else _named(tag, "extra.NAME"))
                    before = _manifest(_component("activity", ".Main", _filter(_named("action", "a.BASE"))))
                    after = _manifest(_component("activity", ".Main", _filter(_named("action", "a.BASE"), child)))
                    if direction == "remove":
                        before, after = after, before
                    record = self._build(before, after)
                    self.assertEqual(record["classification_status"], "observed")
                    self.assertEqual(len(record["added"]), 1)
                    self.assertEqual(len(record["removed"]), 1)
                    self.assertEqual([x["operator_id"] for x in record["atomic_changes"]],
                                     [f"manifest.filter.{tag}.{direction}"])
                    from script.evidence_formatter import _manifest_filter_description
                    text = _manifest_filter_description(record)
                    self.assertNotIn("Добавлен intent-filter", text)
                    self.assertNotIn("Удалён intent-filter", text)
                    self.assertIn(tag, text)
                    self.assertIn("com.example.Main", text)

    def test_whole_filter_add_and_remove_are_not_child_changes(self) -> None:
        left = _manifest(_component("activity", ".Main"))
        right = _manifest(_component("activity", ".Main", _filter(_named("action", "a.ONE"))))
        for before, after, operation in ((left, right, "add"), (right, left, "remove")):
            record = self._build(before, after)
            self.assertEqual([x["operator_id"] for x in record["atomic_changes"]],
                             [f"manifest.filter.{operation}"])

    def test_move_requires_both_parents_on_both_sides(self) -> None:
        left = _manifest(_component("activity", ".Main", _filter(_named("action", "a.ONE"))),
                         _component("activity", ".Other"))
        right = _manifest(_component("activity", ".Main"),
                          _component("activity", ".Other", _filter(_named("action", "a.ONE"))))
        record = self._build(left, right)
        self.assertEqual(record["atomic_changes"][0]["operator_id"], "manifest.filter.move")
        renamed = self._build(_manifest(_component("activity", ".Main", _filter(_named("action", "a.ONE")))),
                              _manifest(_component("activity", ".Other", _filter(_named("action", "a.ONE")))))
        self.assertEqual(renamed["classification_status"], "unknown")
        self.assertEqual(renamed["atomic_changes"], [])

    def test_duplicates_and_multiple_changes_are_unknown(self) -> None:
        for left_filters, right_filters in ((
            [_filter(_named("action", "a.ONE")), _filter(_named("action", "a.ONE"))],
            [_filter(_named("action", "a.ONE")), _filter(_named("action", "a.ONE"), _named("category", "c.X"))]),
            ([_filter(_named("action", "a.ONE")), _filter(_named("action", "a.TWO"))],
             [_filter(_named("action", "a.ONE"), _named("category", "c.X")),
              _filter(_named("action", "a.TWO"), _named("category", "c.X"))])):
            record = self._build(_manifest(_component("activity", ".Main", *left_filters)),
                                 _manifest(_component("activity", ".Main", *right_filters)))
            self.assertEqual(record["classification_status"], "unknown")
            self.assertEqual(record["atomic_changes"], [])

    def test_replacement_and_compound_changes_remain_unknown(self) -> None:
        left = _manifest(_component("activity", ".Main", _filter(_named("action", "a.ONE"))))
        for right_filter in (
            _filter(_named("action", "a.TWO")),
            _filter(_named("action", "a.ONE"), _named("category", "c.X"),
                    **{ANDROID_PRIORITY: "1"}),
            _filter(_named("action", "a.ONE"), _named("category", "c.X"), _data()),
        ):
            record = self._build(left, _manifest(_component("activity", ".Main", right_filter)))
            self.assertEqual(record["classification_status"], "unknown")
            self.assertEqual(record["atomic_changes"], [])

    def test_duplicate_parent_identity_is_unknown(self) -> None:
        left = _manifest(_component("activity", ".Main", _filter(_named("action", "a.ONE"))),
                         _component("activity", ".Main"))
        right = _manifest(_component("activity", ".Main", _filter(_named("action", "a.ONE"),
                                                                         _named("category", "c.X"))),
                          _component("activity", ".Main"))
        record = self._build(left, right)
        self.assertEqual(record["classification_status"], "unknown")
        self.assertEqual(record["atomic_changes"], [])

    def test_control_and_failed_extraction_have_no_atomic_change(self) -> None:
        control = self._build(_manifest(), _manifest())
        self.assertEqual(control["classification_status"], "unchanged")
        self.assertEqual(control["atomic_changes"], [])
        failed = self._build(_manifest(), _manifest(_component("activity", None, _filter())))
        self.assertEqual(failed["classification_status"], "unknown")
        self.assertEqual(failed["atomic_changes"], [])

    def test_preserves_filter_grouping_and_exact_schema(self) -> None:
        left = _manifest(
            _component(
                "activity",
                ".Main",
                _filter(_named("action", "a.ONE"), _named("category", "c.ONE")),
                _filter(_named("action", "a.TWO")),
            )
        )
        right = _manifest(
            _component(
                "activity",
                ".Main",
                _filter(
                    _named("action", "a.TWO"),
                    _named("category", "c.ONE"),
                    _named("action", "a.ONE"),
                ),
            )
        )

        record = self._build(left, right)

        self.assertEqual(record["source_stage"], "pairwise")
        self.assertEqual(record["signal_type"], "manifest_filter_delta")
        self.assertEqual(record["ref"], "R_manifest_filter_delta")
        self.assertEqual(record["magnitude"], 1)
        self.assertEqual(record["evidence_role"], "evidence_only")
        self.assertEqual(record["score_effect"], "none")
        self.assertIs(record["score_included"], False)
        self.assertEqual(record["extraction_status"], "complete")
        self.assertEqual(
            record["comparison_scope"], "direct_component_filter_structure_v1"
        )
        self.assertEqual(
            record["component_types"],
            ["activity", "activity-alias", "service", "receiver"],
        )
        self.assertEqual(len(record["added"]), 1)
        self.assertEqual(len(record["removed"]), 2)
        self.assertEqual(record["added"][0]["parent_name"], "com.example.Main")
        self.assertEqual(record["added"][0]["actions"], ["a.ONE", "a.TWO"])
        self.assertEqual(record["added"][0]["categories"], ["c.ONE"])
        self.assertEqual(record["added"][0]["data"], [])
        self.assertEqual(record["added"][0]["attributes"], {})
        self.assertEqual(record["added"][0]["count"], 1)
        self.assertEqual(
            record["left_sha256"], hashlib.sha256(b"left-apk").hexdigest()
        )

    def test_child_order_does_not_change_filter(self) -> None:
        left_filter = _filter(
            _named("action", "a.B"),
            _data(**{"{" + ANDROID_NS + "}scheme": "https"}),
            _data(**{"{" + ANDROID_NS + "}host": "example.org"}),
            _named("action", "a.A"),
        )
        right_filter = _filter(
            _named("action", "a.A"),
            _data(**{"{" + ANDROID_NS + "}host": "example.org"}),
            _named("action", "a.B"),
            _data(**{"{" + ANDROID_NS + "}scheme": "https"}),
        )

        record = self._build(
            _manifest(_component("service", "Sync", left_filter)),
            _manifest(_component("service", "Sync", right_filter)),
        )

        self.assertEqual(record["magnitude"], 0)
        self.assertEqual(record["added"], [])
        self.assertEqual(record["removed"], [])
        self.assertEqual(record["classification_status"], "unchanged")
        self.assertEqual(record["atomic_changes"], [])

    def test_duplicate_filters_retain_multiplicity_as_count_delta(self) -> None:
        def manifest_with(count: int) -> ET.Element:
            return _manifest(
                _component(
                    "receiver",
                    "com.custom.ValidName",
                    *[_filter(_named("action", "a.ONE")) for _ in range(count)],
                )
            )

        record = self._build(manifest_with(1), manifest_with(3))

        self.assertEqual(record["removed"], [])
        self.assertEqual(record["added"][0]["count"], 2)
        self.assertEqual(record["added"][0]["parent_name"], "com.custom.ValidName")

    def test_data_and_filter_attribute_mutation_is_remove_plus_add(self) -> None:
        scheme = "{" + ANDROID_NS + "}scheme"
        left_filter = _filter(
            _data(**{scheme: "http"}), **{ANDROID_PRIORITY: "1"}
        )
        right_filter = _filter(
            _data(**{scheme: "https"}), **{ANDROID_PRIORITY: "2"}
        )

        record = self._build(
            _manifest(_component("activity-alias", ".Alias", left_filter)),
            _manifest(_component("activity-alias", ".Alias", right_filter)),
        )

        self.assertEqual(len(record["added"]), 1)
        self.assertEqual(len(record["removed"]), 1)
        self.assertEqual(record["added"][0]["data"], [{scheme: "https"}])
        self.assertEqual(record["added"][0]["attributes"], {ANDROID_PRIORITY: "2"})

    def test_custom_namespace_attributes_are_preserved(self) -> None:
        custom_flag = "{urn:custom}flag"
        custom_value = "{urn:custom}value"
        record = self._build(
            _manifest(),
            _manifest(
                _component(
                    "service",
                    ".Sync",
                    _filter(
                        _data(**{custom_value: "exact"}),
                        **{custom_flag: "yes"},
                    ),
                )
            ),
        )

        self.assertEqual(record["added"][0]["attributes"], {custom_flag: "yes"})
        self.assertEqual(record["added"][0]["data"], [{custom_value: "exact"}])

    def test_reversal_swaps_added_and_removed(self) -> None:
        left = _manifest()
        right = _manifest(
            _component("receiver", ".Boot", _filter(_named("action", "a.BOOT")))
        )
        forward = self._build(left, right)
        reverse = self._build(right, left)

        self.assertEqual(reverse["added"], forward["removed"])
        self.assertEqual(reverse["removed"], forward["added"])

    def test_unsupported_or_malformed_structure_fails(self) -> None:
        cases = {
            "missing_parent_name": _component("activity", None, _filter()),
            "whitespace_parent_name": _component("activity", " .Main ", _filter()),
            "missing_action_name": _component(
                "activity", ".Main", _filter(_named("action", None))
            ),
            "action_extra_attribute": _component(
                "activity",
                ".Main",
                _filter(_named("action", "a.ONE", extra="x")),
            ),
            "unknown_filter_child": _component(
                "activity", ".Main", _filter(ET.Element("unknown"))
            ),
            "uri_group": _component(
                "activity", ".Main", _filter(ET.Element("uri-relative-filter-group"))
            ),
        }
        nested_data = _data()
        ET.SubElement(nested_data, "unexpected")
        cases["nested_data_child"] = _component(
            "activity", ".Main", _filter(nested_data)
        )

        for label, component in cases.items():
            with self.subTest(label=label):
                record = self._build(_manifest(), _manifest(component))
                self.assertEqual(record["extraction_status"], "failed")
                self.assertEqual(record["magnitude"], 0)
                self.assertEqual(record["added"], [])
                self.assertEqual(record["removed"], [])
                self.assertIn("right:", record["extraction_error"])

    def test_invalid_axml_is_not_reported_as_complete_empty_control(self) -> None:
        _FakeApk.manifests = {
            "left.apk": {"manifest": _manifest()},
            "right.apk": {"manifest": _manifest(), "valid_axml": False},
        }
        with mock.patch.object(
            manifest_filter_evidence, "_load_apk_class", return_value=_FakeApk
        ):
            record = manifest_filter_evidence.build_manifest_filter_delta(
                self.left, self.right
            )

        self.assertEqual(record["extraction_status"], "failed")
        self.assertIn("invalid_binary_axml", record["extraction_error"])


if __name__ == "__main__":
    unittest.main()
