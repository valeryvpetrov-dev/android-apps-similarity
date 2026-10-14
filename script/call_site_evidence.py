"""Точный адрес единственного добавленного вызова, только как свидетельство.

Канал читает уже существующие каталоги apktool и не влияет на итоговую оценку.
Он намеренно покрывает только одинаковые полные идентификаторы методов и одно
однозначное вставочное изменение полной последовательности smali-инструкций.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SCHEMA_VERSION = "added-call-site-evidence-v1"
INDEX_BASIS = "decoded_smali_executable_instruction_index_0_based"
MAX_SMALI_FILES = 20_000
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_METHODS = 200_000
MAX_INSTRUCTIONS = 4_000_000

_DEX_DIR = re.compile(r"smali(?:_classes((?:[2-9]|[1-9][0-9]+)))?")
_CLASS = re.compile(r"^\.class(?:\s+\S+)*\s+(L[^;\s]+;)$")
_METHOD = re.compile(r"^\.method(?:\s+\S+)*\s+([^\s]+\([^)]*\)\S+)$")
_OPCODE = re.compile(r"^[a-z][a-z0-9/-]*(?:\s|$)")
_CALL = re.compile(
    r"^invoke-[a-z0-9/-]+\s+\{[^}]*\},\s*(L[^;\s]+;)->([^\s,]+)$"
)
_PAYLOAD_START = {".array-data", ".packed-switch", ".sparse-switch"}
_PAYLOAD_END = {".end array-data", ".end packed-switch", ".end sparse-switch"}


class _UnsupportedSmali(ValueError):
    pass


class _ScanLimit(ValueError):
    pass


@dataclass(frozen=True)
class _Method:
    dex_entry: str
    class_descriptor: str
    method_signature: str
    instructions: tuple[str, ...]

    @property
    def method_id(self) -> str:
        return "{}->{}".format(self.class_descriptor, self.method_signature)


def _base_result(reason: str, completeness: str = "unknown") -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "source_stage": "pairwise",
        "signal_type": "added_call_site",
        "ref": "R_added_call_site",
        "role": "evidence_only",
        "evidence_role": "evidence_only",
        "score_effect": "none",
        "score_included": False,
        "extraction_status": "unknown",
        "absence_claimed": False,
        "magnitude": 0.0,
        "status": "unknown",
        "change_type": None,
        "reason": reason,
        "completeness": completeness,
        "caller": None,
        "instruction": None,
        "callee": None,
    }


def _strip_comment(line: str) -> str:
    quoted = False
    escaped = False
    result: list[str] = []
    for char in line:
        if escaped:
            result.append(char)
            escaped = False
            continue
        if quoted and char == "\\":
            result.append(char)
            escaped = True
            continue
        if char == '"':
            quoted = not quoted
            result.append(char)
            continue
        if char == "#" and not quoted:
            break
        result.append(char)
    if quoted:
        raise _UnsupportedSmali("unterminated_string_literal")
    return "".join(result).strip()


def _canonical_instruction(line: str) -> str:
    clean = _strip_comment(line)
    # Внутренние пробелы, в том числе внутри строковых операндов, значимы.
    # Отбрасываем только отступ и хвост, чтобы не свести сравнение к opcode.
    return clean


def _dex_entry(directory_name: str) -> str:
    match = _DEX_DIR.fullmatch(directory_name)
    if not match:
        raise _UnsupportedSmali("unsupported_smali_directory")
    suffix = match.group(1)
    return "classes{}.dex".format(suffix or "")


def _parse_smali(path: Path, dex_entry: str) -> list[_Method]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise _UnsupportedSmali("unreadable_smali") from error

    class_descriptor: str | None = None
    method_signature: str | None = None
    instructions: list[str] = []
    methods: list[_Method] = []
    payload_end: str | None = None

    for raw_line in lines:
        line = _strip_comment(raw_line)
        if not line:
            continue
        class_match = _CLASS.fullmatch(line)
        if class_match and method_signature is None:
            if class_descriptor is not None and class_descriptor != class_match.group(1):
                raise _UnsupportedSmali("multiple_class_directives")
            class_descriptor = class_match.group(1)
            continue

        if method_signature is None:
            method_match = _METHOD.fullmatch(line)
            if method_match:
                if class_descriptor is None:
                    raise _UnsupportedSmali("method_before_class")
                method_signature = method_match.group(1)
                instructions = []
            continue

        if line.startswith(".method"):
            raise _UnsupportedSmali("nested_method")
        if line.startswith(".annotation") or line.startswith(".subannotation"):
            # Значения аннотаций синтаксически похожи на инструкции. В этой
            # ограниченной версии не угадываем их границы и не искажаем индекс.
            raise _UnsupportedSmali("unsupported_method_annotation")
        if payload_end is not None:
            if line == payload_end:
                payload_end = None
            continue
        payload_directive = line.split(maxsplit=1)[0]
        if payload_directive in _PAYLOAD_START:
            payload_end = ".end " + payload_directive[1:]
            continue
        if line in _PAYLOAD_END:
            raise _UnsupportedSmali("payload_end_without_start")
        if line == ".end method":
            methods.append(
                _Method(
                    dex_entry=dex_entry,
                    class_descriptor=class_descriptor,
                    method_signature=method_signature,
                    instructions=tuple(instructions),
                )
            )
            method_signature = None
            instructions = []
            continue
        if line.startswith(".") or line.startswith(":"):
            continue
        canonical = _canonical_instruction(line)
        if not _OPCODE.match(canonical):
            raise _UnsupportedSmali("unsupported_instruction_line")
        instructions.append(canonical)

    if method_signature is not None or payload_end is not None:
        raise _UnsupportedSmali("unterminated_method_or_payload")
    if class_descriptor is None:
        raise _UnsupportedSmali("missing_class_directive")
    return methods


def _inventory(decoded_dir: str | Path | None) -> dict[str, list[_Method]]:
    if not isinstance(decoded_dir, (str, Path)) or not str(decoded_dir):
        raise FileNotFoundError("missing_decoded_dir")
    root = Path(decoded_dir)
    if not root.is_dir():
        raise FileNotFoundError("missing_decoded_dir")

    smali_dirs = sorted(
        child for child in root.iterdir()
        if child.is_dir() and _DEX_DIR.fullmatch(child.name)
    )
    files: list[tuple[Path, str]] = []
    total_bytes = 0
    for smali_dir in smali_dirs:
        dex_entry = _dex_entry(smali_dir.name)
        # rglob остаётся ленивым: предел файлов проверяется до накопления
        # неограниченного списка путей.
        for path in smali_dir.rglob("*.smali"):
            if not path.is_file():
                continue
            files.append((path, dex_entry))
            if len(files) > MAX_SMALI_FILES:
                raise _ScanLimit("smali_file_limit_exceeded")
            try:
                total_bytes += path.stat().st_size
            except OSError as error:
                raise _UnsupportedSmali("unreadable_smali") from error
            if total_bytes > MAX_TOTAL_BYTES:
                raise _ScanLimit("smali_byte_limit_exceeded")

    inventory: dict[str, list[_Method]] = {}
    method_count = 0
    instruction_count = 0
    for path, dex_entry in files:
        for method in _parse_smali(path, dex_entry):
            method_count += 1
            instruction_count += len(method.instructions)
            if method_count > MAX_METHODS or instruction_count > MAX_INSTRUCTIONS:
                raise _ScanLimit("smali_content_limit_exceeded")
            inventory.setdefault(method.method_id, []).append(method)
    return inventory


def _unique_insertion(left: tuple[str, ...], right: tuple[str, ...]) -> tuple[int, str] | None:
    if len(right) != len(left) + 1:
        return None
    left_size = len(left)
    prefix_size = 0
    while prefix_size < left_size and left[prefix_size] == right[prefix_size]:
        prefix_size += 1

    suffix_size = 0
    while (
        suffix_size < left_size
        and left[left_size - suffix_size - 1] == right[left_size - suffix_size]
    ):
        suffix_size += 1

    first_candidate = left_size - suffix_size
    last_candidate = prefix_size
    if first_candidate > last_candidate:
        return None
    if first_candidate < last_candidate:
        raise _UnsupportedSmali("ambiguous_insertion_position")
    return first_candidate, right[first_candidate]


def _address(method: _Method) -> dict[str, str]:
    return {
        "dex_entry": method.dex_entry,
        "class_descriptor": method.class_descriptor,
        "method_signature": method.method_signature,
    }


def build_added_call_site_evidence(
    decoded_a: str | Path | None,
    decoded_b: str | Path | None,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    """Вернуть адрес одного доказанного добавленного вызова или честный отказ."""
    if reason is not None:
        return _base_result(reason)
    try:
        left = _inventory(decoded_a)
        right = _inventory(decoded_b)
    except FileNotFoundError:
        return _base_result("missing_decoded_dir")
    except _ScanLimit as error:
        return _base_result(str(error))
    except _UnsupportedSmali as error:
        return _base_result(str(error), completeness="bounded")
    except OSError:
        return _base_result("decoded_scan_failed")

    if not left or not right:
        return _base_result("empty_method_inventory")
    if left.keys() != right.keys():
        return _base_result("method_identifier_set_changed", completeness="bounded")
    common_ids = sorted(left.keys() & right.keys())
    if not common_ids:
        return _base_result("no_common_method_identifiers", completeness="bounded")

    found: list[tuple[_Method, int, str, _Method]] = []
    compared = 0
    for method_id in common_ids:
        left_methods, right_methods = left[method_id], right[method_id]
        if len(left_methods) != 1 or len(right_methods) != 1:
            return _base_result("caller_declaration_not_unique", completeness="bounded")
        left_method, right_method = left_methods[0], right_methods[0]
        if left_method.dex_entry != right_method.dex_entry:
            return _base_result("method_dex_entry_changed", completeness="bounded")
        compared += 1
        if left_method.instructions == right_method.instructions:
            continue
        try:
            insertion = _unique_insertion(left_method.instructions, right_method.instructions)
        except _UnsupportedSmali as error:
            return _base_result(str(error), completeness="bounded")
        if insertion is None:
            return _base_result("non_insertion_method_change", completeness="bounded")
        index, instruction = insertion
        target_match = _CALL.fullmatch(instruction)
        if not target_match:
            return _base_result("inserted_instruction_is_not_supported_call", completeness="bounded")
        callee_id = "{}->{}".format(target_match.group(1), target_match.group(2))
        declarations = right.get(callee_id, [])
        if len(declarations) != 1:
            return _base_result("callee_declaration_not_unique", completeness="bounded")
        found.append((right_method, index, instruction, declarations[0]))

    if compared == 0:
        return _base_result("no_common_method_identifiers", completeness="bounded")
    if not found:
        result = _base_result(
            "added_call_not_found_in_compared_instruction_sequences",
            completeness="bounded",
        )
        result["status"] = "no_change"
        return result
    if len(found) != 1:
        return _base_result("multiple_added_calls", completeness="bounded")

    caller, index, instruction, callee = found[0]
    result = _base_result(reason="", completeness="bounded")
    result.update(
        {
            "magnitude": 1.0,
            "status": "success",
            "change_type": "added_call",
            "reason": None,
            "caller": _address(caller),
            "instruction": {
                "instruction_index": index,
                "index_basis": INDEX_BASIS,
                "canonical_smali": instruction,
            },
            "callee": _address(callee),
        }
    )
    return result
