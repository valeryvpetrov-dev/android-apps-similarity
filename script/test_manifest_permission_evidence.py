#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from script import manifest_permission_evidence


ANDROID_NS = "http://schemas.android.com/apk/res/android"
ANDROID_NAME = "{" + ANDROID_NS + "}name"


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


def _manifest(*children: ET.Element) -> ET.Element:
    root = ET.Element("manifest", {"package": "com.example"})
    root.extend(children)
    return root


def _permission(
    name: str | None,
    *,
    tag: str = "uses-permission",
    name_attribute: str = ANDROID_NAME,
    **attributes: str,
) -> ET.Element:
    attrs = dict(attributes)
    if name is not None:
        attrs[name_attribute] = name
    return ET.Element(tag, attrs)


class ManifestPermissionEvidenceTest(unittest.TestCase):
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
            manifest_permission_evidence,
            "_load_apk_class",
            return_value=_FakeApk,
        ):
            return manifest_permission_evidence.build_manifest_permission_delta(
                self.left,
                self.right,
            )

    def test_reports_directed_sorted_unique_requested_permission_names(self) -> None:
        left = _manifest(
            _permission("android.permission.CAMERA"),
            _permission("android.permission.INTERNET"),
            _permission("android.permission.CAMERA"),
        )
        right = _manifest(
            _permission("android.permission.VIBRATE"),
            _permission(
                "android.permission.ACCESS_FINE_LOCATION",
                tag="uses-permission-sdk-23",
            ),
            _permission("android.permission.VIBRATE"),
        )

        record = self._build(left, right)

        self.assertEqual(record["source_stage"], "pairwise")
        self.assertEqual(record["signal_type"], "manifest_permission_delta")
        self.assertEqual(record["ref"], "R_manifest_permission_delta")
        self.assertEqual(record["magnitude"], 1.0)
        self.assertEqual(record["evidence_role"], "evidence_only")
        self.assertEqual(record["score_effect"], "none")
        self.assertIs(record["score_included"], False)
        self.assertEqual(record["extraction_status"], "complete")
        self.assertEqual(
            record["permission_elements"],
            ["uses-permission", "uses-permission-sdk-23"],
        )
        self.assertEqual(
            record["added"],
            [
                "android.permission.ACCESS_FINE_LOCATION",
                "android.permission.VIBRATE",
            ],
        )
        self.assertEqual(
            record["removed"],
            ["android.permission.CAMERA", "android.permission.INTERNET"],
        )
        self.assertEqual(record["left_sha256"], hashlib.sha256(b"left-apk").hexdigest())
        self.assertEqual(
            record["right_sha256"],
            hashlib.sha256(b"right-apk").hexdigest(),
        )

    def test_control_ignores_non_name_attributes_and_element_variant(self) -> None:
        left = _manifest(
            _permission("android.permission.CAMERA", maxSdkVersion="22"),
        )
        right = _manifest(
            _permission(
                "android.permission.CAMERA",
                tag="uses-permission-sdk-23",
                usesPermissionFlags="neverForLocation",
            ),
        )

        record = self._build(left, right)

        self.assertEqual(record["magnitude"], 0.0)
        self.assertEqual(record["added"], [])
        self.assertEqual(record["removed"], [])

    def test_excludes_declarations_nested_elements_and_wrong_namespace(self) -> None:
        nested = ET.Element("application")
        nested.append(_permission("android.permission.NESTED"))
        right = _manifest(
            _permission("com.example.CUSTOM", tag="permission"),
            nested,
            _permission(
                "android.permission.WRONG_NAMESPACE",
                tag="{urn:wrong}uses-permission",
            ),
        )

        record = self._build(_manifest(), right)

        self.assertEqual(record["extraction_status"], "complete")
        self.assertEqual(record["magnitude"], 0.0)
        self.assertEqual(record["added"], [])

    def test_missing_android_name_fails_instead_of_becoming_absence(self) -> None:
        record = self._build(_manifest(), _manifest(_permission(None)))

        self.assertEqual(record["extraction_status"], "failed")
        self.assertEqual(record["magnitude"], 0.0)
        self.assertEqual(record["added"], [])
        self.assertEqual(record["removed"], [])
        self.assertIn("missing_android_name", record["extraction_error"])

    def test_whitespace_in_android_name_fails_without_silent_normalization(
        self,
    ) -> None:
        for invalid_name in ("   ", " android.permission.CAMERA "):
            with self.subTest(invalid_name=invalid_name):
                record = self._build(
                    _manifest(),
                    _manifest(_permission(invalid_name)),
                )

                self.assertEqual(record["extraction_status"], "failed")
                self.assertEqual(record["added"], [])
                self.assertEqual(record["removed"], [])
                self.assertIn(
                    "malformed_android_name",
                    record["extraction_error"],
                )

    def test_malformed_binary_axml_fails_instead_of_becoming_absence(self) -> None:
        _FakeApk.manifests = {
            "left.apk": {"manifest": _manifest()},
            "right.apk": {"manifest": _manifest(), "valid_axml": False},
        }
        with mock.patch.object(
            manifest_permission_evidence,
            "_load_apk_class",
            return_value=_FakeApk,
        ):
            record = manifest_permission_evidence.build_manifest_permission_delta(
                self.left,
                self.right,
            )

        self.assertEqual(record["extraction_status"], "failed")
        self.assertIn("invalid_binary_axml", record["extraction_error"])
        self.assertEqual(
            record["right_sha256"],
            hashlib.sha256(b"right-apk").hexdigest(),
        )


if __name__ == "__main__":
    unittest.main()
