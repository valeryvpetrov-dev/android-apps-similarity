#!/usr/bin/env python3
"""Exact directed Android manifest component delta for pair evidence."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any


MANIFEST_COMPONENT_DELTA_REF = "R_manifest_component_delta"
COMPONENT_TYPES = ("activity", "service", "receiver", "provider")
_ANDROID_NAME = "{http://schemas.android.com/apk/res/android}name"
_TYPE_ORDER = {
    component_type: index
    for index, component_type in enumerate(COMPONENT_TYPES)
}


def _load_apk_class() -> type:
    """Load androguard's binary AXML-aware APK parser for supported versions."""
    try:
        from androguard.core.apk import APK  # type: ignore[import-not-found]

        return APK
    except ImportError:
        from androguard.core.bytecodes.apk import APK  # type: ignore[import-not-found]

        return APK


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _full_component_name(package_name: str, raw_name: object) -> str:
    if not isinstance(raw_name, str):
        raise ValueError("missing_android_name")
    name = raw_name.strip()
    if not name:
        raise ValueError("missing_android_name")
    if name.startswith("."):
        return package_name + name
    if "." not in name:
        return package_name + "." + name
    return name


def _extract_components(apk_path: Path) -> set[tuple[str, str]]:
    if not apk_path.is_file():
        raise FileNotFoundError(str(apk_path))

    apk_class = _load_apk_class()
    apk = apk_class(str(apk_path))
    is_valid_apk = getattr(apk, "is_valid_APK", None)
    if not callable(is_valid_apk) or is_valid_apk() is not True:
        raise ValueError("invalid_apk_manifest")

    get_axml = getattr(apk, "get_android_manifest_axml", None)
    axml = get_axml() if callable(get_axml) else None
    is_valid_axml = getattr(axml, "is_valid", None)
    if (
        axml is None
        or not callable(is_valid_axml)
        or is_valid_axml() is not True
    ):
        raise ValueError("invalid_binary_axml")

    get_manifest_xml = getattr(apk, "get_android_manifest_xml", None)
    manifest = get_manifest_xml() if callable(get_manifest_xml) else None
    if manifest is None or _local_name(getattr(manifest, "tag", "")) != "manifest":
        raise ValueError("manifest_xml_missing")

    package_raw = manifest.get("package")
    package_name = package_raw.strip() if isinstance(package_raw, str) else ""
    if not package_name:
        raise ValueError("manifest_package_missing")

    components: set[tuple[str, str]] = set()
    applications = [
        node
        for node in list(manifest)
        if _local_name(getattr(node, "tag", "")) == "application"
    ]
    if len(applications) > 1:
        raise ValueError("multiple_application_nodes")
    if applications:
        for node in list(applications[0]):
            component_type = _local_name(getattr(node, "tag", ""))
            if component_type not in COMPONENT_TYPES:
                continue
            raw_name = node.get(_ANDROID_NAME)
            components.add(
                (component_type, _full_component_name(package_name, raw_name))
            )
    return components


def _local_name(tag: object) -> str:
    value = str(tag)
    return value.rsplit("}", 1)[-1] if "}" in value else value


def _component_rows(components: set[tuple[str, str]]) -> list[dict[str, str]]:
    return [
        {"type": component_type, "name": name}
        for component_type, name in sorted(
            components,
            key=lambda item: (_TYPE_ORDER[item[0]], item[1]),
        )
    ]


def build_manifest_component_delta(
    apk_a: str | Path | None,
    apk_b: str | Path | None,
) -> dict[str, Any]:
    """Build one evidence-only record for the directed pair ``A -> B``.

    ``activity-alias`` is outside this bounded extractor; ``component_types``
    declares the exact covered scope. A parser or file failure is represented
    as ``extraction_status='failed'`` and is never treated as an empty delta.
    """
    left_path = Path(apk_a) if apk_a else None
    right_path = Path(apk_b) if apk_b else None
    errors: list[str] = []

    left_sha256 = None
    right_sha256 = None
    left_components: set[tuple[str, str]] | None = None
    right_components: set[tuple[str, str]] | None = None

    for side, path in (("left", left_path), ("right", right_path)):
        if path is None:
            errors.append("{}: missing_apk_path".format(side))
            continue
        try:
            digest = _sha256(path)
            components = _extract_components(path)
        except Exception as error:
            errors.append("{}: {}".format(side, error))
            continue
        if side == "left":
            left_sha256 = digest
            left_components = components
        else:
            right_sha256 = digest
            right_components = components

    # Keep the APK identity even when only manifest parsing failed.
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

    complete = (
        not errors
        and left_components is not None
        and right_components is not None
    )
    added_components = right_components - left_components if complete else set()
    removed_components = left_components - right_components if complete else set()

    record: dict[str, Any] = {
        "source_stage": "pairwise",
        "signal_type": "manifest_component_delta",
        "ref": MANIFEST_COMPONENT_DELTA_REF,
        "magnitude": 1.0 if added_components or removed_components else 0.0,
        "evidence_role": "evidence_only",
        "score_effect": "none",
        "score_included": False,
        "extraction_status": "complete" if complete else "failed",
        "component_types": list(COMPONENT_TYPES),
        "added": _component_rows(added_components),
        "removed": _component_rows(removed_components),
        "left_sha256": left_sha256,
        "right_sha256": right_sha256,
    }
    if not complete:
        record["extraction_error"] = (
            "; ".join(errors) or "unknown_extraction_error"
        )
    return record


__all__ = [
    "COMPONENT_TYPES",
    "MANIFEST_COMPONENT_DELTA_REF",
    "build_manifest_component_delta",
]
