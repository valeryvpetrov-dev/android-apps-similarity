"""Именованные различия отпечатков тела метода, только для объяснения пары APK.

Baseline: 14909ad0; канал R_method_body_change, схема v1, решение evidence_only.
Граница: итоговая оценка и профиль не меняются. Положительное свидетельство —
общий точный ID и разные отпечатки одного представления с одинаковым backend.
Область: наблюдаемые opcode, а не операнды, исходный текст или точная инструкция.
Известные ограничения: переименования, коллизии, дубли ID в multidex и неполное
извлечение. Равные/отсутствующие отпечатки не доказывают неизменность тела.
Перекрывающий путь не заявлен; отсутствие сигнала никогда не штрафует пару.
Проверки: изменённый общий ID, равенство, новые/удалённые ID, несовместимые
настройки и недоступное извлечение. Нового извлечения и декомпиляции здесь нет.
"""
from __future__ import annotations

import re
from typing import Any


_METHOD_ID = re.compile(r"L[^;\s]+;->[^\s(]+\([^)]*\)\S+")
_FINGERPRINT = re.compile(r"([BS]):[0-9a-fA-F]{16}|(T):(?:T1)?[0-9a-fA-F]{70}")
_OBSERVATION_FIELDS = {"method_fingerprints", "total_methods", "extraction_status", "error"}


def _compatible_views(left: Any, right: Any, mode: str) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    if left.get("mode") != mode or right.get("mode") != mode:
        return False
    for view in (left, right):
        if view.get("extraction_status") in {"failed", "unavailable", "analysis_failed", "tool_unavailable", "timeout"} or view.get("error"):
            return False
    # Старый shingled bundle не сохраняет размер окна: не угадываем его.
    if mode == "v4_shingled" and (
        type(left.get("shingle_size")) is not int or left["shingle_size"] <= 0
    ):
        return False
    left_spec = {k: v for k, v in left.items() if k not in _OBSERVATION_FIELDS}
    right_spec = {k: v for k, v in right.items() if k not in _OBSERVATION_FIELDS}
    return left_spec == right_spec


def _valid_methods(view: dict) -> dict[str, str]:
    raw = view.get("method_fingerprints")
    if not isinstance(raw, dict):
        return {}
    return {
        method_id: fingerprint
        for method_id, fingerprint in raw.items()
        if isinstance(method_id, str) and _METHOD_ID.fullmatch(method_id)
        and isinstance(fingerprint, str) and _FINGERPRINT.fullmatch(fingerprint)
    }


def build_method_body_change_evidence(
    views_a: dict[str, Any], views_b: dict[str, Any], selected_layers: list[str],
) -> dict[str, Any]:
    """Сравнить уже извлечённые общие ID; отсутствие никогда не является фактом."""
    result: dict[str, Any] = {
        "schema_version": "method-body-change-evidence-v1",
        "source_stage": "pairwise", "signal_type": "method_body_change",
        "ref": "R_method_body_change", "role": "evidence_only",
        "evidence_role": "evidence_only", "score_effect": "none",
        "score_included": False, "magnitude": 0.0,
        "extraction_status": "unknown", "comparison_status": "unavailable",
        "representation": None, "representation_mode": None,
        "representation_parameters": None, "backends": [],
        "changed_methods": [], "compared_method_count": 0,
        "absence_claimed": False, "reason": "compatible_method_fingerprints_unavailable",
    }
    if "code" not in selected_layers:
        result["reason"] = "code_layer_not_selected"
        return result
    for representation, mode in (("code_v4_shingled", "v4_shingled"), ("code_v4", "v4")):
        left_view, right_view = views_a.get(representation), views_b.get(representation)
        if not _compatible_views(left_view, right_view, mode):
            continue
        left, right = _valid_methods(left_view), _valid_methods(right_view)
        if not left or not right:
            continue
        compared = [method_id for method_id in sorted(left.keys() & right.keys())
                    if left[method_id][:2] == right[method_id][:2]]
        if not compared:
            continue
        changed = [
            {"method_id": method_id, "left_fingerprint": left[method_id],
             "right_fingerprint": right[method_id], "backend": left[method_id][0]}
            for method_id in compared if left[method_id] != right[method_id]
        ]
        result.update({
            "comparison_status": "observed", "representation": representation,
            "representation_mode": mode,
            "representation_parameters": {
                key: value for key, value in left_view.items()
                if key not in _OBSERVATION_FIELDS | {"mode"}
            },
            "backends": sorted({left[method_id][0] for method_id in compared}),
            "changed_methods": changed, "compared_method_count": len(compared),
            "magnitude": 1.0 if changed else 0.0, "reason": None,
        })
        return result
    return result
