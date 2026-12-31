"""Scrubs credentials from text before it is stored or shown (provider errors can echo part of a key)."""

from __future__ import annotations

import os
import re
from typing import Any

_SECRET_NAME_RE = re.compile(r"(API_KEY|SECRET|TOKEN|PASSWORD)$", re.IGNORECASE)
_KEY_SHAPE_RE = re.compile(r"\b(?:fw|sk|csk|pk|pcsk|gsk|xai)[-_][A-Za-z0-9_\-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}")


def _secret_values() -> list:
    return sorted(
        {v for k, v in os.environ.items() if _SECRET_NAME_RE.search(k) and v and len(v) >= 8},
        key=len, reverse=True,
    )


def redact(text: Any) -> str:
    """Replaces the configured secret values and anything key-shaped with [redacted]."""
    out = str(text)
    for v in _secret_values():
        out = out.replace(v, "[redacted]")
    out = _BEARER_RE.sub(r"\1[redacted]", out)
    return _KEY_SHAPE_RE.sub("[redacted]", out)
