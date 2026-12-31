"""
Keeps credentials on the server.

- Keys and model settings come ONLY from the environment, `neefeel/.env` or Streamlit secrets, never from
  a dashboard field. The base URL is not user-editable either: a key must never be sendable to a host a
  user typed in.
- `redact()` scrubs anything key-shaped (and the actual configured secret values) from text before it can
  reach a user, e.g. a provider error that echoes part of a key.

No Streamlit import at module level, so it is unit-testable.
"""

from __future__ import annotations

import os
from typing import Any, Mapping, Optional

from ..redact import redact  # noqa: F401  (re-exported for the dashboard)

CONFIG_NAMES = (
    "NEEFEEL_API_KEY", "NEEFEEL_BASE_URL", "FIREWORKS_API_KEY", "LOCAL_BASE_URL",
    "NEEFEEL_MODEL_ALL", "NEEFEEL_FALLBACK_MODEL",
    *(f"NEEFEEL_MODEL_{k}" for k in (
        "COFOUNDER", "CEO", "PRODUCT", "ENGINEERING", "DESIGN", "MARKETING", "SALES", "FINANCE",
        "OPERATIONS", "CUSTOMER_SUCCESS", "LEGAL", "HR")),
    "PINECONE_API_KEY", 
    "NEELFEEL_MAX_TOKENS", "NEELFEEL_BUILDER_MAX_TOKENS", "NEELFEEL_MAX_PAGES",
    "NEEFEEL_DATA_DIR",
)
def load_server_config(secrets: Optional[Mapping[str, Any]] = None) -> None:
    """Copies known settings from Streamlit secrets into the environment (without overriding what is
    already set). `secrets` is injectable for tests; with None, st.secrets is used if a secrets file exists."""
    if secrets is None:
        try:
            import streamlit as st
            secrets = st.secrets
            list(secrets.keys())  # raises if there is no secrets file
        except Exception:
            return
    for name in CONFIG_NAMES:
        try:
            if name not in os.environ and name in secrets and str(secrets[name]).strip():
                os.environ[name] = str(secrets[name]).strip()
        except Exception:
            continue


def model_configured() -> bool:
    """True when some model endpoint is configured on the server."""
    return any(os.environ.get(n, "").strip() for n in ("NEEFEEL_API_KEY", "FIREWORKS_API_KEY", "LOCAL_BASE_URL"))
