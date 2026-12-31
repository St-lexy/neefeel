"""
The one place that talks to the model.

Why this exists:
  * AutoGen's AssistantAgent is STATEFUL — it appends every prompt and reply to
    its own context. Long-lived agents therefore leak earlier tasks into later
    ones (breaking department isolation) and grow token cost on every call. Every
    call here builds a fresh agent, so each call sees exactly the prompt it is given.
  * Reasoning-model <think> blocks are stripped once, here.
  * Calls have a timeout and one retry for transient errors.
  * JSON replies that fail to parse/validate get one repair round-trip that
    shows the model what was wrong.

Callers use `llm.ask(...)` / `llm.ask_json(...)` through the module (not
`from llm import ask`) so tests can monkeypatch a single seam.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from typing import Any, Callable, Optional

from autogen_agentchat.agents import AssistantAgent
from autogen_agentchat.messages import TextMessage
from autogen_core import CancellationToken

from .redact import redact
from .text_utils import extract_json, strip_think

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 300.0
DEFAULT_ATTEMPTS = 2


def notify(message: str) -> None:
    """Prints an operator notice in the terminal that runs the server (never shown in the dashboard)."""
    text = redact(message)
    log.warning(text)
    print(f"[neefeel] {text}", file=sys.stderr, flush=True)


def _fallback_of(client: Any) -> Any:
    return getattr(client, "neefeel_fallback", None)


def _who(client: Any) -> str:
    return f"{getattr(client, 'neefeel_label', 'model')} ({getattr(client, 'neefeel_model_id', '?')})"


class LLMCallError(RuntimeError):
    """A model call failed. `permanent` means retrying the same model cannot help (401/403/404/400:
    wrong model ID, no access, bad request); `timed_out` means it ran out of time."""

    def __init__(self, message: str, *, permanent: bool = False, timed_out: bool = False, status: Optional[int] = None):
        super().__init__(message)
        self.permanent, self.timed_out, self.status = permanent, timed_out, status


PERMANENT_STATUSES = {400, 401, 403, 404}
# model id -> (unavailable until, reason). A model that answers 403/404 is skipped for a while
# instead of costing every later call a wasted attempt.
_UNAVAILABLE: dict = {}


def _cooldown_s() -> float:
    try:
        return float(os.environ.get("NEEFEEL_MODEL_COOLDOWN_S", "1800"))
    except ValueError:
        return 1800.0


def _is_unavailable(client: Any) -> bool:
    mid = getattr(client, "neefeel_model_id", None)
    hit = _UNAVAILABLE.get(mid)
    if hit and hit[0] > time.time():
        return True
    _UNAVAILABLE.pop(mid, None)
    return False


def reset_unavailable() -> None:
    _UNAVAILABLE.clear()


def _describe(exc: BaseException, timeout: float) -> str:
    text = str(exc).strip()
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) and not text:
        return f"timed out after {timeout:.0f}s"
    return text or type(exc).__name__


class LLMJSONError(ValueError):
    """The model never produced a valid/accepted JSON reply. `.raw` is its last reply."""

    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw


async def _ask_with(
    model_client: Any,
    *,
    name: str,
    system_message: str,
    prompt: str,
    source: str = "orchestrator",
    timeout: float = DEFAULT_TIMEOUT_S,
    attempts: int = DEFAULT_ATTEMPTS,
    retry_timeouts: bool = True,
) -> str:
    last_exc: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        agent = AssistantAgent(name=name, model_client=model_client, system_message=system_message)
        try:
            response = await asyncio.wait_for(
                agent.on_messages([TextMessage(content=prompt, source=source)], CancellationToken()),
                timeout,
            )
            content = response.chat_message.content
            return strip_think(content if isinstance(content, str) else str(content))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # network, timeout, provider 5xx/429 ...
            last_exc = exc
            status = getattr(exc, "status_code", None)
            permanent = status in PERMANENT_STATUSES
            timed_out = isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or type(exc).__name__ == "APITimeoutError"
            log.warning("LLM call %r failed (attempt %d/%d): %s", name, attempt, attempts, _describe(exc, timeout))
            if permanent or (timed_out and not retry_timeouts) or attempt >= attempts:
                raise LLMCallError(
                    redact(f"LLM call '{name}' failed after {attempt} attempt(s): {_describe(exc, timeout)}"),
                    permanent=permanent, timed_out=timed_out, status=status,
                ) from None
            await asyncio.sleep(1.5 * attempt)
    raise LLMCallError(redact(f"LLM call '{name}' failed: {last_exc}")) from None  # pragma: no cover


async def ask(
    model_client: Any,
    *,
    name: str,
    system_message: str,
    prompt: str,
    source: str = "orchestrator",
    timeout: float = DEFAULT_TIMEOUT_S,
    attempts: int = DEFAULT_ATTEMPTS,
) -> str:
    """Asks the office's own model; if it fails after its retries, asks the fallback (general) model once
    more and tells the operator in the terminal."""
    kw = dict(name=name, system_message=system_message, prompt=prompt, source=source, timeout=timeout)
    fb = _fallback_of(model_client)
    if fb is not None and _is_unavailable(model_client):
        return await _ask_with(fb, attempts=attempts, **kw)  # known-bad model: go straight to the fallback
    try:
        # With a fallback available, a model that ran out of time is not asked again; the fallback takes over.
        return await _ask_with(model_client, attempts=attempts, retry_timeouts=fb is None, **kw)
    except RuntimeError as primary_err:
        if fb is None:
            raise
        if getattr(primary_err, "permanent", False):
            _UNAVAILABLE[getattr(model_client, "neefeel_model_id", None)] = (time.time() + _cooldown_s(), str(primary_err))
            notify(f"WARNING {_who(model_client)} is not usable on this gateway ({primary_err}). "
                   f"Using fallback {model_client.neefeel_fallback_id} for it for the next {_cooldown_s() / 60:.0f} min. "
                   "Fix the model ID or the key's access to restore it.")
        else:
            notify(f"WARNING {_who(model_client)} failed on '{name}': {primary_err} -> retrying on fallback "
                   f"{model_client.neefeel_fallback_id}")
        try:
            out = await _ask_with(fb, attempts=attempts, **kw)
        except RuntimeError as fb_err:
            notify(f"FAILED '{name}': fallback {model_client.neefeel_fallback_id} also failed: {fb_err}")
            raise
        notify(f"OK '{name}' completed on fallback {model_client.neefeel_fallback_id} "
               f"(primary {model_client.neefeel_model_id} failed)")
        return out


async def ask_json(
    model_client: Any,
    *,
    name: str,
    system_message: str,
    prompt: str,
    validate: Optional[Callable[[dict], Any]] = None,
    repair_attempts: int = 1,
    source: str = "orchestrator",
    timeout: float = DEFAULT_TIMEOUT_S,
) -> Any:
    """Asks for a JSON object; returns `validate(data)` (or the dict itself)."""
    fb = _fallback_of(model_client)
    client, switched = model_client, False
    current_prompt = prompt
    raw, last_err = "", None
    for i in range(repair_attempts + 2 if fb is not None else repair_attempts + 1):
        if i == repair_attempts + 1:  # own model never produced usable JSON: one try on the fallback
            notify(f"WARNING {_who(model_client)} returned unusable JSON for '{name}' -> trying fallback "
                   f"{model_client.neefeel_fallback_id}")
            client, switched, current_prompt = fb, True, prompt
        raw = await ask(
            client, name=name, system_message=system_message,
            prompt=current_prompt, source=source, timeout=timeout,
        )
        try:
            data = extract_json(raw)
            result = validate(data) if validate else data
            if switched:
                notify(f"OK '{name}' completed on fallback {model_client.neefeel_fallback_id}")
            return result
        except Exception as exc:
            last_err = exc
            current_prompt = (
                f"{prompt}\n\n---\nYour previous reply was rejected: {exc}\n"
                f"Previous reply (truncated):\n{raw[:1500]}\n\n"
                "Return ONLY the corrected JSON object, with no commentary and no code fences."
            )
    raise LLMJSONError(f"'{name}' did not return acceptable JSON: {last_err}", raw=raw)
