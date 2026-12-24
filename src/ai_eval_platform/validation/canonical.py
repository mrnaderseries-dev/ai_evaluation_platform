"""Canonical JSON and SHA-256 helpers for validation evidence (same rule as ``evaluation/manifest.py``)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

_HEX = frozenset("0123456789abcdef")


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(payload: Any) -> str:
    return sha256_hex(canonical_json(payload))


def is_hex64(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def has_surrogate(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


__all__ = ["canonical_json", "content_hash", "has_surrogate", "is_hex64", "sha256_hex"]
