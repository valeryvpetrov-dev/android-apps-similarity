#!/usr/bin/env python3
"""EXEC-088: единый формат записей доказательств Evidence.

Формат Evidence — канонический способ записать один сигнал одной пары
(слой с его per-layer score, signature_match и так далее), который
используется writer'ами первичного отбора (screening) и углублённого
сравнения (pairwise/signing).

Каждая запись — это dict со следующими ключами:

- source_stage: str — источник сигнала ("screening" | "pairwise" | "signing");
- signal_type:  str — тип сигнала ("layer_score" | "signature_match" |
  "library_match");
- magnitude:    float в [0, 1] — величина сигнала;
- ref:          str — стабильный указатель (имя слоя, "apk_signature" и т.п.).

Все helper-функции возвращают list[dict] или dict; dataclass Evidence
используется только для валидации на этапе конструирования записи.

Reader path (EXEC-088-READER): `format_evidence_as_text`,
`format_evidence_summary` и `describe_pair_evidence` превращают
записи Evidence в связное человеко-читаемое представление для
отчётов интерпретации.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from html import escape


@dataclass(frozen=True)
class Evidence:
    source_stage: str
    signal_type: str
    magnitude: float
    ref: str


def _validate_non_empty_string(field_name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            "Evidence field {!r} must be a non-empty string".format(field_name)
        )
    return value


def _validate_magnitude(value: object) -> float:
    try:
        magnitude = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as error:
        raise ValueError(
            "Evidence field 'magnitude' must be numeric in [0, 1]"
        ) from error
    if magnitude < 0.0 or magnitude > 1.0:
        raise ValueError(
            "Evidence field 'magnitude' must be in [0, 1], got {!r}".format(magnitude)
        )
    return magnitude


def make_evidence(
    source_stage: str, signal_type: str, magnitude: float, ref: str
) -> dict:
    """Построить Evidence как dict с валидацией.

    Валидирует: строки `source_stage`, `signal_type`, `ref` не пустые;
    `magnitude` численно в [0, 1]. Иначе поднимает ValueError.
    """
    source_stage = _validate_non_empty_string("source_stage", source_stage)
    signal_type = _validate_non_empty_string("signal_type", signal_type)
    ref = _validate_non_empty_string("ref", ref)
    magnitude_value = _validate_magnitude(magnitude)
    return asdict(
        Evidence(
            source_stage=source_stage,
            signal_type=signal_type,
            magnitude=magnitude_value,
            ref=ref,
        )
    )


def _clamp_unit(value: object) -> float:
    try:
        magnitude = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if magnitude < 0.0:
        return 0.0
    if magnitude > 1.0:
        return 1.0
    return magnitude


# EXEC-EVIDENCE-PER-LAYER-MAGNITUDE: приоритетный порядок имён поля
# с per-view similarity, которое writer pairwise/deepening может положить
# в pair_row. Исторически разные ветки использовали разные имена:
# - ``per_view_jaccard``      (EXEC-087.1 screening_runner build_candidate_list);
# - ``per_view_scores``       (enriched_candidate, deepening_runner);
# - ``prior_per_view_scores`` (deepening_runner результат прокидывания
#   per_view_scores из screening в pairwise).
# Первое присутствующее в pair_row поле (словарь layer -> score) используется
# как источник magnitude per-layer Evidence. Если ни одного нет — fallback
# на прежнее поведение с общей magnitude (library_reduced_score либо
# full_similarity_score) для совместимости со старыми pair_row.
_PER_VIEW_SCORE_FIELDS: tuple[str, ...] = (
    "per_view_jaccard",
    "per_view_scores",
    "prior_per_view_scores",
)

_LIBRARY_NOISE_DELTA_THRESHOLD = 0.05


def _extract_per_view_scores(pair_row: dict) -> dict[str, float] | None:
    """Вернуть primary per-view similarity dict {layer: score} из pair_row.

    Проверяет поля из ``_PER_VIEW_SCORE_FIELDS`` по порядку. Первое найденное
    непустое значение-словарь приводится к dict[str, float]. Для нового
    REPR-25 формата {layer: {channel: score}} primary score берётся из
    ``jaccard``. Невалидные ключи/значения пропускаются. Если итоговый
    словарь пустой или ни одного поля нет — возвращает None.
    """
    for field_name in _PER_VIEW_SCORE_FIELDS:
        raw = pair_row.get(field_name)
        if not isinstance(raw, dict) or not raw:
            continue
        coerced: dict[str, float] = {}
        for key, value in raw.items():
            if not isinstance(key, str) or not key.strip():
                continue
            if isinstance(value, dict):
                value = value.get("jaccard")
            try:
                coerced[key.strip()] = float(value)
            except (TypeError, ValueError):
                continue
        if coerced:
            return coerced
    return None


def _score_or_none(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _coerce_string_list(value: object, limit: int = 10) -> list[str]:
    if isinstance(value, dict):
        iterable = value.keys()
    elif isinstance(value, (list, tuple, set)):
        iterable = value
    else:
        return []

    items: list[str] = []
    for item in iterable:
        if not isinstance(item, str) or not item.strip():
            continue
        normalized = item.strip()
        if normalized in items:
            continue
        items.append(normalized)
        if len(items) >= limit:
            break
    return items


def _library_noise_indicators(pair_row: dict) -> list[str]:
    for field_name in (
        "library_noise_indicators",
        "library_indicators",
        "detected_tpls",
        "library_mask",
    ):
        indicators = _coerce_string_list(pair_row.get(field_name))
        if indicators:
            return indicators
    return []


def _build_library_noise_evidence(pair_row: dict) -> dict | None:
    full_similarity = _score_or_none(pair_row.get("full_similarity_score"))
    library_reduced = _score_or_none(pair_row.get("library_reduced_score"))
    direct_applied = pair_row.get("library_noise_direct_evidence_applied") is True
    score_delta: float | None = None
    if full_similarity is not None and library_reduced is not None:
        score_delta = full_similarity - library_reduced

    delta_applied = (
        score_delta is not None and score_delta >= _LIBRARY_NOISE_DELTA_THRESHOLD
    )
    if not direct_applied and not delta_applied:
        return None

    if direct_applied:
        magnitude = _clamp_unit(pair_row.get("library_noise_direct_evidence_score"))
        ref = str(
            pair_row.get("library_noise_direct_evidence_ref")
            or "R_library_noise_namespace_delta"
        )
    else:
        magnitude = _clamp_unit(score_delta)
        ref = "library_reduced_score_delta"

    evidence = make_evidence(
        source_stage="pairwise",
        signal_type="library_noise",
        magnitude=magnitude,
        ref=ref,
    )
    evidence.update(
        {
            "full_similarity_score": full_similarity,
            "library_reduced_score": library_reduced,
            "score_delta": score_delta,
            "library_indicators": _library_noise_indicators(pair_row),
        }
    )
    if direct_applied:
        evidence.update(
            {
                "evidence_role": str(
                    pair_row.get("library_noise_direct_evidence_role")
                    or "evidence_only"
                ),
                "score_effect": str(
                    pair_row.get("library_noise_direct_score_effect") or "none"
                ),
                "score_included": bool(
                    pair_row.get("library_noise_direct_score_included")
                ),
                "left_method_count": pair_row.get(
                    "library_noise_direct_left_method_count"
                ),
                "right_method_count": pair_row.get(
                    "library_noise_direct_right_method_count"
                ),
                "common_method_id_count": pair_row.get(
                    "library_noise_direct_common_method_id_count"
                ),
                "right_only_method_count": pair_row.get(
                    "library_noise_direct_right_only_method_count"
                ),
                "left_only_method_count": pair_row.get(
                    "library_noise_direct_left_only_method_count"
                ),
                "top_namespace_prefix": pair_row.get(
                    "library_noise_direct_top_namespace_prefix"
                ),
                "top_namespace_method_count": pair_row.get(
                    "library_noise_direct_top_namespace_method_count"
                ),
                "top_namespace_method_ratio": pair_row.get(
                    "library_noise_direct_top_namespace_method_ratio"
                ),
                "namespace_groups": pair_row.get(
                    "library_noise_direct_namespace_groups"
                ),
                "method_sample": _coerce_string_list(
                    pair_row.get("library_noise_direct_method_sample"),
                    limit=20,
                ),
            }
        )
    return evidence


def _build_packaging_changed_evidence(pair_row: dict) -> dict | None:
    if pair_row.get("packaging_evidence_applied") is not True:
        return None
    evidence = make_evidence(
        source_stage="pairwise",
        signal_type="packaging_changed",
        magnitude=_clamp_unit(pair_row.get("packaging_evidence_score")),
        ref=str(pair_row.get("packaging_evidence_ref") or "apk_packaging_profile"),
    )
    evidence.update(
        {
            "delta_kinds": _coerce_string_list(
                pair_row.get("packaging_delta_kinds"),
                limit=20,
            ),
            "evidence_role": str(
                pair_row.get("packaging_evidence_role") or "evidence_only"
            ),
            "score_effect": str(pair_row.get("packaging_score_effect") or "none"),
            "score_included": bool(pair_row.get("packaging_score_included")),
            "manifest_package_name_delta": bool(
                pair_row.get("manifest_package_name_delta")
            ),
            "signing_certificate_delta": bool(
                pair_row.get("signing_certificate_delta")
            ),
            "signing_certificate_comparison_status": pair_row.get(
                "signing_certificate_comparison_status", "unknown"
            ),
            "signing_certificate_verification_api_level": pair_row.get(
                "signing_certificate_verification_api_level"
            ),
            "left_signing_certificate_sha256s": list(
                pair_row.get("left_signing_certificate_sha256s") or []
            ),
            "right_signing_certificate_sha256s": list(
                pair_row.get("right_signing_certificate_sha256s") or []
            ),
            "left_signing_certificate_status": pair_row.get(
                "left_signing_certificate_status", "unknown"
            ),
            "right_signing_certificate_status": pair_row.get(
                "right_signing_certificate_status", "unknown"
            ),
            "left_signing_certificate_reason": pair_row.get("left_signing_certificate_reason"),
            "right_signing_certificate_reason": pair_row.get("right_signing_certificate_reason"),
            "apk_entry_layout_delta": bool(pair_row.get("apk_entry_layout_delta")),
            "manifest_or_metadata_packaging_delta": bool(
                pair_row.get("manifest_or_metadata_packaging_delta")
            ),
            "left_manifest_package_name": pair_row.get("left_manifest_package_name"),
            "right_manifest_package_name": pair_row.get("right_manifest_package_name"),
            "package_rename": {
                "applied": bool(pair_row.get("package_rename_evidence_applied")),
                "left_manifest_package_name": pair_row.get(
                    "package_rename_left_manifest_package_name"
                ),
                "right_manifest_package_name": pair_row.get(
                    "package_rename_right_manifest_package_name"
                ),
                "score_effect": str(
                    pair_row.get("package_rename_score_effect") or "none"
                ),
                "score_included": bool(
                    pair_row.get("package_rename_score_included")
                ),
            },
            "apk_layout": {
                "applied": bool(pair_row.get("apk_layout_evidence_applied")),
                "delta_kinds": _coerce_string_list(
                    pair_row.get("apk_layout_delta_kinds"),
                    limit=20,
                ),
                "score_effect": str(pair_row.get("apk_layout_score_effect") or "none"),
                "score_included": bool(pair_row.get("apk_layout_score_included")),
                "dex_name_delta": bool(pair_row.get("apk_layout_dex_name_delta")),
                "native_lib_delta": bool(pair_row.get("apk_layout_native_lib_delta")),
                "left_dex_names": _coerce_string_list(
                    pair_row.get("left_dex_names"),
                    limit=20,
                ),
                "right_dex_names": _coerce_string_list(
                    pair_row.get("right_dex_names"),
                    limit=20,
                ),
                "left_native_lib_names": _coerce_string_list(
                    pair_row.get("left_native_lib_names"),
                    limit=20,
                ),
                "right_native_lib_names": _coerce_string_list(
                    pair_row.get("right_native_lib_names"),
                    limit=20,
                ),
                "delta_sample": _coerce_string_list(
                    pair_row.get("apk_entry_layout_delta_sample"),
                    limit=20,
                ),
            },
        }
    )
    return evidence


def _build_same_code_core_evidence(pair_row: dict) -> dict | None:
    if pair_row.get("code_core_evidence_applied") is not True:
        return None
    evidence = make_evidence(
        source_stage="pairwise",
        signal_type="same_code_core",
        magnitude=_clamp_unit(pair_row.get("code_core_evidence_score")),
        ref=str(
            pair_row.get("code_core_evidence_ref")
            or "R_code_core_fingerprint_multiset"
        ),
    )
    evidence.update(
        {
            "evidence_role": str(
                pair_row.get("code_core_evidence_role") or "evidence_only"
            ),
            "score_effect": str(pair_row.get("code_core_score_effect") or "none"),
            "score_included": bool(pair_row.get("code_core_score_included")),
            "common_fingerprint_count": pair_row.get(
                "code_core_common_fingerprint_count"
            ),
            "left_fingerprint_count": pair_row.get(
                "left_code_core_fingerprint_count"
            ),
            "right_fingerprint_count": pair_row.get(
                "right_code_core_fingerprint_count"
            ),
            "counter_containment": pair_row.get("code_core_counter_containment"),
            "counter_jaccard": pair_row.get("code_core_counter_jaccard"),
            "common_fingerprint_sample": _coerce_string_list(
                pair_row.get("code_core_common_fingerprint_sample"),
                limit=20,
            ),
        }
    )
    return evidence


def _build_added_code_direct_evidence(pair_row: dict) -> dict | None:
    if pair_row.get("added_code_direct_evidence_applied") is not True:
        return None
    evidence = make_evidence(
        source_stage="pairwise",
        signal_type="added_code_direct_evidence",
        magnitude=_clamp_unit(pair_row.get("added_code_direct_evidence_score")),
        ref=str(
            pair_row.get("added_code_direct_evidence_ref")
            or "R_added_code_method_delta"
        ),
    )
    evidence.update(
        {
            "evidence_role": str(
                pair_row.get("added_code_direct_evidence_role") or "evidence_only"
            ),
            "score_effect": str(
                pair_row.get("added_code_direct_score_effect") or "none"
            ),
            "score_included": bool(pair_row.get("added_code_direct_score_included")),
            "left_method_count": pair_row.get(
                "added_code_direct_left_method_count"
            ),
            "right_method_count": pair_row.get(
                "added_code_direct_right_method_count"
            ),
            "common_method_id_count": pair_row.get(
                "added_code_direct_common_method_id_count"
            ),
            "right_only_method_count": pair_row.get(
                "added_code_direct_right_only_method_count"
            ),
            "left_only_method_count": pair_row.get(
                "added_code_direct_left_only_method_count"
            ),
            "added_fingerprint_count": pair_row.get(
                "added_code_direct_added_fingerprint_count"
            ),
            "right_only_method_ratio": pair_row.get(
                "added_code_direct_right_only_method_ratio"
            ),
            "top_method_prefixes": pair_row.get(
                "added_code_direct_top_method_prefixes"
            ),
            "method_sample": _coerce_string_list(
                pair_row.get("added_code_direct_method_sample"),
                limit=20,
            ),
        }
    )
    return evidence


def _build_deleted_code_direct_evidence(pair_row: dict) -> dict | None:
    if pair_row.get("deleted_code_direct_evidence_applied") is not True:
        return None
    evidence = make_evidence(
        source_stage="pairwise",
        signal_type="deleted_code_direct_evidence",
        magnitude=_clamp_unit(pair_row.get("deleted_code_direct_evidence_score")),
        ref=str(
            pair_row.get("deleted_code_direct_evidence_ref")
            or "R_deleted_code_method_delta"
        ),
    )
    evidence.update(
        {
            "evidence_role": str(
                pair_row.get("deleted_code_direct_evidence_role") or "evidence_only"
            ),
            "score_effect": str(
                pair_row.get("deleted_code_direct_score_effect") or "none"
            ),
            "score_included": bool(
                pair_row.get("deleted_code_direct_score_included")
            ),
            "left_method_count": pair_row.get(
                "deleted_code_direct_left_method_count"
            ),
            "right_method_count": pair_row.get(
                "deleted_code_direct_right_method_count"
            ),
            "common_method_id_count": pair_row.get(
                "deleted_code_direct_common_method_id_count"
            ),
            "left_only_method_count": pair_row.get(
                "deleted_code_direct_left_only_method_count"
            ),
            "right_only_method_count": pair_row.get(
                "deleted_code_direct_right_only_method_count"
            ),
            "deleted_fingerprint_count": pair_row.get(
                "deleted_code_direct_deleted_fingerprint_count"
            ),
            "left_only_method_ratio": pair_row.get(
                "deleted_code_direct_left_only_method_ratio"
            ),
            "top_method_prefixes": pair_row.get(
                "deleted_code_direct_top_method_prefixes"
            ),
            "method_sample": _coerce_string_list(
                pair_row.get("deleted_code_direct_method_sample"),
                limit=20,
            ),
        }
    )
    return evidence


def _build_obfuscation_direct_evidence(pair_row: dict) -> dict | None:
    if pair_row.get("obfuscation_direct_evidence_applied") is not True:
        return None
    evidence = make_evidence(
        source_stage="pairwise",
        signal_type="obfuscation_direct_evidence",
        magnitude=_clamp_unit(pair_row.get("obfuscation_direct_evidence_score")),
        ref=str(
            pair_row.get("obfuscation_direct_evidence_ref")
            or "R_obfuscation_name_shortening_delta"
        ),
    )
    evidence.update(
        {
            "evidence_role": str(
                pair_row.get("obfuscation_direct_evidence_role")
                or "evidence_only"
            ),
            "score_effect": str(
                pair_row.get("obfuscation_direct_score_effect") or "none"
            ),
            "score_included": bool(
                pair_row.get("obfuscation_direct_score_included")
            ),
            "same_package": bool(pair_row.get("obfuscation_direct_same_package")),
            "left_method_count": pair_row.get(
                "obfuscation_direct_left_method_count"
            ),
            "right_method_count": pair_row.get(
                "obfuscation_direct_right_method_count"
            ),
            "common_method_id_count": pair_row.get(
                "obfuscation_direct_common_method_id_count"
            ),
            "common_fingerprint_count": pair_row.get(
                "obfuscation_direct_common_fingerprint_count"
            ),
            "left_short_class_name_count": pair_row.get(
                "obfuscation_direct_left_short_class_name_count"
            ),
            "right_short_class_name_count": pair_row.get(
                "obfuscation_direct_right_short_class_name_count"
            ),
            "left_short_method_name_count": pair_row.get(
                "obfuscation_direct_left_short_method_name_count"
            ),
            "right_short_method_name_count": pair_row.get(
                "obfuscation_direct_right_short_method_name_count"
            ),
            "left_short_class_name_ratio": pair_row.get(
                "obfuscation_direct_left_short_class_name_ratio"
            ),
            "right_short_class_name_ratio": pair_row.get(
                "obfuscation_direct_right_short_class_name_ratio"
            ),
            "left_short_method_name_ratio": pair_row.get(
                "obfuscation_direct_left_short_method_name_ratio"
            ),
            "right_short_method_name_ratio": pair_row.get(
                "obfuscation_direct_right_short_method_name_ratio"
            ),
            "left_package_sample": _coerce_string_list(
                pair_row.get("obfuscation_direct_left_package_sample"),
                limit=5,
            ),
            "right_package_sample": _coerce_string_list(
                pair_row.get("obfuscation_direct_right_package_sample"),
                limit=5,
            ),
            "left_class_name_sample": _coerce_string_list(
                pair_row.get("obfuscation_direct_left_class_name_sample"),
                limit=5,
            ),
            "right_class_name_sample": _coerce_string_list(
                pair_row.get("obfuscation_direct_right_class_name_sample"),
                limit=5,
            ),
            "left_method_name_sample": _coerce_string_list(
                pair_row.get("obfuscation_direct_left_method_name_sample"),
                limit=5,
            ),
            "right_method_name_sample": _coerce_string_list(
                pair_row.get("obfuscation_direct_right_method_name_sample"),
                limit=5,
            ),
        }
    )
    return evidence


def collect_evidence_from_pairwise(pair_row: dict) -> list[dict]:
    """Построить список Evidence из pair_row.

    Правила:
    - если status=='analysis_failed', сохраняются только уже построенные
      записи ``manifest_component_delta``, ``manifest_permission_delta`` и
      ``manifest_filter_delta``
      (если они есть), остальные сигналы не формируются;
    - если в pair_row есть per-view scores (поля ``per_view_jaccard`` /
      ``per_view_scores`` / ``prior_per_view_scores``, см.
      ``_PER_VIEW_SCORE_FIELDS``) — для каждого слоя из views_used,
      который присутствует в per-view словаре, пишется отдельная
      Evidence(source_stage='pairwise', signal_type='layer_score',
      magnitude=per_view_scores[layer], ref=layer). Слой, которого нет
      в per-view словаре, пропускается без общего fallback (частичное
      покрытие допустимо);
    - если per-view scores отсутствуют — fallback на прежнее поведение:
      для каждого слоя в views_used пишется одна запись Evidence с общей
      magnitude = library_reduced_score (или full_similarity_score,
      если library_reduced_score is None);
    - если signature_match присутствует и status != 'analysis_failed' ->
      Evidence(source_stage='signing', signal_type='signature_match',
      magnitude=signature_match['score'], ref='apk_signature').

    magnitude в любом случае clamp'ается в [0, 1]; при отсутствии обоих
    scores слоевые записи пропускаются.
    """
    if not isinstance(pair_row, dict):
        return []
    manifest_component_delta = pair_row.get("manifest_component_delta")
    manifest_component_evidence = (
        dict(manifest_component_delta)
        if isinstance(manifest_component_delta, dict)
        and manifest_component_delta.get("signal_type")
        == "manifest_component_delta"
        else None
    )
    manifest_permission_delta = pair_row.get("manifest_permission_delta")
    manifest_permission_evidence = (
        dict(manifest_permission_delta)
        if isinstance(manifest_permission_delta, dict)
        and manifest_permission_delta.get("signal_type")
        == "manifest_permission_delta"
        else None
    )
    manifest_filter_delta = pair_row.get("manifest_filter_delta")
    manifest_filter_evidence = (
        dict(manifest_filter_delta)
        if isinstance(manifest_filter_delta, dict)
        and manifest_filter_delta.get("signal_type") == "manifest_filter_delta"
        else None
    )
    if pair_row.get("status") == "analysis_failed":
        return [
            item
            for item in (
                manifest_component_evidence,
                manifest_permission_evidence,
                manifest_filter_evidence,
            )
            if item is not None
        ]

    evidence: list[dict] = []
    if manifest_component_evidence is not None:
        evidence.append(manifest_component_evidence)
    if manifest_permission_evidence is not None:
        evidence.append(manifest_permission_evidence)
    if manifest_filter_evidence is not None:
        evidence.append(manifest_filter_evidence)

    method_body_change = pair_row.get("method_body_change_evidence")
    if isinstance(method_body_change, dict) and method_body_change.get("signal_type") == "method_body_change":
        evidence.append(dict(method_body_change))

    added_call_site = pair_row.get("added_call_site_evidence")
    if isinstance(added_call_site, dict) and added_call_site.get("signal_type") == "added_call_site":
        evidence.append(dict(added_call_site))

    views_used = pair_row.get("views_used")
    per_view_scores = _extract_per_view_scores(pair_row)

    if isinstance(views_used, list):
        if per_view_scores is not None:
            # EXEC-EVIDENCE-PER-LAYER-MAGNITUDE: настоящая per-layer magnitude.
            # Каждый слой получает собственный score, а не общее число.
            for layer in views_used:
                if not isinstance(layer, str) or not layer.strip():
                    continue
                layer_key = layer.strip()
                if layer_key not in per_view_scores:
                    continue
                magnitude = _clamp_unit(per_view_scores[layer_key])
                evidence.append(
                    make_evidence(
                        source_stage="pairwise",
                        signal_type="layer_score",
                        magnitude=magnitude,
                        ref=layer_key,
                    )
                )
        else:
            # Fallback: старый контракт для pair_row без per-view scores.
            library_reduced = pair_row.get("library_reduced_score")
            full_similarity = pair_row.get("full_similarity_score")
            layer_score_source: object | None
            if library_reduced is not None:
                layer_score_source = library_reduced
            else:
                layer_score_source = full_similarity

            if layer_score_source is not None:
                magnitude = _clamp_unit(layer_score_source)
                for layer in views_used:
                    if not isinstance(layer, str) or not layer.strip():
                        continue
                    evidence.append(
                        make_evidence(
                            source_stage="pairwise",
                            signal_type="layer_score",
                            magnitude=magnitude,
                            ref=layer.strip(),
                        )
                    )

    library_noise_evidence = _build_library_noise_evidence(pair_row)
    if library_noise_evidence is not None:
        evidence.append(library_noise_evidence)

    packaging_changed_evidence = _build_packaging_changed_evidence(pair_row)
    if packaging_changed_evidence is not None:
        evidence.append(packaging_changed_evidence)

    same_code_core_evidence = _build_same_code_core_evidence(pair_row)
    if same_code_core_evidence is not None:
        evidence.append(same_code_core_evidence)

    added_code_direct_evidence = _build_added_code_direct_evidence(pair_row)
    if added_code_direct_evidence is not None:
        evidence.append(added_code_direct_evidence)

    deleted_code_direct_evidence = _build_deleted_code_direct_evidence(pair_row)
    if deleted_code_direct_evidence is not None:
        evidence.append(deleted_code_direct_evidence)

    obfuscation_direct_evidence = _build_obfuscation_direct_evidence(pair_row)
    if obfuscation_direct_evidence is not None:
        evidence.append(obfuscation_direct_evidence)

    if pair_row.get("code_stats_containment_policy_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="code_stats_containment",
                magnitude=_clamp_unit(pair_row.get("code_stats_containment_score")),
                ref="R_code_stats_containment",
            )
        )
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="resource_corroboration",
                magnitude=_clamp_unit(
                    pair_row.get("code_stats_resource_corroboration_score")
                ),
                ref="resource_path_digest",
            )
        )

    if pair_row.get("code_stats_added_code_policy_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="added_code_evidence",
                magnitude=_clamp_unit(pair_row.get("added_code_evidence_score")),
                ref="R_code_stats_added_code",
            )
        )
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="resource_corroboration",
                magnitude=_clamp_unit(
                    pair_row.get("added_code_resource_support_score")
                ),
                ref=str(
                    pair_row.get("added_code_resource_support_signal")
                    or "resource_path_digest"
                ),
            )
        )

    if pair_row.get("score_conflict_guard_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="score_conflict_guard",
                magnitude=1.0,
                ref=str(
                    pair_row.get("score_conflict_guard_policy_id")
                    or "score_conflict_guard"
                ),
            )
        )

    if pair_row.get("code_stats_resource_change_identity_policy_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="resource_change_tolerant_code_identity",
                magnitude=_clamp_unit(
                    pair_row.get("resource_change_identity_score")
                ),
                ref="R_code_stats_resource_change_identity",
            )
        )

    if pair_row.get("code_stats_repack_core_policy_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="large_preserved_code_core",
                magnitude=_clamp_unit(pair_row.get("repack_core_score")),
                ref="R_code_stats_repack_core",
            )
        )

    if pair_row.get("code_stats_payload_resource_policy_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="payload_resource_support",
                magnitude=_clamp_unit(pair_row.get("payload_resource_score")),
                ref="R_code_stats_payload_resource",
            )
        )

    if pair_row.get("code_stats_payload_resource_bridge_policy_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="payload_resource_bridge_support",
                magnitude=_clamp_unit(pair_row.get("payload_resource_bridge_score")),
                ref="R_code_stats_payload_resource_bridge",
            )
        )

    if pair_row.get("semantic_multiview_score_policy_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="semantic_multiview_score_promotion",
                magnitude=_clamp_unit(
                    pair_row.get("semantic_multiview_promotion_score")
                ),
                ref=str(
                    pair_row.get("semantic_multiview_promotion_ref")
                    or "R_semantic_multiview_score_promotion"
                ),
            )
        )

    if pair_row.get("framework_shift_evidence_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="framework_shift_evidence",
                magnitude=_clamp_unit(
                    pair_row.get("framework_shift_anchor_containment")
                ),
                ref="R_framework_shift_anchors",
            )
        )

    if pair_row.get("c05_static_evidence_applied") is True:
        evidence.append(
            make_evidence(
                source_stage="pairwise",
                signal_type="c05_static_evidence",
                magnitude=_clamp_unit(pair_row.get("c05_static_evidence_score")),
                ref=str(
                    pair_row.get("c05_static_evidence_ref")
                    or "R_c05_static_evidence"
                ),
            )
        )

    signature_match = pair_row.get("signature_match")
    if isinstance(signature_match, dict) and "score" in signature_match:
        magnitude = _clamp_unit(signature_match.get("score"))
        evidence.append(
            make_evidence(
                source_stage="signing",
                signal_type="signature_match",
                magnitude=magnitude,
                ref="apk_signature",
            )
        )

    return evidence


def collect_evidence_from_screening_layers(
    layers: dict[str, object], stage_name: str = "screening"
) -> list[dict]:
    """Построить Evidence из mapping 'имя слоя' -> per-layer score.

    Все score clamp'аются в [0, 1]. Пустые или не-строковые ключи
    игнорируются. Для REPR-25-вложенного значения берётся канал
    ``jaccard``. `stage_name` по умолчанию 'screening'.
    """
    if not isinstance(layers, dict):
        return []

    stage = _validate_non_empty_string("stage_name", stage_name)

    evidence: list[dict] = []
    for layer, score in layers.items():
        if not isinstance(layer, str) or not layer.strip():
            continue
        if isinstance(score, dict):
            score = score.get("jaccard")
        magnitude = _clamp_unit(score)
        evidence.append(
            make_evidence(
                source_stage=stage,
                signal_type="layer_score",
                magnitude=magnitude,
                ref=layer.strip(),
            )
        )
    return evidence


def collect_all_evidence(
    screening_result: dict | None, pair_row: dict | None
) -> list[dict]:
    """Собрать объединённый Evidence с обоих этапов.

    EXEC-088-WRITERS: reader для интерпретации результата. Берёт уже
    записанное поле `evidence` из `screening_result` (писатель
    `screening_runner`) и из `pair_row` (писатель `pairwise_runner`),
    сохраняет `source_stage` ('screening'/'pairwise'/'signing') каждой
    записи и дедуплицирует по ключу (source_stage, signal_type, ref).
    При дубликатах сохраняется первая встреченная запись.

    Оба аргумента могут быть None. Нестандартные входы (не-dict)
    игнорируются. При обоих None возвращает [].
    """
    combined: list[dict] = []
    for stage_row in (screening_result, pair_row):
        if not isinstance(stage_row, dict):
            continue
        stage_evidence = stage_row.get("evidence")
        if not isinstance(stage_evidence, list):
            continue
        for item in stage_evidence:
            if not isinstance(item, dict):
                continue
            combined.append(item)

    deduplicated: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in combined:
        source_stage = item.get("source_stage")
        signal_type = item.get("signal_type")
        ref = item.get("ref")
        if (
            not isinstance(source_stage, str)
            or not isinstance(signal_type, str)
            or not isinstance(ref, str)
        ):
            continue
        key = (source_stage, signal_type, ref)
        if key in seen:
            continue
        seen.add(key)
        deduplicated.append(item)
    return deduplicated


# ---------------------------------------------------------------------------
# Reader path: человеко-читаемое представление доказательств.
# ---------------------------------------------------------------------------

_STAGE_ORDER = {"screening": 0, "pairwise": 1, "signing": 2}

_STAGE_LABELS = {
    "screening": "Первичный отбор",
    "pairwise": "Углублённое сравнение",
    "signing": "Подпись APK",
}

_SIGNAL_LABELS = {
    "signature_match": "совпадение подписи APK",
    "library_match": "совпадение набора библиотек",
    "library_noise": "библиотечный шум, отделённый от основного кода",
    "icc_overlap": "пересечение ICC-кортежей",
    "framework_shift_evidence": "смена каркаса приложения при сохранении якорей",
    "c05_static_evidence": (
        "статические признаки добавленного кода и изменений APK-контейнера"
    ),
    "manifest_component_delta": "направленное изменение компонентов манифеста",
    "manifest_permission_delta": "изменение имён запрошенных разрешений",
    "manifest_filter_delta": "изменение структуры intent-filter манифеста",
    "semantic_multiview_score_promotion": (
        "семантическое подтверждение по нескольким представлениям"
    ),
}


def _stage_label(stage: str) -> str:
    return _STAGE_LABELS.get(stage, stage)


def _manifest_component_description(item: dict) -> str:
    if item.get("extraction_status") != "complete":
        error = item.get("extraction_error")
        suffix = ": {}".format(error) if isinstance(error, str) and error else ""
        return "не удалось извлечь компоненты манифеста{}".format(suffix)

    fragments: list[str] = []
    for field, label in (("added", "добавлено"), ("removed", "удалено")):
        values = item.get(field)
        if not isinstance(values, list):
            continue
        named = [
            "{} {}".format(value.get("type"), value.get("name"))
            for value in values
            if isinstance(value, dict)
            and isinstance(value.get("type"), str)
            and isinstance(value.get("name"), str)
        ]
        if named:
            fragments.append("{}: {}".format(label, ", ".join(named)))
    if not fragments:
        return "изменений компонентов манифеста нет"
    return "изменение компонентов манифеста; {}".format("; ".join(fragments))


def _manifest_permission_description(item: dict) -> str:
    if item.get("extraction_status") != "complete":
        error = item.get("extraction_error")
        suffix = ": {}".format(error) if isinstance(error, str) and error else ""
        return "Не удалось извлечь имена запрошенных разрешений{}".format(suffix)

    fragments: list[str] = []
    for field, label in (
        ("added", "Добавлены имена запрошенных разрешений"),
        ("removed", "Удалены имена запрошенных разрешений"),
    ):
        values = item.get(field)
        if not isinstance(values, list):
            continue
        names = [value for value in values if isinstance(value, str)]
        if names:
            fragments.append("{}: {}".format(label, ", ".join(names)))
    if not fragments:
        return "Набор имён запрошенных разрешений не изменился"
    return "; ".join(fragments)


def _format_filter_mapping(value: object) -> str:
    if not isinstance(value, dict):
        return "{}"
    return "{" + ", ".join(
        "{}={}".format(key, field_value)
        for key, field_value in sorted(value.items())
        if isinstance(key, str) and isinstance(field_value, str)
    ) + "}"


def _filter_row_description(value: dict) -> str:
    parent_type = value.get("parent_type")
    parent_name = value.get("parent_name")
    if not isinstance(parent_type, str) or not isinstance(
        parent_name, str
    ):
        return "неизвестный компонент"
    details = ["{} {}".format(parent_type, parent_name)]
    actions = value.get("actions")
    if isinstance(actions, list) and actions:
        details.append(
            "action=[{}]".format(
                ", ".join(str(action) for action in actions)
            )
        )
    categories = value.get("categories")
    if isinstance(categories, list) and categories:
        details.append(
            "category=[{}]".format(
                ", ".join(str(category) for category in categories)
            )
        )
    data = value.get("data")
    if isinstance(data, list) and data:
        details.append(
            "data=[{}]".format(
                ", ".join(
                    _format_filter_mapping(entry) for entry in data
                )
            )
        )
    attributes = value.get("attributes")
    if isinstance(attributes, dict) and attributes:
        details.append("attrs={}".format(_format_filter_mapping(attributes)))
    count = value.get("count")
    if isinstance(count, int) and count > 0:
        details.append("count={}".format(count))
    return "; ".join(details)


def _manifest_filter_description(item: dict) -> str:
    if item.get("extraction_status") != "complete":
        error = item.get("extraction_error")
        suffix = ": {}".format(error) if isinstance(error, str) and error else ""
        return "Не удалось извлечь структуру intent-filter{}".format(suffix)

    changes = item.get("atomic_changes")
    if item.get("classification_status") == "observed" and isinstance(changes, list):
        fragments: list[str] = []
        for change in changes:
            operator = change.get("operator_id", "")
            before, after = change.get("before"), change.get("after")
            if operator in {"manifest.filter.add", "manifest.filter.remove"}:
                label, row = (("Добавлен", after) if operator.endswith(".add")
                              else ("Удалён", before))
                fragments.append(f"{label} intent-filter: {_filter_row_description(row)}")
            elif operator == "manifest.filter.move":
                fragments.append("Одинаковая структура intent-filter наблюдается у другого компонента: "
                                 f"{before['parent_type']} {before['parent_name']} → "
                                 f"{_filter_row_description(after)}")
            elif change.get("element_kind") in {"action", "category", "data"}:
                label = "Добавлен" if operator.endswith(".add") else "Удалён"
                element = change.get("element")
                value = _format_filter_mapping(element) if isinstance(element, dict) else str(element)
                row = after if after is not None else before
                fragments.append(f"{label} элемент {change['element_kind']}={value} в intent-filter: "
                                 f"{_filter_row_description(row)}")
        if fragments:
            return ("Наблюдаемое минимальное структурное изменение: " + "; ".join(fragments)
                    + ". История редактирования по двум APK не устанавливается")

    # Structural remove+add is not evidence of deleting and adding a filter.
    fragments = []
    for field, label in (("added", "Структура только в правом APK"),
                         ("removed", "Структура только в левом APK")):
        for value in item.get(field, []):
            if isinstance(value, dict):
                fragments.append(f"{label}: {_filter_row_description(value)}")
    if not fragments:
        return "Структура intent-filter в заявленной области не изменилась"
    return "Тип изменения intent-filter не установлен; " + "; ".join(fragments)


def _method_body_change_description(item: dict) -> str:
    if item.get("comparison_status") != "observed":
        return "Недостаточно совместимых отпечатков для сравнения тел методов"
    methods = item.get("changed_methods")
    names = [value["method_id"] for value in methods
             if isinstance(value, dict) and isinstance(value.get("method_id"), str)] if isinstance(methods, list) else []
    if not names:
        return "В сравниваемых отпечатках методов различия не найдены"
    return "Изменился отпечаток тела метода: {}".format(", ".join(names))


def _call_site_address(value: object) -> str | None:
    if not isinstance(value, dict):
        return None
    parts = (value.get("dex_entry"), value.get("class_descriptor"), value.get("method_signature"))
    if not all(isinstance(part, str) and part for part in parts):
        return None
    return "{}:{}->{}".format(*parts)


def _added_call_site_description(item: dict) -> str:
    status = item.get("status")
    if status == "no_change":
        return "В сравниваемых последовательностях инструкций добавленный вызов не найден"
    if status != "success":
        return "Точный адрес добавленного вызова недоступен"
    caller = _call_site_address(item.get("caller"))
    callee = _call_site_address(item.get("callee"))
    instruction = item.get("instruction")
    index = instruction.get("instruction_index") if isinstance(instruction, dict) else None
    canonical = instruction.get("canonical_smali") if isinstance(instruction, dict) else None
    if caller is None or callee is None or type(index) is not int or not isinstance(canonical, str):
        return "Точный адрес добавленного вызова недоступен"
    return (
        "Добавлен вызов в {caller}, индекс инструкции {index} "
        "(от нуля в декодированном smali): {instruction}; цель {callee}"
    ).format(
        caller=caller,
        index=index,
        instruction=canonical,
        callee=callee,
    )


def _signal_description(signal_type: str, ref: str, item: dict | None = None) -> str:
    if signal_type == "layer_score":
        return "сходство по слою {}".format(ref)
    if signal_type == "manifest_component_delta" and isinstance(item, dict):
        return _manifest_component_description(item)
    if signal_type == "manifest_permission_delta" and isinstance(item, dict):
        return _manifest_permission_description(item)
    if signal_type == "manifest_filter_delta" and isinstance(item, dict):
        return _manifest_filter_description(item)
    if signal_type == "method_body_change" and isinstance(item, dict):
        return _method_body_change_description(item)
    if signal_type == "added_call_site" and isinstance(item, dict):
        return _added_call_site_description(item)
    if signal_type in _SIGNAL_LABELS:
        return _SIGNAL_LABELS[signal_type]
    return "сигнал {}".format(signal_type)


def _evidence_sort_key(item: dict) -> tuple[int, int, float]:
    stage = item.get("source_stage", "")
    stage_order = _STAGE_ORDER.get(stage, 99)
    try:
        magnitude = float(item.get("magnitude", 0.0))
    except (TypeError, ValueError):
        magnitude = 0.0
    signal_priority = (
        0
        if item.get("signal_type")
        in {
            "manifest_component_delta",
            "manifest_permission_delta",
            "manifest_filter_delta",
            "method_body_change",
            "added_call_site",
        }
        and magnitude > 0.0
        else 1
    )
    # magnitude по убыванию -> отрицательный ключ
    return (stage_order, signal_priority, -magnitude)


def format_evidence_as_text(
    evidence_list: list[dict], max_items: int = 20
) -> list[str]:
    """Форматировать список Evidence в человеко-читаемые строки.

    Каждая запись превращается в строку формата
    `"<Этап>: <описание сигнала> (сила ≈ <m>, источник: <ref>)"`.
    Пустой список возвращает одну строку-заглушку.

    Сортировка: сначала по `source_stage`
    (screening -> pairwise -> signing), затем по magnitude убыванию.
    Максимум `max_items` строк.
    """
    if not isinstance(evidence_list, list) or len(evidence_list) == 0:
        return ["Нет доказательств для этой пары."]

    valid_items: list[dict] = [
        item for item in evidence_list if isinstance(item, dict)
    ]
    valid_items.sort(key=_evidence_sort_key)

    try:
        limit = int(max_items)
    except (TypeError, ValueError):
        limit = 20
    if limit < 0:
        limit = 0

    lines: list[str] = []
    for item in valid_items[:limit]:
        stage = str(item.get("source_stage", ""))
        signal_type = str(item.get("signal_type", ""))
        ref = str(item.get("ref", ""))
        try:
            magnitude = float(item.get("magnitude", 0.0))
        except (TypeError, ValueError):
            magnitude = 0.0
        lines.append(
            "{stage}: {desc} (сила ≈ {magnitude:.2f}, источник: {ref})".format(
                stage=_stage_label(stage),
                desc=_signal_description(signal_type, ref, item),
                magnitude=magnitude,
                ref=ref,
            )
        )
    return lines


def format_evidence_summary(evidence_list: list[dict]) -> dict:
    """Агрегировать статистику по списку Evidence.

    Возвращает dict с ключами `total`, `by_stage`, `top_signals`
    (до 5 записей), `average_magnitude` и `max_magnitude_signal`.
    На пустом списке `total=0`, `average_magnitude=None`,
    `max_magnitude_signal=None`.
    """
    summary: dict = {
        "total": 0,
        "by_stage": {"screening": 0, "pairwise": 0, "signing": 0},
        "top_signals": [],
        "average_magnitude": None,
        "max_magnitude_signal": None,
    }
    if not isinstance(evidence_list, list):
        return summary

    valid_items: list[dict] = [
        item for item in evidence_list if isinstance(item, dict)
    ]
    if len(valid_items) == 0:
        return summary

    magnitudes: list[float] = []
    for item in valid_items:
        stage = str(item.get("source_stage", ""))
        if stage in summary["by_stage"]:
            summary["by_stage"][stage] += 1
        else:
            summary["by_stage"][stage] = summary["by_stage"].get(stage, 0) + 1
        try:
            magnitudes.append(float(item.get("magnitude", 0.0)))
        except (TypeError, ValueError):
            magnitudes.append(0.0)

    summary["total"] = len(valid_items)
    summary["average_magnitude"] = sum(magnitudes) / len(magnitudes)

    def _record_brief(record: dict) -> dict:
        try:
            magnitude_value = float(record.get("magnitude", 0.0))
        except (TypeError, ValueError):
            magnitude_value = 0.0
        return {
            "stage": str(record.get("source_stage", "")),
            "type": str(record.get("signal_type", "")),
            "ref": str(record.get("ref", "")),
            "magnitude": magnitude_value,
        }

    sorted_items = sorted(
        valid_items,
        key=lambda item: -(
            float(item.get("magnitude", 0.0))
            if isinstance(item.get("magnitude"), (int, float))
            else 0.0
        ),
    )
    summary["top_signals"] = [
        _record_brief(item) for item in sorted_items[:5]
    ]
    summary["max_magnitude_signal"] = _record_brief(sorted_items[0])
    return summary


def _collect_pair_notes(pair_row: dict) -> list[str]:
    notes: list[str] = []
    reason = pair_row.get("analysis_failed_reason")
    if isinstance(reason, str) and reason == "budget_exceeded":
        notes.append(
            "Пара прервана по жёсткому лимиту времени (инцидент)."
        )
    timeout_info = pair_row.get("timeout_info")
    if isinstance(timeout_info, dict):
        timeout_sec = timeout_info.get("pair_timeout_sec")
        stage = timeout_info.get("stage")
        notes.append(
            "Таймаут: {timeout} сек на этапе {stage}.".format(
                timeout=timeout_sec if timeout_sec is not None else "?",
                stage=stage if stage is not None else "?",
            )
        )
    if pair_row.get("shortcut_applied") is True:
        notes.append(
            "Применён сокращённый путь: высокое доверие + совпадение подписи."
        )
    signature_match = pair_row.get("signature_match")
    if (
        isinstance(signature_match, dict)
        and signature_match.get("status") == "mismatch"
    ):
        notes.append("Внимание: подписи APK не совпадают.")
    return notes


def describe_pair_evidence(
    pair_row: dict, screening_result: dict | None = None
) -> dict:
    """Главный reader: собрать связное представление доказательств пары.

    Возвращает dict со следующими ключами:
    `pair_id`, `verdict`, `similarity_score`, `evidence_lines`
    (человеко-читаемые строки), `summary` (агрегат) и `notes`
    (человеко-читаемые замечания о таймаутах, сокращённом пути
    и несовпадении подписей).

    Использует `collect_all_evidence` для объединения Evidence
    со всех этапов с дедупликацией.
    """
    if not isinstance(pair_row, dict):
        pair_row_safe: dict = {}
    else:
        pair_row_safe = pair_row

    evidence = collect_all_evidence(screening_result, pair_row_safe)
    evidence_lines = format_evidence_as_text(evidence)
    summary = format_evidence_summary(evidence)

    library_reduced = pair_row_safe.get("library_reduced_score")
    full_similarity = pair_row_safe.get("full_similarity_score")
    similarity_score: float | int | None
    if library_reduced is not None:
        similarity_score = library_reduced
    else:
        similarity_score = full_similarity

    pair_id_value = pair_row_safe.get("pair_id", "")
    pair_id = pair_id_value if isinstance(pair_id_value, str) else ""
    verdict_value = pair_row_safe.get("status", "unknown")
    verdict = verdict_value if isinstance(verdict_value, str) else "unknown"

    return {
        "pair_id": pair_id,
        "verdict": verdict,
        "similarity_score": similarity_score,
        "evidence_lines": evidence_lines,
        "summary": summary,
        "notes": _collect_pair_notes(pair_row_safe),
    }


# ---------------------------------------------------------------------------
# Markdown renderer (EXEC-EVIDENCE-RENDERER-MARKDOWN).
# Назначение: единый markdown-блок с доказательствами для веб-сервиса
# и отчётов интерпретации. Чистый markdown, никакого html.
# ---------------------------------------------------------------------------

_MARKDOWN_SIGNAL_LABELS_RU = {
    "layer_score": "Оценка по слою",
    "signature_match": "Совпадение подписи APK",
    "library_noise": "Библиотечный шум",
    "framework_shift_evidence": "Смена каркаса приложения",
    "c05_static_evidence": "Статические признаки добавленного кода",
    "manifest_component_delta": "Изменение компонентов манифеста",
    "manifest_permission_delta": "Изменение имён запрошенных разрешений",
    "manifest_filter_delta": "Изменение структуры intent-filter",
    "added_call_site": "Точный адрес добавленного вызова",
    "shortcut_applied": "Применён короткий путь",
    "timeout": "Превышен лимит времени",
}

_MARKDOWN_SIGNAL_LABELS_EN = {
    "layer_score": "Layer score",
    "signature_match": "APK signature match",
    "library_noise": "Library noise",
    "framework_shift_evidence": "Framework shift evidence",
    "c05_static_evidence": "Static added-code evidence",
    "manifest_component_delta": "Manifest component delta",
    "manifest_permission_delta": "Requested permission name delta",
    "manifest_filter_delta": "Manifest intent-filter structure delta",
    "added_call_site": "Exact added call site",
    "shortcut_applied": "Shortcut applied",
    "timeout": "Timeout exceeded",
}

_MARKDOWN_TEXTS = {
    "ru": {
        "header": "## Доказательства",
        "total_line": "Всего сигналов: {count}",
        "empty": "Доказательств не найдено.",
        "table_header": "| Этап | Тип сигнала | Сила | Источник |",
        "table_divider": "| --- | --- | --- | --- |",
        "summary_header": "### Сводка по этапам",
        "summary_row": "- {stage}: {count} {word}, средняя сила {avg:.2f}",
        "signal_word_one": "сигнал",
        "signal_word_few": "сигнала",
        "signal_word_many": "сигналов",
    },
    "en": {
        "header": "## Evidence",
        "total_line": "Total signals: {count}",
        "empty": "No evidence found.",
        "table_header": "| Stage | Signal type | Strength | Source |",
        "table_divider": "| --- | --- | --- | --- |",
        "summary_header": "### Stage summary",
        "summary_row": "- {stage}: {count} {word}, avg strength {avg:.2f}",
        "signal_word_one": "signal",
        "signal_word_few": "signals",
        "signal_word_many": "signals",
    },
}


def _signal_label_markdown(signal_type: str, locale: str) -> str:
    if locale == "en":
        return _MARKDOWN_SIGNAL_LABELS_EN.get(signal_type, signal_type)
    return _MARKDOWN_SIGNAL_LABELS_RU.get(signal_type, signal_type)


def _russian_signal_word(count: int, texts: dict) -> str:
    mod_ten = count % 10
    mod_hundred = count % 100
    if mod_ten == 1 and mod_hundred != 11:
        return texts["signal_word_one"]
    if 2 <= mod_ten <= 4 and (mod_hundred < 10 or mod_hundred >= 20):
        return texts["signal_word_few"]
    return texts["signal_word_many"]


# ---------------------------------------------------------------------------
# EXEC-HINT-20-EVIDENCE-CANON: канонический вывод hint-строки из Evidence.
#
# `Evidence` — источник фактов. `hint` — производная человеко-читаемая
# строка, построенная функцией `format_hint_from_evidence(evidence) -> str`.
# Инварианты:
# - факты в hint ⊆ факты в Evidence (hint не может содержать сигнал,
#   которого нет в Evidence);
# - пустой Evidence (пустой список / None / не-список / только невалидные
#   записи) -> пустая/дефолтная строка, без исключений.
#
# Канонический документ: `system/result-interpretation-contract-v1.md`.
# ---------------------------------------------------------------------------

_HINT_EMPTY_DEFAULT = ""


def _hint_fragment(item: dict) -> str | None:
    """Сформировать одну человеко-читаемую часть hint из записи Evidence.

    Возвращает None для некорректных записей — такие записи в hint
    не попадают (инвариант: hint ⊆ Evidence).
    """
    if not isinstance(item, dict):
        return None
    signal_type = item.get("signal_type")
    ref = item.get("ref")
    if not isinstance(signal_type, str) or not signal_type.strip():
        return None
    if not isinstance(ref, str) or not ref.strip():
        return None
    try:
        magnitude = float(item.get("magnitude", 0.0))
    except (TypeError, ValueError):
        return None

    if signal_type == "manifest_component_delta":
        return _manifest_component_description(item)
    if signal_type == "manifest_permission_delta":
        return _manifest_permission_description(item)
    if signal_type == "manifest_filter_delta":
        return _manifest_filter_description(item)
    if signal_type == "method_body_change":
        return _method_body_change_description(item)
    if signal_type == "added_call_site":
        return _added_call_site_description(item)

    if signal_type == "layer_score":
        return "{ref}={magnitude:.2f}".format(ref=ref.strip(), magnitude=magnitude)
    if signal_type == "signature_match":
        return "{ref}={magnitude:.2f} (подпись)".format(
            ref=ref.strip(), magnitude=magnitude
        )
    return "{ref}:{signal}={magnitude:.2f}".format(
        ref=ref.strip(),
        signal=signal_type.strip(),
        magnitude=magnitude,
    )


def format_hint_from_evidence(evidence_list: object) -> str:
    """Сформировать единую hint-строку из списка Evidence.

    Канонический путь: Evidence -> hint. Инварианты:
    - факты в hint ⊆ факты в Evidence (каждая часть строки построена по
      валидной evidence-записи, других фактов hint не вносит);
    - пустой/невалидный вход -> возвращается пустая строка ``""``
      (безопасный дефолт для raw-режима, когда hint не показывается);
    - функция не бросает исключений на любых некорректных входах.
    """
    if not isinstance(evidence_list, list):
        return _HINT_EMPTY_DEFAULT

    fragments: list[str] = []
    for item in evidence_list:
        fragment = _hint_fragment(item)
        if fragment is not None:
            fragments.append(fragment)

    if len(fragments) == 0:
        return _HINT_EMPTY_DEFAULT

    return "; ".join(fragments)


def render_single_evidence(evidence: dict, locale: str = "ru") -> str:
    """Сформировать одну строку markdown-таблицы для Evidence-записи.

    Возвращает строку формата `| <этап> | <тип> | <сила> | <источник> |`.
    Не-dict или отсутствующие поля заменяются на безопасные дефолты.
    """
    if not isinstance(evidence, dict):
        return "| | | 0.00 | |"
    stage_raw = evidence.get("source_stage", "")
    stage = stage_raw if isinstance(stage_raw, str) else ""
    signal_type_raw = evidence.get("signal_type", "")
    signal_type = signal_type_raw if isinstance(signal_type_raw, str) else ""
    ref_raw = evidence.get("ref", "")
    ref = ref_raw if isinstance(ref_raw, str) else ""
    try:
        magnitude = float(evidence.get("magnitude", 0.0))
    except (TypeError, ValueError):
        magnitude = 0.0
    signal = _signal_label_markdown(signal_type, locale)
    if signal_type == "manifest_component_delta":
        signal = "{}: {}".format(signal, _manifest_component_description(evidence))
    if signal_type == "manifest_permission_delta":
        signal = "{}: {}".format(signal, _manifest_permission_description(evidence))
    if signal_type == "manifest_filter_delta":
        signal = "{}: {}".format(signal, _manifest_filter_description(evidence))
    if signal_type == "method_body_change":
        # Markdown проходит через HTML-рендер: <init> должен остаться текстом,
        # а разделитель | внутри идентификатора — содержимым одной ячейки.
        signal = escape(_method_body_change_description(evidence)).replace("|", "&#124;")
    if signal_type == "added_call_site":
        signal = escape(_added_call_site_description(evidence)).replace("|", "&#124;")
    return "| {stage} | {signal} | {magnitude:.2f} | {ref} |".format(
        stage=stage,
        signal=signal,
        magnitude=magnitude,
        ref=ref,
    )


def evidence_to_markdown_block(
    evidence_list: list[dict], locale: str = "ru"
) -> str:
    """Отрендерить список Evidence в markdown-блок.

    Формат:
    - Заголовок «## Доказательства» (en: «## Evidence»);
    - Строка «Всего сигналов: N» (en: «Total signals: N»);
    - При пустом списке — текст «Доказательств не найдено.»;
    - Иначе — markdown-таблица (Этап | Тип сигнала | Сила | Источник)
      и блок «Сводка по этапам» с агрегатом по `source_stage`.

    Чистый markdown, никакого html. `locale` принимает "ru" или "en";
    неизвестное значение трактуется как "ru".
    """
    locale_key = locale if locale in _MARKDOWN_TEXTS else "ru"
    texts = _MARKDOWN_TEXTS[locale_key]

    valid_items: list[dict] = []
    if isinstance(evidence_list, list):
        valid_items = [item for item in evidence_list if isinstance(item, dict)]

    lines: list[str] = [texts["header"], ""]
    lines.append(texts["total_line"].format(count=len(valid_items)))
    lines.append("")

    if len(valid_items) == 0:
        lines.append(texts["empty"])
        return "\n".join(lines).rstrip() + "\n"

    lines.append(texts["table_header"])
    lines.append(texts["table_divider"])
    for item in valid_items:
        lines.append(render_single_evidence(item, locale_key))
    lines.append("")

    stage_counts: dict[str, int] = {}
    stage_magnitudes: dict[str, list[float]] = {}
    stage_first_seen: list[str] = []
    for item in valid_items:
        stage_raw = item.get("source_stage", "")
        stage = stage_raw if isinstance(stage_raw, str) and stage_raw else "—"
        if stage not in stage_counts:
            stage_counts[stage] = 0
            stage_magnitudes[stage] = []
            stage_first_seen.append(stage)
        stage_counts[stage] += 1
        try:
            stage_magnitudes[stage].append(float(item.get("magnitude", 0.0)))
        except (TypeError, ValueError):
            stage_magnitudes[stage].append(0.0)

    lines.append(texts["summary_header"])
    for stage in stage_first_seen:
        count = stage_counts[stage]
        magnitudes = stage_magnitudes[stage]
        avg = sum(magnitudes) / len(magnitudes) if magnitudes else 0.0
        if locale_key == "ru":
            word = _russian_signal_word(count, texts)
        else:
            word = (
                texts["signal_word_one"]
                if count == 1
                else texts["signal_word_many"]
            )
        lines.append(
            texts["summary_row"].format(
                stage=stage, count=count, word=word, avg=avg
            )
        )

    return "\n".join(lines).rstrip() + "\n"
