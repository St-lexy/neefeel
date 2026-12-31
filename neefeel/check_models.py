"""
Checks every office's model against the gateway: one plain request and one JSON request each.

    python -m neefeel.check_models            # all offices + the fallback model
    python -m neefeel.check_models FINANCE    # just one

Run it after changing a model ID or key; a wrong ID shows up here instead of mid-run. Uses the same server-side
config as the app (NEEFEEL_API_KEY / NEEFEEL_BASE_URL / NEEFEEL_MODEL_*) and never prints the key.
"""

from __future__ import annotations

import asyncio
import sys
import time

from dotenv import load_dotenv

load_dotenv()

from . import llm
from .model_registry import SEATS, ModelRouter, fallback_model, model_for
from .redact import redact
from .text_utils import extract_json


async def _probe(router: ModelRouter, seat: str, timeout: float):
    client = router.client(seat)
    raw_client = client._inner  # test the model itself, not its fallback
    row = {"plain": "-", "json": "-", "secs": 0.0}
    t0 = time.time()
    try:
        out = await llm._ask_with(raw_client, name="probe", system_message="Reply with the single word OK.",
                                  prompt="ping", timeout=timeout, attempts=1)
        row["plain"] = "ok" if out.strip() else "empty"
    except Exception as exc:
        row["plain"] = "FAIL: " + redact(str(exc))[:90]
        row["secs"] = round(time.time() - t0, 1)
        return row
    try:
        out = await llm._ask_with(raw_client, name="probe_json", system_message="Return ONLY a JSON object.",
                                  prompt='Return {"ok": true}', timeout=timeout, attempts=1)
        row["json"] = "ok" if extract_json(out).get("ok") is True else "wrong"
    except Exception as exc:
        row["json"] = "FAIL: " + redact(str(exc))[:90]
    row["secs"] = round(time.time() - t0, 1)
    return row


async def main(only: list[str], timeout: float = 90.0) -> int:
    router = ModelRouter()
    seats = [s.upper() for s in only] or list(SEATS)
    unknown = [s for s in seats if s not in SEATS]
    if unknown:
        print("Unknown office(s):", ", ".join(unknown), "- choose from:", ", ".join(SEATS))
        return 2
    rows = await asyncio.gather(*(_probe(router, s, timeout) for s in seats))
    bad = 0
    print(f"{'office':<26}{'model':<22}{'plain':<10}{'json':<10}secs")
    for s, r in zip(seats, rows):
        flag = "" if r["plain"] == "ok" and r["json"] == "ok" else "   <-- check this"
        bad += bool(flag)
        print(f"{SEATS[s].label:<26}{model_for(s):<22}{r['plain'][:9]:<10}{r['json'][:9]:<10}{r['secs']}{flag}")
        for k in ("plain", "json"):
            if r[k].startswith("FAIL"):
                print(f"    {k}: {r[k]}")
                if "403" in r[k]:
                    print("    -> your key has no API access to this model on the gateway (a group restriction). "
                          "Pick a model your key can use for this office, or ask the gateway for a key that allows it.")
                elif "timed out" in r[k]:
                    print("    -> too slow (or stuck). Choose a faster model for this office.")
    await router.close()
    print(f"\nFallback model: {fallback_model()}")
    print("All good." if not bad else f"{bad} office(s) need attention.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
