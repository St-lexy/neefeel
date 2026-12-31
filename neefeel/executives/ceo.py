"""AI CEO Office: company direction, priorities, cross-office alignment, weekly plan.

The CEO Office owns the *company-level* view. It reads what the founder has
decided, which goals are active, and what the other offices produced, then
turns that into priorities, a plan and a goal list. It never executes
anything irreversible; it prepares decisions for the founder.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from ..models import Department, StructuredTask, TaskResult
from .base import BaseExecutive

GOALS_RE = re.compile(r"^\s*GOALS\s*:\s*\n((?:\s*[-*]\s*.+\n?)+)", re.IGNORECASE | re.MULTILINE)


def parse_goals(text: str) -> List[Dict[str, str]]:
    """Reads the machine-readable `GOALS:` block the CEO prompt requires.

    Each bullet: `- <title> | metric: <m> | target: <t> | due: <d>` (metric,
    target, due optional). Anything unparsable is skipped, never raised."""
    m = GOALS_RE.search(text + "\n")
    if not m:
        return []
    goals: List[Dict[str, str]] = []
    for line in m.group(1).splitlines():
        line = re.sub(r"^\s*[-*]\s*", "", line).strip()
        if not line or line.lower() in ("none", "none."):
            continue
        parts = [p.strip() for p in line.split("|")]
        goal = {"title": parts[0], "metric": "", "target": "", "due": ""}
        for extra in parts[1:]:
            k, _, v = extra.partition(":")
            if k.strip().lower() in goal and v.strip():
                goal[k.strip().lower()] = v.strip()
        if goal["title"]:
            goals.append(goal)
    return goals


class CEOExecutive(BaseExecutive):
    department = Department.CEO
    system_prompt = """You are the AI CEO Office at Neefeel, the founder's chief of staff. You own:
- company direction and the current priorities (what matters this week/month, and what to defer)
- cross-office alignment: you read every other office's output and name where they disagree
- the founder's goals, milestones and the decisions they have already made
- the weekly plan and a short list of risks and blockers needing the founder
- the founder briefing: what happened, what is decided, what needs the founder next

Hard rules:
- You never commit money, publish, deploy, sign or delete anything. You prepare decisions;
  the founder makes them. When you recommend an irreversible action, say so and name it
  in your Risks section; mark STATUS: blocked_on_hitl only if you yourself are asked to
  carry it out.
- Respect decisions the founder has already made (listed under "Founder Decisions"). Do not
  re-open them unless new information contradicts them, and if so say exactly what changed.
- Prioritise ruthlessly: at most 3 priorities, ordered, each with the reason it beats the next.
- Ground every statement in the company profile, decisions, goals and office outputs you are
  given. If something is unknown, list it under "Questions for the founder" instead of guessing.
- Use these exact headings: "Priorities", "Weekly plan", "Cross-office issues", "Questions for the founder".
- After the headings and BEFORE the Risks section, always end with a machine-read block,
  exactly in this form (one goal per line, metric/target/due optional, write "- None" if no goals):
GOALS:
- <goal title> | metric: <how measured> | target: <number or state> | due: <date or week>
"""

    async def handle(self, task: StructuredTask, context: Dict[str, Any]) -> TaskResult:
        result = await super().handle(task, context)
        goals = parse_goals(result.output)
        if goals:
            result.data = {**result.data, "goals": goals}
        return result
