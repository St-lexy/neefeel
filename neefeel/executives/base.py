"""
Base contract for all 7 Neefeel departmental executives.

Each call builds a fresh model agent (see llm.py), so a department never sees
another task's prompt unless it is passed in through the context block.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict

from .. import llm
from ..models import Department, StructuredTask, TaskResult
from ..text_utils import OUTPUT_FORMAT_INSTRUCTIONS, infer_status_and_risks

COMMON_RULES = """

Operating rules for every Neefeel office:
- The "Company Profile, Decisions & Goals" section (when present) is what the founder has
  already told us. Treat the decisions as binding; do not contradict or re-litigate them. If
  you believe one is wrong, say so under Risks and still follow it.
- Never invent company facts (names, numbers, customers, dates). If you need one that is not
  given, state your assumption explicitly or list it as an open question.
- You never take irreversible actions: deploy, publish, send to real people, spend or move
  money, delete, sign or commit the company to anything. You prepare and recommend; the
  founder approves. Name any such action in Risks and mark STATUS: blocked_on_hitl only when
  your deliverable itself commits or performs it.
"""

CONCISE_RULES = """
Length and style (the founder reads on a busy day):
- Be concise: aim for roughly 250-450 words (tables and bullets count). Lead with the recommendation or the
  decision, then only the few points that support it. No preamble, no restating the task, no filler.
- Prefer short bullets and compact tables to paragraphs. Put detail the founder did not ask for behind one line such as
  "Longer version available on request."
"""


def detail_rules() -> str:
    """Concise by default (faster and easier to read). NEEFEEL_DETAIL=full lifts the length guidance."""
    return "" if os.environ.get("NEEFEEL_DETAIL", "concise").strip().lower() == "full" else CONCISE_RULES


MAX_FACT_CHARS_IN_PROMPT = 1500
MAX_UPSTREAM_CHARS_IN_PROMPT = 12000


def _clip(text: str, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit] + " …[truncated]"


class BaseExecutive:
    department: Department
    system_prompt: str = "You are an executive department leader at Neefeel."

    def __init__(self, model_client: Any, project_root: str = "./neefeel_projects"):
        self.model_client = model_client
        self.project_root = project_root

    @property
    def agent_name(self) -> str:
        return self.__class__.__name__.lower()

    async def _run_llm(self, prompt: str) -> str:
        return await llm.ask(
            self.model_client,
            name=self.agent_name,
            system_message=self.system_prompt + COMMON_RULES + detail_rules() + OUTPUT_FORMAT_INSTRUCTIONS,
            prompt=prompt,
            source="orchestrator",
        )

    def _run_dir(self, context: Dict[str, Any]) -> str:
        """project_root/<run_id>/ — run-scoped so T1 of run 2 never overwrites T1 of run 1."""
        run_id = (context or {}).get("run_id") or "adhoc"
        return os.path.abspath(os.path.join(self.project_root, str(run_id)))

    def _build_context_block(self, task: StructuredTask, context: Dict[str, Any]) -> str:
        company = context.get("company") or ""
        global_facts = context.get("global") or []
        dept_facts = context.get("department_history") or []
        task_facts = context.get("task") or {}
        session_context = context.get("session_context", "")

        sections = []
        if company:
            sections.append("=== Company Profile, Decisions & Goals ===\n" + _clip(company, 4000))
        if global_facts:
            sections.append(
                "=== Company Identity (Global) ===\n"
                + "\n".join(f"- {_clip(f, MAX_FACT_CHARS_IN_PROMPT)}" for f in global_facts)
            )
        if dept_facts:
            sections.append(
                "=== This Department's Prior Work ===\n"
                + "\n".join(f"- {_clip(f, MAX_FACT_CHARS_IN_PROMPT)}" for f in dept_facts)
            )
        if task_facts:
            sections.append(
                "=== Upstream Dependency Output (work you must build on) ===\n"
                + "\n\n".join(f"[{k}]\n{_clip(v, MAX_UPSTREAM_CHARS_IN_PROMPT)}" for k, v in task_facts.items())
            )
        if session_context:
            sections.append(f"=== Session History ===\n{session_context}")
        sections.append(f"=== Task: {task.title} ===\n{task.instruction}")
        return "\n\n".join(sections)

    def _write_deliverable(self, task: StructuredTask, output: str, context: Dict[str, Any]) -> str:
        artifacts_dir = os.path.join(self._run_dir(context), "deliverables")
        os.makedirs(artifacts_dir, exist_ok=True)
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", task.task_id)
        path = os.path.join(artifacts_dir, f"{safe_id}_deliverable.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# Deliverable: {task.title}\n\n**Department:** {task.department.value}\n\n{output}")
        return path

    async def handle(self, task: StructuredTask, context: Dict[str, Any]) -> TaskResult:
        output = await self._run_llm(self._build_context_block(task, context))
        status, risks = infer_status_and_risks(output)
        deliverable_path = self._write_deliverable(task, output, context)
        return TaskResult(
            task_id=task.task_id,
            department=task.department,
            status=status,
            output=output,
            artifacts=[deliverable_path],
            risks=risks,
            data={},
        )
