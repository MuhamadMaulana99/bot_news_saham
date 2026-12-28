"""Helper baca/tulis file JSON yang dipakai bersama oleh store lokal."""

import json
import os


def load_json(path: str, default, expected_type=None):
    """Baca JSON; kembalikan default bila file tidak ada/rusak/tipe salah."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return default
    if expected_type is not None and not isinstance(data, expected_type):
        return default
    return data


def save_json(
    path: str,
    data,
    *,
    atomic: bool = False,
    indent: int = 2,
    ensure_ascii: bool = False,
    swallow_errors: bool = False,
) -> None:
    """Tulis JSON; atomic=True menulis ke .tmp lalu os.replace."""
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        target = f"{path}.tmp" if atomic else path
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=ensure_ascii, indent=indent)
        if atomic:
            os.replace(target, path)
    except OSError:
        if not swallow_errors:
            raise
