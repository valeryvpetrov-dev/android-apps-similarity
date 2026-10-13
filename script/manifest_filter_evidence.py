#!/usr/bin/env python3
"""Exact directed Android manifest intent-filter structure delta."""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from script.manifest_component_evidence import _load_apk_class, _sha256
except ImportError:
    from manifest_component_evidence import (  # type: ignore[no-redef]
        _load_apk_class,
        _sha256,
    )


MANIFEST_FILTER_DELTA_REF = "R_manifest_filter_delta"
COMPARISON_SCOPE = "direct_component_filter_structure_v1"
COMPONENT_TYPES = ("activity", "activity-alias", "service", "receiver")
_ANDROID_NAME = "{http://schemas.android.com/apk/res/android}name"
_TYPE_ORDER = {name: index for index, name in enumerate(COMPONENT_TYPES)}


def _exact_name(raw_name: object, error: str) -> str:
    if not isinstance(raw_name, str) or not raw_name:
        raise ValueError("missing_{}".format(error))
    if any(character.isspace() for character in raw_name):
        raise ValueError("malformed_{}".format(error))
    return raw_name


def _full_component_name(package_name: str, raw_name: object) -> str:
    name = _exact_name(raw_name, "android_name")
    if name.startswith("."):
        return package_name + name
    if "." not in name:
        return package_name + "." + name
    return name


def _exact_attributes(node: Any) -> dict[str, str]:
    attributes = getattr(node, "attrib", None)
    if not isinstance(attributes, Mapping):
        raise ValueError("malformed_xml_attributes")
    if not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in attributes.items()
    ):
        raise ValueError("malformed_xml_attributes")
    return dict(attributes)


def _filter_row(parent_type: str, parent_name: str, node: Any) -> dict[str, Any]:
    actions: list[str] = []
    categories: list[str] = []
    data: list[dict[str, str]] = []
    attributes = _exact_attributes(node)

    for child in list(node):
        tag = getattr(child, "tag", None)
        child_attributes = _exact_attributes(child)
        if tag in {"action", "category"}:
            if set(child_attributes) != {_ANDROID_NAME}:
                raise ValueError("unsupported_{}_attributes".format(tag))
            if list(child):
                raise ValueError("unsupported_{}_children".format(tag))
            name = _exact_name(child_attributes.get(_ANDROID_NAME), "android_name")
            (actions if tag == "action" else categories).append(name)
        elif tag == "data":
            if list(child):
                raise ValueError("unsupported_data_children")
            data.append(child_attributes)
        else:
            raise ValueError("unsupported_filter_child:{}".format(tag))

    data.sort(key=lambda value: json.dumps(value, sort_keys=True, ensure_ascii=False))
    return {
        "parent_type": parent_type,
        "parent_name": parent_name,
        "actions": sorted(actions),
        "categories": sorted(categories),
        "data": data,
        "attributes": dict(sorted(attributes.items())),
    }


def _identity(row: dict[str, Any]) -> str:
    return json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _extract_filters(apk_path: Path) -> Counter[str]:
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

    package_name = _exact_name(manifest.get("package"), "manifest_package")
    applications = [
        node
        for node in list(manifest)
        if getattr(node, "tag", None) == "application"
    ]
    if len(applications) > 1:
        raise ValueError("multiple_application_nodes")

    filters: Counter[str] = Counter()
    if applications:
        for component in list(applications[0]):
            parent_type = getattr(component, "tag", None)
            if parent_type not in COMPONENT_TYPES:
                continue
            direct_filters = [
                child
                for child in list(component)
                if getattr(child, "tag", None) == "intent-filter"
            ]
            if not direct_filters:
                continue
            parent_name = _full_component_name(package_name, component.get(_ANDROID_NAME))
            for filter_node in direct_filters:
                filters[_identity(_filter_row(parent_type, parent_name, filter_node))] += 1
    return filters


def _delta_rows(delta: Counter[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for encoded, count in delta.items():
        if count <= 0:
            continue
        row = json.loads(encoded)
        row["count"] = count
        rows.append(row)
    rows.sort(
        key=lambda row: (
            _TYPE_ORDER[row["parent_type"]],
            row["parent_name"],
            _identity({key: value for key, value in row.items() if key != "count"}),
        )
    )
    return rows


def build_manifest_filter_delta(
    apk_a: str | Path | None,
    apk_b: str | Path | None,
) -> dict[str, Any]:
    """Build evidence-only direct intent-filter structure delta for ``A -> B``."""
    left_path = Path(apk_a) if apk_a else None
    right_path = Path(apk_b) if apk_b else None
    errors: list[str] = []
    left_sha256 = None
    right_sha256 = None
    left_filters: Counter[str] | None = None
    right_filters: Counter[str] | None = None

    for side, path in (("left", left_path), ("right", right_path)):
        if path is None:
            errors.append("{}: missing_apk_path".format(side))
            continue
        try:
            digest = _sha256(path)
            filters = _extract_filters(path)
        except Exception as error:
            errors.append("{}: {}".format(side, error))
            continue
        if side == "left":
            left_sha256, left_filters = digest, filters
        else:
            right_sha256, right_filters = digest, filters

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
        not errors and left_filters is not None and right_filters is not None
    )
    added = _delta_rows(right_filters - left_filters) if complete else []
    removed = _delta_rows(left_filters - right_filters) if complete else []
    record: dict[str, Any] = {
        "source_stage": "pairwise",
        "signal_type": "manifest_filter_delta",
        "ref": MANIFEST_FILTER_DELTA_REF,
        "magnitude": 1 if added or removed else 0,
        "evidence_role": "evidence_only",
        "score_effect": "none",
        "score_included": False,
        "extraction_status": "complete" if complete else "failed",
        "comparison_scope": COMPARISON_SCOPE,
        "component_types": list(COMPONENT_TYPES),
        "added": added,
        "removed": removed,
        "left_sha256": left_sha256,
        "right_sha256": right_sha256,
    }
    if not complete:
        record["extraction_error"] = (
            "; ".join(errors) or "unknown_extraction_error"
        )
    return record


__all__ = [
    "COMPARISON_SCOPE",
    "COMPONENT_TYPES",
    "MANIFEST_FILTER_DELTA_REF",
    "build_manifest_filter_delta",
]
