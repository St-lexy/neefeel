"""
Proactive co-founder: builds the founder's "what changed and what needs you" brief from saved
company state, without being asked.

Facts are computed deterministically from saved runs, goals and profile (so they are always right):
approvals waiting, failed/blocked work, work completed since the founder was last here, a status
line per office, consolidated risks, goals and gaps. An optional model call then words a headline
and adds opportunities and recommendations, grounded in those facts.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .state.store import CompanyStateStore
from .text_utils import one_line_summary

CORE_PROFILE_KEYS = {
    "market": "who the market is",
    "customer": "who the first customer is",
    "monetization": "how it makes money",
    "stage": "what stage the company is at",
}
STALE_AFTER_DAYS = 3
DEPT_LABEL = {
    "ceo": "CEO", "product": "Product", "design": "Design", "engineering": "Engineering",
    "growth": "Marketing", "sales": "Sales", "finance": "Finance", "operations": "Operations",
    "customer_success": "Customer Success", "legal": "Legal", "people": "HR",
}
STATE_LABEL = {
    "completed": "done", "blocked_on_hitl": "waiting for your approval",
    "blocked_on_dependency": "waiting on other offices", "failed": "failed or rejected",
    "in_progress": "in progress", "pending": "queued",
}
_BORING_RISKS = ("Gated by HITL policy before execution",)


class BriefItem(BaseModel):
    kind: str  # approval | failed | blocked | gap | stale | goal | completed
    text: str
    priority: int = 5  # 1 = most urgent


class ProactiveBrief(BaseModel):
    headline: str = ""
    items: List[BriefItem] = Field(default_factory=list)          # what needs the founder
    completed: List[BriefItem] = Field(default_factory=list)      # done since the founder was last here
    departments: List[str] = Field(default_factory=list)          # one status line per office in the latest run
    risks: List[str] = Field(default_factory=list)                # consolidated from the latest run
    opportunities: List[str] = Field(default_factory=list)        # model-written, grounded hypotheses
    suggestions: List[str] = Field(default_factory=list)          # model-written recommended next moves
    since: Optional[float] = None

    @property
    def empty(self) -> bool:
        return not (self.items or self.completed or self.departments or self.risks)


def ago(ts: float, now: Optional[float] = None) -> str:
    secs = max(0, int((now or time.time()) - ts))
    for unit, size in (("d", 86400), ("h", 3600), ("min", 60)):
        if secs >= size:
            return f"{secs // size}{unit} ago"
    return "just now"


def _runs(state: CompanyStateStore, founder_id: str, n: int = 10) -> List[Dict[str, Any]]:
    return state.list_runs(founder_id, limit=n)


def completed_since(state: CompanyStateStore, founder_id: str, since: Optional[float],
                    now: Optional[float] = None) -> List[BriefItem]:
    if since is None:
        return []
    out: List[tuple] = []
    for run in _runs(state, founder_id):
        titles = {t["task_id"]: (t.get("title") or t["task_id"]) for t in run["plan"].get("tasks", [])}
        for tid, r in (run["results"].get("results") or {}).items():
            if r.get("status") != "completed":
                continue
            ts = (r.get("data") or {}).get("completed_at") or run["updated"]
            if ts > since:
                label = DEPT_LABEL.get(str(r.get("department")), str(r.get("department")))
                text = f"{label}: {titles.get(tid, tid)} — {one_line_summary(r.get('output', ''), 140)} ({ago(ts, now)})"
                out.append((ts, BriefItem(kind="completed", priority=6, text=text)))
    out.sort(key=lambda x: x[0], reverse=True)
    return [i for _, i in out[:8]]


def department_lines(state: CompanyStateStore, founder_id: str) -> List[str]:
    latest = state.latest_run(founder_id)
    if not latest:
        return []
    results = latest["results"].get("results") or {}
    lines: List[str] = []
    for t in latest["plan"].get("tasks", []):
        tid, dept = t["task_id"], str(t.get("department"))
        status = latest["statuses"].get(tid, "pending")
        line = f"{DEPT_LABEL.get(dept, dept)} — {t.get('title', tid)}: {STATE_LABEL.get(status, status)}"
        if status == "completed" and tid in results:
            line += f" · {one_line_summary(results[tid].get('output', ''), 100)}"
        lines.append(line)
    return lines


def latest_risks(state: CompanyStateStore, founder_id: str, cap: int = 6) -> List[str]:
    latest = state.latest_run(founder_id)
    if not latest:
        return []
    seen: List[str] = []
    for tid, r in (latest["results"].get("results") or {}).items():
        if r.get("status") == "failed":
            continue
        for risk in r.get("risks") or []:
            if risk and risk not in _BORING_RISKS and risk not in seen:
                seen.append(risk)
    return seen[:cap]


def gather_items(state: CompanyStateStore, founder_id: str, now: Optional[float] = None) -> List[BriefItem]:
    now = now or time.time()
    items: List[BriefItem] = []

    for w in state.open_work(founder_id):
        label = f"{w['task_id']} {w['title']}"
        if w["status"] == "blocked_on_hitl":
            items.append(BriefItem(kind="approval", priority=1, text=f"{label} is waiting for your approval."))
        elif w["status"] == "failed":
            items.append(BriefItem(kind="failed", priority=2, text=f"{label} failed or was rejected; retry, change it, or drop it."))
        else:
            items.append(BriefItem(kind="blocked", priority=3, text=f"{label} is blocked until the work it depends on is approved."))

    for g in state.list_goals(founder_id, status="active"):
        bits = [x for x in (g["target"] and f"target {g['target']}", g["due"] and f"due {g['due']}") if x]
        items.append(BriefItem(kind="goal", priority=4, text=f"Goal: {g['title']}" + (f" ({', '.join(bits)})" if bits else "")))

    profile = state.get_profile(founder_id)
    missing = [desc for k, desc in CORE_PROFILE_KEYS.items() if not profile.get(k)]
    last = state.last_activity(founder_id)
    has_history = last is not None
    if has_history and missing:
        items.append(BriefItem(kind="gap", priority=5,
                               text="I still don't know " + ", ".join(missing) + ". Telling me sharpens every office's work."))
    if last and (now - last) > STALE_AFTER_DAYS * 86400:
        items.append(BriefItem(kind="stale", priority=4,
                               text=f"We haven't spoken in {int((now - last) // 86400)} days; want a catch-up on priorities?"))
    if has_history and not state.list_goals(founder_id) and state.list_runs(founder_id, limit=1):
        items.append(BriefItem(kind="gap", priority=5, text="No goals are saved yet. Ask the CEO Office to set priorities and goals."))

    items.sort(key=lambda i: i.priority)
    return items


def deterministic_brief(state: CompanyStateStore, founder_id: str, now: Optional[float] = None,
                        since: Optional[float] = None) -> ProactiveBrief:
    items = gather_items(state, founder_id, now)
    brief = ProactiveBrief(
        items=items, since=since,
        completed=completed_since(state, founder_id, since, now),
        departments=department_lines(state, founder_id),
        risks=latest_risks(state, founder_id),
    )
    urgent = [i for i in items if i.priority <= 2]
    if urgent:
        brief.headline = f"{len(urgent)} thing(s) need you before work can move."
    elif brief.completed:
        brief.headline = f"{len(brief.completed)} thing(s) got done since you were last here."
    elif not brief.empty:
        brief.headline = "Nothing is blocked. Here is where things stand."
    return brief


BRIEF_SYSTEM_PROMPT = """You are the AI Co-founder writing the founder's daily brief.
You receive FACTS computed by the system: what needs the founder, work completed since their last visit, a status line per
office, consolidated risks, goals and gaps, plus the company profile and the founder's decisions. Do not add facts.
Write:
- "headline": one sentence that leads with the most urgent item (or the biggest win if nothing is urgent).
- "opportunities": up to 3 growth, pricing, feature or marketing opportunities that follow from the profile, decisions, goals and
  completed work. State each as a hypothesis worth testing ("Your pilots target X, so ..."). Never invent numbers, competitors or
  market data you were not given.
- "suggestions": up to 3 concrete next moves the founder could ask the offices for (e.g. "Ask Finance to model the retainer tiers").
Never propose an irreversible action (deploy, publish, send, spend) as something you will do; only as a decision for the founder.

Output strictly valid JSON:
{"headline": "...", "opportunities": ["..."], "suggestions": ["..."]}
Do NOT output markdown code fences or <think> tags. Return pure JSON only.
"""


def brief_prompt(facts: ProactiveBrief, profile: Dict[str, str], decisions: List[str]) -> str:
    return json.dumps({
        "needs_the_founder": [f"[{i.kind}] {i.text}" for i in facts.items],
        "completed_since_last_visit": [i.text for i in facts.completed],
        "office_status": facts.departments,
        "risks": facts.risks,
        "company_profile": profile,
        "founder_decisions": decisions[-10:],
    }, indent=2)
