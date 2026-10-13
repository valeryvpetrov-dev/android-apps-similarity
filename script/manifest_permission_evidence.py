#!/usr/bin/env python3
"""Exact directed Android manifest requested-permission name delta."""
from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from script.manifest_component_evidence import _load_apk_class, _sha256
except ImportError:
    from manifest_component_evidence import (  # type: ignore[no-redef]
        _load_apk_class,
        _sha256,
    )


MANIFEST_PERMISSION_DELTA_REF = "R_manifest_permission_delta"
PERMISSION_ELEMENTS = ("uses-permission", "uses-permission-sdk-23")
_ANDROID_NAME = "{http://schemas.android.com/apk/res/android}name"


def _extract_permission_names(apk_path: Path) -> set[str]:
    if not apk_path.is_file():
        raise FileNotFoundError(str(apk_path))

    apk = _load_apk_class()(str(apk_path))
    is_valid_apk = getattr(apk, "is_valid_APK", None)
    if not callable(is_valid_apk) or is_valid_apk() is not True:
        raise ValueError("invalid_apk_manifest")

    get_axml = getattr(apk, "get_android_manifest_axml", None)
    axml = get_axml() if callable(get_axml) else None
    is_valid_axml = getattr(axml, "is_valid", None)
    if axml is None or not callable(is_valid_axml) or is_valid_axml() is not True:
        raise ValueError("invalid_binary_axml")

    get_manifest_xml = getattr(apk, "get_android_manifest_xml", None)
    manifest = get_manifest_xml() if callable(get_manifest_xml) else None
    if manifest is None or getattr(manifest, "tag", None) != "manifest":
        raise ValueError("manifest_xml_missing")

    names: set[str] = set()
    for node in list(manifest):
        if getattr(node, "tag", None) not in PERMISSION_ELEMENTS:
            continue
        name = node.get(_ANDROID_NAME)
        if not isinstance(name, str):
            raise ValueError("missing_android_name")
        if not name or any(character.isspace() for character in name):
            raise ValueError("malformed_android_name")
        names.add(name)
    return names


def build_manifest_permission_delta(
    apk_a: str | Path | None,
    apk_b: str | Path | None,
) -> dict[str, Any]:
    """Build evidence-only requested-permission name delta for ``A -> B``."""
    left_path = Path(apk_a) if apk_a else None
    right_path = Path(apk_b) if apk_b else None
    errors: list[str] = []
    left_sha256 = None
    right_sha256 = None
    left_names: set[str] | None = None
    right_names: set[str] | None = None

    for side, path in (("left", left_path), ("right", right_path)):
        if path is None:
            errors.append("{}: missing_apk_path".format(side))
            continue
        try:
            digest = _sha256(path)
            names = _extract_permission_names(path)
        except Exception as error:
            errors.append("{}: {}".format(side, error))
            continue
        if side == "left":
            left_sha256 = digest
            left_names = names
        else:
            right_sha256 = digest
            right_names = names

    if left_path is not None and left_sha256 is None:
        try:
            left_sha256 = _sha256(left_path)
        except Exception:
            pass
    if right_path is not None and right_sha256 is None:
        try:
            right_sha256 = _sha256(right_path)
        except Exception:
            pass

    complete = not errors and left_names is not None and right_names is not None
    added = sorted(right_names - left_names) if complete else []
    removed = sorted(left_names - right_names) if complete else []
    record: dict[str, Any] = {
        "source_stage": "pairwise",
        "signal_type": "manifest_permission_delta",
        "ref": MANIFEST_PERMISSION_DELTA_REF,
        "magnitude": 1.0 if added or removed else 0.0,
        "evidence_role": "evidence_only",
        "score_effect": "none",
        "score_included": False,
        "extraction_status": "complete" if complete else "failed",
        "permission_elements": list(PERMISSION_ELEMENTS),
        "added": added,
        "removed": removed,
        "left_sha256": left_sha256,
        "right_sha256": right_sha256,
    }
    if not complete:
        record["extraction_error"] = "; ".join(errors) or "unknown_extraction_error"
    return record


__all__ = [
    "MANIFEST_PERMISSION_DELTA_REF",
    "PERMISSION_ELEMENTS",
    "build_manifest_permission_delta",
]
