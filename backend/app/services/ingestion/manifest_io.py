"""核验清单 JSON/CSV 的读取、展平与原子写入。"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

LIST_FIELDS = {"applicable_grades", "applicable_student_types", "attachment_links", "review_reasons"}
BOOL_FIELDS = {
    "is_expired",
    "is_expired_override",
    "is_pinned",
    "keep_forever",
    "review_required",
}


class ManifestError(ValueError):
    """清单缺失、格式损坏或字段不是对象列表。"""


def _decode_jsonish(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return []
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        if ";" in text or "," in text:
            return [part.strip() for part in text.replace("；", ";").split(";") if part.strip()]
        return [text]


def _decode_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "是"}


def _normalize_item(item: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(item)
    for field in LIST_FIELDS:
        if field in normalized:
            normalized[field] = _decode_jsonish(normalized[field])
    for field in BOOL_FIELDS:
        if field in normalized and normalized[field] is not None:
            normalized[field] = _decode_bool(normalized[field])
    return normalized


def _read_json(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"读取 JSON 清单失败：{path}（{exc}）") from exc
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ManifestError(f"清单 {path} 必须包含 items 数组")
    if not all(isinstance(item, dict) for item in items):
        raise ManifestError(f"清单 {path} 的 items 中存在非对象条目")
    return [_normalize_item(item) for item in items]


def _read_csv(path: Path) -> list[dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    except OSError as exc:
        raise ManifestError(f"读取 CSV 清单失败：{path}（{exc}）") from exc
    return [_normalize_item({key: value for key, value in row.items() if key}) for row in rows]


def read_manifest(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise ManifestError(f"核验清单不存在：{path}")
    suffix = path.suffix.lower()
    if suffix == ".json":
        return _read_json(path)
    if suffix == ".csv":
        return _read_csv(path)
    raise ManifestError(f"不支持的清单格式：{path.suffix}（仅支持 JSON/CSV）")


def write_manifest_json(path: Path, items: list[dict[str, Any]], *, extra: dict[str, Any] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"items": items}
    if extra:
        payload.update(extra)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    temporary.replace(path)


def _csv_value(value: Any) -> Any:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else value


def write_manifest_csv(path: Path, items: list[dict[str, Any]]) -> None:
    if not items:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8-sig")
        return

    fieldnames: list[str] = []
    for item in items:
        for key in item:
            if key not in fieldnames:
                fieldnames.append(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for item in items:
            writer.writerow({key: _csv_value(item.get(key)) for key in fieldnames})
    temporary.replace(path)
