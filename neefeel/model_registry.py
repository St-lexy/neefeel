"""
Which model each office runs on, and how each one is reached.

One API key and one base URL (the Harogo gateway) serve every model; only the model ID differs per
office. Everything here is read on the SERVER from the environment / .env / secrets.toml and is never
shown in the dashboard.

Overrides (all optional):
    NEEFEEL_API_KEY            the gateway key (FIREWORKS_API_KEY is still accepted as an alias)
    NEEFEEL_BASE_URL           default https://api.harogo.ai/v1
    NEEFEEL_MODEL_<OFFICE>     e.g. NEEFEEL_MODEL_FINANCE=deepseek-v4-pro
    NEEFEEL_FALLBACK_MODEL     general model used when an office's own model fails (default claude-sonnet-5-5)
    NEEFEEL_MODEL_ALL          force ONE model for every office (handy for testing)

When an office's model fails (after its own retries), the call is retried once on the fallback model and
a notice is printed in the terminal that runs the server (see llm.py).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from autogen_core.models import ModelInfo
from autogen_ext.models.openai import OpenAIChatCompletionClient

DEFAULT_BASE_URL = "https://api.harogo.ai/v1"
DEFAULT_FALLBACK_MODEL = "claude-sonnet-5-5"


@dataclass(frozen=True)
class Seat:
    key: str          # env suffix, e.g. FINANCE -> NEEFEEL_MODEL_FINANCE
    label: str        # shown in terminal notices
    model: str        # default model ID


SEATS: Dict[str, Seat] = {s.key: s for s in (
    Seat("COFOUNDER", "AI Co-founder", "gpt-6-astra"),
    Seat("CEO", "CEO Office", "claude-fable-5-1"),
    Seat("PRODUCT", "Product Office", "claude-sonnet-5-5"),
    Seat("ENGINEERING", "Engineering Office", "claude-opus-5-5"),
    Seat("DESIGN", "Design Office", "kimi-k3.1-pro"),
    Seat("MARKETING", "Marketing Office", "minimax-m3"),
    Seat("SALES", "Sales Office", "gpt-6.1-terra"),
    Seat("FINANCE", "Finance Office", "deepseek-v4-pro"),
    Seat("OPERATIONS", "Operations Office", "glm-5.3"),
    Seat("CUSTOMER_SUCCESS", "Customer Success Office", "gpt-6-luna"),
    Seat("LEGAL", "Legal Office", "qwen3.8-max"),
    Seat("HR", "HR Office", "claude-haiku-5-5"),
)}

# Department enum value -> seat key (Department.GROWTH is Marketing, Department.PEOPLE is HR).
DEPARTMENT_SEAT = {
    "ceo": "CEO", "product": "PRODUCT", "design": "DESIGN", "engineering": "ENGINEERING",
    "growth": "MARKETING", "sales": "SALES", "finance": "FINANCE", "operations": "OPERATIONS",
    "customer_success": "CUSTOMER_SUCCESS", "legal": "LEGAL", "people": "HR",
}

_MODEL_INFO = ModelInfo(
    vision=False, function_calling=False, json_output=True, family="unknown", structured_output=False,
)


def resolve_endpoint(api_key: Optional[str] = None, base_url: Optional[str] = None) -> Tuple[str, str]:
    """(key, base URL). The base URL is never taken from a user; only the server config sets it."""
    env = os.environ.get
    key = api_key or env("NEEFEEL_API_KEY") or env("FIREWORKS_API_KEY")
    url = base_url or env("NEEFEEL_BASE_URL") or env("LOCAL_BASE_URL") or DEFAULT_BASE_URL
    return (key or "lm-studio"), url


def model_for(seat: str, override_all: Optional[str] = None) -> str:
    forced = override_all or os.environ.get("NEEFEEL_MODEL_ALL", "").strip()
    if forced:
        return forced
    return os.environ.get(f"NEEFEEL_MODEL_{seat}", "").strip() or SEATS[seat].model


def fallback_model() -> str:
    return os.environ.get("NEEFEEL_FALLBACK_MODEL", "").strip() or DEFAULT_FALLBACK_MODEL


def roster(override_all: Optional[str] = None) -> Dict[str, str]:
    """seat key -> model ID currently in effect."""
    return {k: model_for(k, override_all) for k in SEATS}


class ModelRouter:
    """Builds one client per (model, token budget) and hands each office its own. Each client carries
    its office label and a fallback client, which llm.py uses when the office's model fails."""

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None, model: Optional[str] = None):
        self._key, self._url = resolve_endpoint(api_key, base_url)
        self._override_all = model
        self._clients: Dict[Tuple[str, int], Any] = {}
        self._fallback_id = model_for_fallback(model)

    def _raw(self, model_id: str, max_tokens: int):
        ck = (model_id, max_tokens)
        if ck not in self._clients:
            self._clients[ck] = OpenAIChatCompletionClient(
                model=model_id, base_url=self._url, api_key=self._key,
                model_info=_MODEL_INFO, max_tokens=max_tokens,
            )
        return self._clients[ck]

    def client(self, seat: str, *, builder: bool = False):
        max_tokens = int(os.environ.get("NEELFEEL_BUILDER_MAX_TOKENS", "16000")) if builder \
            else int(os.environ.get("NEELFEEL_MAX_TOKENS", "8000" if _full_detail() else "4000"))
        model_id = model_for(seat, self._override_all)
        c = self._raw(model_id, max_tokens)
        # Labels/fallbacks are per seat, so wrap the shared client in a thin per-seat view.
        view = _SeatClientView(c, label=SEATS[seat].label, model_id=model_id,
                               fallback=None if self._fallback_id == model_id else self._raw(self._fallback_id, max_tokens),
                               fallback_id=self._fallback_id)
        return view

    async def close(self) -> None:
        for c in self._clients.values():
            try:
                await c.close()
            except Exception:
                pass
        self._clients.clear()


def _full_detail() -> bool:
    return os.environ.get("NEEFEEL_DETAIL", "concise").strip().lower() == "full"


def model_for_fallback(override_all: Optional[str]) -> str:
    # When everything is forced onto one model there is nothing different to fall back to.
    forced = override_all or os.environ.get("NEEFEEL_MODEL_ALL", "").strip()
    return forced or fallback_model()


class _SeatClientView:
    """Delegates everything to the real client; adds neefeel_* attributes. AutoGen only needs the
    ChatCompletionClient surface, which __getattr__ forwards."""

    def __init__(self, inner: Any, *, label: str, model_id: str, fallback: Any, fallback_id: str):
        self._inner = inner
        self.neefeel_label = label
        self.neefeel_model_id = model_id
        self.neefeel_fallback = fallback
        self.neefeel_fallback_id = fallback_id

    def __getattr__(self, name: str):
        return getattr(self._inner, name)
