#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from script import manifest_component_evidence


class _FakeApk:
    manifests: dict[str, dict[str, object]] = {}

    def __init__(self, path: str) -> None:
        payload = self.manifests[Path(path).name]
        error = payload.get("error")
        if isinstance(error, Exception):
            raise error
        self.payload = payload

    def get_package(self) -> str:
        return str(self.payload["package"])

    def is_valid_APK(self) -> bool:
        return bool(self.payload.get("valid", True))

    def get_android_manifest_axml(self) -> object:
        class _Axml:
            def __init__(self, valid: bool) -> None:
                self.valid = valid

            def is_valid(self) -> bool:
                return self.valid

        return _Axml(bool(self.payload.get("valid", True)))

    def get_android_manifest_xml(self) -> ET.Element:
        android_name = "{http://schemas.android.com/apk/res/android}name"
        manifest = ET.Element("manifest", {"package": str(self.payload["package"])})
        application = ET.SubElement(manifest, "application")
        for key, tag in (
            ("activities", "activity"),
            ("services", "service"),
            ("receivers", "receiver"),
            ("providers", "provider"),
        ):
            for name in self.payload.get(key, []):
                attributes = {android_name: name} if name is not None else {}
                ET.SubElement(application, tag, attributes)
        for name in self.payload.get("foreign_activities", []):
            ET.SubElement(
                application,
                "{urn:fake}activity",
                {android_name: name},
            )
        return manifest

    def get_activities(self) -> list[str]:
        return list(self.payload.get("activities", []))

    def get_services(self) -> list[str]:
        return list(self.payload.get("services", []))

    def get_receivers(self) -> list[str]:
        return list(self.payload.get("receivers", []))

    def get_providers(self) -> list[str]:
        return list(self.payload.get("providers", []))


class ManifestComponentEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.left = self.root / "left.apk"
        self.right = self.root / "right.apk"
        self.left.write_bytes(b"left-apk")
        self.right.write_bytes(b"right-apk")
        _FakeApk.manifests = {
            "left.apk": {
                "package": "com.phd.manifestcases",
                "activities": [".MainActivity", ".MainActivity"],
                "services": ["SyncService"],
                "receivers": [],
                "providers": ["com.phd.manifestcases.DataProvider"],
            },
            "right.apk": {
                "package": "com.phd.manifestcases",
                "activities": ["MainActivity", ".SettingsActivity"],
                "services": [],
                "receivers": [".BootReceiver"],
                "providers": ["com.phd.manifestcases.DataProvider"],
            },
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _build(self, left: Path | None = None, right: Path | None = None) -> dict:
        with mock.patch.object(
            manifest_component_evidence,
            "_load_apk_class",
            return_value=_FakeApk,
        ):
            return manifest_component_evidence.build_manifest_component_delta(
                left or self.left,
                right or self.right,
            )

    def test_builds_directed_delta_with_type_and_full_name(self) -> None:
        record = self._build()

        self.assertEqual(record["source_stage"], "pairwise")
        self.assertEqual(record["signal_type"], "manifest_component_delta")
        self.assertEqual(record["ref"], "R_manifest_component_delta")
        self.assertEqual(record["magnitude"], 1.0)
        self.assertEqual(record["evidence_role"], "evidence_only")
        self.assertEqual(record["score_effect"], "none")
        self.assertIs(record["score_included"], False)
        self.assertEqual(record["extraction_status"], "complete")
        self.assertEqual(
            record["component_types"],
            ["activity", "service", "receiver", "provider"],
        )
        self.assertEqual(
            record["added"],
            [
                {
                    "type": "activity",
                    "name": "com.phd.manifestcases.SettingsActivity",
                },
                {
                    "type": "receiver",
                    "name": "com.phd.manifestcases.BootReceiver",
                },
            ],
        )
        self.assertEqual(
            record["removed"],
            [
                {
                    "type": "service",
                    "name": "com.phd.manifestcases.SyncService",
                }
            ],
        )
        self.assertEqual(
            record["left_sha256"], hashlib.sha256(b"left-apk").hexdigest()
        )
        self.assertEqual(
            record["right_sha256"], hashlib.sha256(b"right-apk").hexdigest()
        )

    def test_reversal_swaps_added_and_removed(self) -> None:
        forward = self._build()
        reverse = self._build(self.right, self.left)

        self.assertEqual(reverse["added"], forward["removed"])
        self.assertEqual(reverse["removed"], forward["added"])
        self.assertEqual(reverse["left_sha256"], forward["right_sha256"])
        self.assertEqual(reverse["right_sha256"], forward["left_sha256"])

    def test_same_apk_returns_complete_zero_delta_record(self) -> None:
        record = self._build(self.left, self.left)

        self.assertEqual(record["extraction_status"], "complete")
        self.assertEqual(record["magnitude"], 0.0)
        self.assertEqual(record["added"], [])
        self.assertEqual(record["removed"], [])
        self.assertEqual(record["left_sha256"], record["right_sha256"])

    def test_parse_failure_is_not_reported_as_complete_empty_delta(self) -> None:
        _FakeApk.manifests["right.apk"] = {
            "error": ValueError("invalid binary AXML")
        }

        record = self._build()

        self.assertEqual(record["extraction_status"], "failed")
        self.assertEqual(record["magnitude"], 0.0)
        self.assertEqual(record["added"], [])
        self.assertEqual(record["removed"], [])
        self.assertIn("invalid binary AXML", record["extraction_error"])
        self.assertEqual(
            record["right_sha256"], hashlib.sha256(b"right-apk").hexdigest()
        )

    def test_component_without_android_name_fails_extraction(self) -> None:
        _FakeApk.manifests["right.apk"] = {
            "package": "com.phd.manifestcases",
            "activities": [None],
            "services": [],
            "receivers": [],
            "providers": [],
        }

        record = self._build()

        self.assertEqual(record["extraction_status"], "failed")
        self.assertEqual(record["added"], [])
        self.assertEqual(record["removed"], [])
        self.assertIn("missing_android_name", record["extraction_error"])

    def test_foreign_namespace_activity_is_not_an_android_component(self) -> None:
        _FakeApk.manifests["right.apk"] = dict(_FakeApk.manifests["left.apk"])
        _FakeApk.manifests["right.apk"]["foreign_activities"] = [
            ".ForeignActivity"
        ]

        record = self._build()

        self.assertEqual(record["extraction_status"], "complete")
        self.assertEqual(record["magnitude"], 0.0)
        self.assertEqual(record["added"], [])
        self.assertEqual(record["removed"], [])


if __name__ == "__main__":
    unittest.main()
