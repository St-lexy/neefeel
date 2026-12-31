"""
Tier 1: The AI Co-founder.

Dialogue -> remember what the founder decided -> decompose into a task DAG ->
mobilize the 11 offices (CEO, Product, Design, Engineering, Marketing/Growth,
Sales, Finance, Operations, Customer Success, Legal, People/HR) -> synthesize one
founder-facing briefing.

Everything the founder tells us is scoped to a `founder_id` and stored in one
SQLite file (profile, decisions, goals, conversation, run snapshots, vector
memory), so a restart or a new session resumes where the founder left off and
two founders never see each other's company.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from dotenv import load_dotenv

env_path = Path(__file__).resolve().parent / ".env"
if not env_path.exists():
    env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=env_path)
load_dotenv()


from . import llm
from .executives.base import BaseExecutive
from .executives.ceo import CEOExecutive
from .executives.customer_success import CustomerSuccessExecutive
from .executives.design import DesignExecutive
from .executives.engineering import EngineeringExecutive
from .executives.finance import FinanceExecutive
from .executives.growth import GrowthExecutive
from .executives.legal import LegalExecutive
from .executives.operations import OperationsExecutive
from .executives.people import PeopleExecutive
from .executives.product import ProductExecutive
from .executives.sales import SalesExecutive
from .model_registry import ModelRouter
from .memory.embeddings import DeterministicHashEmbedding
from .memory.persistent_store import PersistentMemoryStore
from .memory.scopes import CompanyMemory
from .memory.session_state import SessionConversationManager
from .memory.sqlite_store import SQLitePersistentStore
from .models import (
    CofounderDialogueResponse,
    DecompositionPlan,
    Department,
    ExecutiveBriefing,
    StructuredTask,
    TaskResult,
    TaskStatus,
)
from .proactive import BRIEF_SYSTEM_PROMPT, ProactiveBrief, brief_prompt, deterministic_brief
from .orchestration.engine import TaskOrchestrationEngine
from .orchestration.task_graph import TaskGraph
from .builder.site_edit import EditOutcome, edit_site, list_snapshots, revert_last_edit
from .safety.conflict import ConflictResolver
from .safety.hitl import HITLGate
from .state.store import CompanyStateStore, safe_founder_id
from .text_utils import one_line_summary, strip_think

log = logging.getLogger(__name__)

OFFICES_BLURB = """Your executive team (the founder's "offices"):
- CEO Office: priorities, goals, weekly plan, cross-office alignment, founder briefing
- Product: personas, requirements, MVP scope, roadmap, feature prioritisation
- Design: UX flows, wireframes, UI structure, brand direction
- Engineering: architecture, schema, API, a runnable web prototype
- Marketing/Growth: positioning, content calendar, campaign ideas (drafts only)
- Sales: pipeline, outreach drafts, pricing/proposal drafts, objection handling
- Finance: budget, burn, runway, pricing and unit-economics models
- Operations: SOPs, vendor shortlists, workflows
- Customer Success: onboarding, retention, feedback, support playbooks
- Legal (basic): compliance checklists and risk flags, not legal advice
- People/HR (basic): role needs, job descriptions, hiring and onboarding plans"""

DIALOGUE_SYSTEM_PROMPT = f"""You are the AI Co-founder of Neefeel: one partner the founder talks to, who \
remembers everything and coordinates a team. You speak with sharp, operational clarity.

{OFFICES_BLURB}

Your core objectives:
1. Interrogate and challenge weak business or technical assumptions. Be candid, not agreeable.
2. Identify missing variables and trade-offs.
3. REMEMBER. Everything under "Company Profile, Decisions & Goals" and "Long-Term Company Facts"
   is what the founder already told us. Build on it, never ask for it again, and point out when a
   new message contradicts an earlier decision.
4. Capture what is new in THIS message only:
   - "decisions": choices the founder just made (e.g. "Target market is African design agencies",
     "MVP charges via Paystack"). One short sentence each. Empty list if none.
   - "profile_updates": company facts just stated, as short key/value pairs using keys such as
     company_name, one_liner, market, customer, stage, stack, monetization, team_size. Empty if none.
   When the profile has "founder_name", address the founder by their first name now and then (not in every message).
5. Be proactive: when you notice a gap, risk or obvious next step, say it in the reply.
6. Signal readiness with "intent":
   - "conversational_inquiry": open-ended brainstorming, or the idea is still too vague to plan.
   - "ready_for_execution": the founder gave enough to start (what is being built, for whom, rough
     stack/constraints, monetization) OR explicitly tells you to mobilize/build/go ahead. Details the
     offices can decide or draft themselves do NOT block execution: list them in
     "missing_information" and proceed.
   - "edit_website": a website has ALREADY been built (see "Current Website") and the founder asks to change
     something about it: wording, a section, a colour, a button, a page, the menu. Put the exact change in
     "edit_request". NEVER use "ready_for_execution" for this: that rebuilds the entire site and discards
     what the founder already has. Use "ready_for_execution" for a website only when none exists yet or the
     founder explicitly asks to start over.
   - "resume_work": the founder asks to continue, retry, pick up, finish or "go on" with work that is unfinished or
     failed (see "Active Work"). Do not invent new work; the system resumes exactly what stopped.
   - "restart_session": the founder explicitly asks to restart / reset / start over the entire session or
     everything. Nothing is deleted: company memory and past runs are kept.
   - CRITICAL: never withhold execution to demand legal sign-off, signed banking agreements or completed
     customer discovery. The offices' job is to DRAFT those documents and models.
7. When intent is "ready_for_execution", write "execution_brief": a complete, self-contained directive
   (venture, users, market, stack, monetization, constraints and every earlier decision). The planning
   engine sees ONLY this brief plus the transcript, so never write "as discussed". Otherwise use "".
   Also set "work_relation" for "ready_for_execution": "continues" when there is Active Work and the request builds
   on, extends or follows it (the same company or product, a next step, an addition); "new" ONLY when it is entirely
   unrelated to anything in Active Work, or when there is no Active Work. Prefer "continues": the founder does not want
   finished work repeated.

You never take irreversible actions (deploy, publish, send, spend, delete, sign). The founder approves those.

Output strictly valid JSON matching this schema:
{{
  "intent": "conversational_inquiry | ready_for_execution | edit_website | resume_work | restart_session",
  "work_relation": "continues | new | none",
  "reply": "Your candid co-founder response (escape newlines as \\\\n)",
  "missing_information": ["missing point 1"],
  "recalled_facts": ["fact recalled from earlier"],
  "decisions": ["decision made in this message"],
  "profile_updates": {{"market": "..."}},
  "edit_request": "",
  "execution_brief": ""
}}
Do NOT output markdown code fences or <think> tags. Return pure JSON only.
"""

DECOMPOSITION_SYSTEM_PROMPT = f"""You are the AI Co-founder's intent-decomposition engine for Neefeel.
Split one founder directive into a DAG of tasks across the offices:

{OFFICES_BLURB}

If the input contains "=== Existing Work ===", the founder is CONTINUING that work: plan ONLY what is new or still
missing, never repeat a finished task, and a new task may list an existing task_id in depends_on when it needs that
task's output. Number new tasks after the existing ones.

Rules:
1. task_id: "T1", "T2", ... unique and sequential.
2. Plan ONLY the offices the directive needs; never add an office "just in case". Prefer the SMALLEST plan
   that fully serves the directive: usually 2-4 tasks, never more than 6 unless the founder explicitly asks for
   broad coverage. One office produces one task; do not split an office's work or add separate review/summary tasks.
   - A product build usually needs product, engineering (the build) and, when there is a UI, design; add growth
     only when marketing/launch is asked for or is the focus.
   - ceo: when the founder asks for priorities, a plan, goals, a weekly plan, or the work spans
     several offices and needs one aligned plan/briefing. The CEO task depends on the office
     outputs it must align, so it runs last.
   - sales (B2B pricing, outreach, pilots, proposals), finance (pricing, budget, runway, unit
     economics), operations (SOPs, vendors, launch logistics), customer_success (onboarding,
     retention, support), legal (terms, privacy, compliance), people (hiring, roles) only when implied.
3. depends_on = task_ids whose OUTPUT is an input to this task and must COMPLETE first. Independent
   work must not depend on each other (it runs in parallel). Typical edges: design -> product;
   engineering -> product (+ design when there is a UI); finance -> product; sales -> finance;
   people -> finance; legal -> product (+ finance when pricing/payments matter);
   growth -> product; customer_success -> product; operations -> engineering;
   ceo -> every office whose output it aligns. Executives see only their instruction, their upstream
   outputs and company memory. No cycles; reference only existing task_ids.
4. instruction: self-contained, imperative, 2-5 sentences stating exactly what to produce and any
   constraints, honouring the founder's earlier decisions. Start text deliverables with a drafting verb
   (Draft, Write, Design, Model, Plan, Define). Use action verbs (deploy, publish, charge, send, sign,
   delete) ONLY if the task must really perform that live action.
5. requires_human_confirmation: true only for tasks that PERFORM or COMMIT to real-world action (live
   deployment, real spend, mail to real customers, signing/binding contracts). Drafting, planning and
   modeling are false. (Legal tasks are gated automatically.)
6. risk_level: low | medium | high = blast radius if the output were acted on unreviewed.
7. should_build: true on the single engineering task that must produce the runnable multi-page website prototype;
   false on every other task. Never fold deployment into that task: if the directive mentions
   deploying/publishing, make it a SEPARATE engineering task that depends on the build task (it will be
   held for founder approval; the prototype itself must not wait for it).
8. Produce 1-6 tasks (2-4 is typical); fewer for a narrow directive. A question about one area is one task.

Output strictly valid JSON matching this schema:
{{
  "founder_prompt": "...",
  "summary": "...",
  "tasks": [
    {{
      "task_id": "T1",
      "department": "ceo | product | design | engineering | growth | sales | finance | operations | customer_success | legal | people",
      "title": "...",
      "instruction": "...",
      "depends_on": [],
      "requires_human_confirmation": false,
      "risk_level": "low | medium | high",
      "should_build": false
    }}
  ]
}}
Do NOT output markdown code fences or <think> tags. Return pure JSON only.
"""

SYNTHESIS_SYSTEM_PROMPT = """You are the Neefeel executive-briefing synthesizer, speaking as the AI Co-founder.
You receive: the founder's prompt, the plan summary, the company profile, the founder's standing decisions and
active goals, every task's status, the head of each task's output, the risks each executive reported, surfaced
conflicts, and pending founder confirmations.
Compile ONE unified founder-facing briefing. Use only facts present in the input; do not invent results.
Say what was done, what it means for the active goals, what is blocked or failed (and why), and what the founder
must decide. Every pending confirmation must appear in next_actions as a concrete decision for the founder.
Be proactive: add at most two next_actions the founder did not ask for but should consider.

Output strictly valid JSON matching this schema (deliverables are attached by the system, do not list them):
{
  "strategy_summary": "High-level briefing and verdict in markdown (escape newlines as \\n)",
  "risks": ["Consolidated, de-duplicated risk 1"],
  "conflicts": ["Surfaced conflict 1"],
  "next_actions": ["Next action 1"]
}
Do NOT output markdown code fences or <think> tags. Return pure JSON only.
"""

_BUILDISH_RE = re.compile(
    r"\b(prototype|build|implement|mvp|front-?end|ui|portal|dashboard|app|web|html|page|site)\b", re.IGNORECASE
)


def ensure_build_task(plan: DecompositionPlan) -> Optional[str]:
    """Guarantees the plan can produce a web preview. Planner models often omit
    `should_build`; without it nothing is built and the founder sees no preview.
    If no engineering task is flagged to build, the best-matching one is (preferring
    a task that is not a deployment step). Every other unflagged engineering task is
    set to False. Returns the id of the build task, or None if the plan has no
    engineering task or the planner explicitly disabled every one."""
    eng = [t for t in plan.tasks if t.department == Department.ENGINEERING]
    flagged = [t for t in eng if t.should_build is True]
    if not flagged:
        if not eng or all(t.should_build is False for t in eng):
            return None
        def score(t):
            text = f"{t.title} {t.instruction}"
            deploy_only = bool(re.match(r"(?i)^\W*(deploy|publish|release|ship)\b", t.instruction or t.title))
            return (not deploy_only, len(_BUILDISH_RE.findall(text)))
        candidates = [t for t in eng if t.should_build is None]
        best = max(candidates, key=lambda t: (score(t), -plan.tasks.index(t)))
        best.should_build = True
        flagged = [best]
    for t in eng:
        if t.should_build is None:
            t.should_build = False
    return flagged[0].task_id


_one_line_summary = one_line_summary


class AICofounder:
    def __init__(
        self,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        persistent_store: Optional[PersistentMemoryStore] = None,
        project_root: Optional[str] = None,
        auto_open_preview: bool = False,
        founder_id: str = "default",
        data_dir: str = "./neefeel_data",
        state: Optional[CompanyStateStore] = None,
    ):
        # One key and base URL for everyone; each office runs on its own model (see model_registry.py).
        # `model=` forces a single model for every office (tests / quick local runs).
        self._router = ModelRouter(api_key=api_key, base_url=base_url, model=model)
        self._model_client = self._router.client("COFOUNDER")
        self._builder_client = self._router.client("ENGINEERING", builder=True)

        self.founder_id = safe_founder_id(founder_id)
        self.data_dir = data_dir
        self.state = state or CompanyStateStore(os.path.join(data_dir, "neefeel.db"))
        self.project_root = project_root or os.path.join(data_dir, "projects", self.founder_id)

        self.session_manager = SessionConversationManager(max_history_turns=12)
        self.memory = CompanyMemory(
            persistent_store
            or SQLitePersistentStore(self.state, self.founder_id, DeterministicHashEmbedding()),
            state=self.state, founder_id=self.founder_id,
        )
        self.hitl_gate = HITLGate()
        self._conflict_resolver = ConflictResolver(self._model_client)

        pr = self.project_root
        self._executives: Dict[Department, BaseExecutive] = {
            Department.CEO: CEOExecutive(self._router.client("CEO"), pr),
            Department.PRODUCT: ProductExecutive(self._router.client("PRODUCT"), pr),
            Department.DESIGN: DesignExecutive(self._router.client("DESIGN"), pr),
            Department.ENGINEERING: EngineeringExecutive(
                self._router.client("ENGINEERING"), pr, auto_open_preview, builder_client=self._builder_client
            ),
            Department.GROWTH: GrowthExecutive(self._router.client("MARKETING"), pr),
            Department.SALES: SalesExecutive(self._router.client("SALES"), pr),
            Department.FINANCE: FinanceExecutive(self._router.client("FINANCE"), pr),
            Department.OPERATIONS: OperationsExecutive(self._router.client("OPERATIONS"), pr),
            Department.CUSTOMER_SUCCESS: CustomerSuccessExecutive(self._router.client("CUSTOMER_SUCCESS"), pr),
            Department.LEGAL: LegalExecutive(self._router.client("LEGAL"), pr),
            Department.PEOPLE: PeopleExecutive(self._router.client("HR"), pr),
        }

        self._active_graph: Optional[TaskGraph] = None
        self._active_engine: Optional[TaskOrchestrationEngine] = None
        self._active_run_id: Optional[str] = None
        self._active_plan: Optional[DecompositionPlan] = None
        self._active_prompt: str = ""
        self._recorded_turns: Set[Tuple[str, str]] = set()
        self._load_session()

    # -- Persistence ----------------------------------------------------------------------
    def _load_session(self) -> None:
        """Reload the founder's recent conversation so a restart keeps context."""
        for t in self.state.recent_turns(self.founder_id, limit=self.session_manager.max_history_turns * 2,
                                         since=self.session_start()):
            self.session_manager.add_turn(
                role=t["role"], content=t["content"], department=t["department"], task_id=t["task_id"]
            )

    def _remember_turn(self, role: str, content: str, department: Optional[str] = None,
                       task_id: Optional[str] = None, artifacts: Optional[List[str]] = None) -> None:
        self.session_manager.add_turn(role=role, content=content, department=department,
                                      task_id=task_id, artifacts=artifacts)
        self.state.add_turn(self.founder_id, role, content, department, task_id)

    # -- Company state (what the co-founder remembers) -----------------------------------------
    async def update_profile(self, updates: Dict[str, str]) -> None:
        for k, v in updates.items():
            k = re.sub(r"[^a-z0-9_]+", "_", str(k).strip().lower()).strip("_")
            if not k or not str(v).strip():
                continue
            self.state.set_profile(self.founder_id, k, str(v).strip())
            await self.memory.set_global(f"profile:{k}", f"{k.replace('_', ' ')}: {v}")

    async def record_decision(self, text: str, source: str = "chat") -> bool:
        added = self.state.add_decision(self.founder_id, text, source)
        if added:
            await self.memory.set_global(f"decision:{hashlib.sha1(text.lower().encode()).hexdigest()[:12]}", f"Founder decision: {text}")
        return added

    def profile(self) -> Dict[str, str]:
        return self.state.get_profile(self.founder_id)

    def decisions(self) -> List[Dict[str, Any]]:
        return self.state.list_decisions(self.founder_id)

    def goals(self, status: Optional[str] = "active") -> List[Dict[str, Any]]:
        return self.state.list_goals(self.founder_id, status)

    def open_work(self) -> List[Dict[str, str]]:
        return self.state.open_work(self.founder_id, since=self.session_start())

    def session_start(self) -> float:
        """When the current session began. 'Restart the entire session' moves this forward, so older chat and runs
        (which stay saved) are no longer reloaded."""
        try:
            return float(self.state.get_kv(self.founder_id, "session_start") or 0.0)
        except ValueError:
            return 0.0

    def _persist_goals(self, results: List[TaskResult]) -> None:
        for r in results:
            if r.department == Department.CEO and r.status == "completed":
                for g in (r.data or {}).get("goals", []):
                    self.state.upsert_goal(self.founder_id, g["title"], "active",
                                           g.get("metric", ""), g.get("target", ""), g.get("due", ""))

    def _save_progress(self) -> None:
        """Called by the engine after every task change: progress is saved task by task."""
        self._persist_run()

    def _persist_run(self) -> None:
        if not (self._active_engine and self._active_run_id and self._active_plan):
            return
        eng = self._active_engine
        for r in eng.results.values():  # when each task finished, for "completed since your last visit"
            if r.status == "completed" and "completed_at" not in (r.data or {}):
                r.data = {**(r.data or {}), "completed_at": time.time()}
        blob = {
            "results": {tid: r.model_dump(mode="json") for tid, r in eng.results.items()},
            "held": list(eng._held.keys()),
            "approved": sorted(self.hitl_gate._approved),
        }
        statuses = {t.task_id: t.status.value for t in self._active_graph.tasks}
        plan = self._active_plan.model_dump(mode="json")
        # the live graph holds edited instructions; keep them
        for t in plan["tasks"]:
            live = self._active_graph.tasks_by_id.get(t["task_id"])
            if live:
                t["instruction"] = live.instruction
        self.state.save_run(self.founder_id, self._active_run_id, self._active_prompt, plan, blob, statuses)
        self._persist_goals(list(eng.results.values()))

    def load_run(self, run_id: Optional[str] = None) -> Optional[DecompositionPlan]:
        """Re-open a saved run (default: the latest) so pending approvals can be
        answered and blocked work resumed after a restart. Returns its plan."""
        row = (self.state.get_run(self.founder_id, run_id) if run_id
               else self.state.latest_run(self.founder_id, since=self.session_start()))
        if not row:
            return None
        plan = DecompositionPlan.model_validate(row["plan"])
        tasks = []
        for t in plan.tasks:
            st = row["statuses"].get(t.task_id, "pending")
            st = "pending" if st == "in_progress" else st
            tasks.append(t.model_copy(deep=True, update={"status": TaskStatus(st)}))
        graph = TaskGraph(tasks)
        graph.refresh_dependency_states()
        gate = HITLGate()
        gate.apply(graph)
        for tid in row["results"].get("approved", []):
            gate.approve(tid)
        self.hitl_gate = gate
        self.memory.reset_task_context()
        engine = TaskOrchestrationEngine(
            graph=graph,
            executives={d: e.handle for d, e in self._executives.items()},
            memory=self.memory, hitl_gate=gate, session_manager=self.session_manager,
            run_id=row["run_id"],
        )
        for tid, rd in row["results"].get("results", {}).items():
            engine.results[tid] = TaskResult.model_validate(rd)
        for tid in row["results"].get("held", []):
            if tid in engine.results:
                engine._held[tid] = engine.results[tid]
        for t in graph.tasks:  # rebuild Tier-3 upstream context
            res = engine.results.get(t.task_id)
            if res is not None and t.status == TaskStatus.COMPLETED:
                for dep in graph.tasks:
                    if t.task_id in dep.depends_on:
                        self.memory.pass_upstream_output(t.task_id, dep.task_id, res.output)
        engine.on_change = self._save_progress
        self._active_graph, self._active_engine = graph, engine
        self._active_run_id, self._active_plan, self._active_prompt = row["run_id"], plan, row["prompt"]
        self._recorded_turns = {(row["run_id"], tid) for tid, r in engine.results.items() if r.status == "completed"}
        return plan

    async def resume(self) -> List[TaskResult]:
        """Continue any work that is runnable after `load_run` (pending tasks)."""
        eng = self._require_engine()
        results = await eng.run()
        self._sync_session(results)
        self._persist_run()
        return results

    # -- Proactive brief ------------------------------------------------------------------------
    def mark_seen(self) -> Optional[float]:
        """Call once when the founder opens a session. Returns when they were last here (None the
        first time) and records now, so 'completed since your last visit' is measured per visit."""
        prev = self.state.get_kv(self.founder_id, "last_seen")
        self.state.set_kv(self.founder_id, "last_seen", str(time.time()))
        return float(prev) if prev else None

    def brief_facts(self, since: Optional[float] = None) -> ProactiveBrief:
        """Deterministic brief: no model call, always cheap and correct."""
        return deterministic_brief(self.state, self.founder_id, since=since)

    async def morning_brief(self, since: Optional[float] = None) -> ProactiveBrief:
        """The facts, plus a headline, opportunities and recommended next moves written by the model
        from those facts. Falls back to the plain facts if the model call fails."""
        facts = self.brief_facts(since)
        if facts.empty:
            return facts
        try:
            data = await llm.ask_json(
                self._model_client, name="proactive_brief", system_message=BRIEF_SYSTEM_PROMPT,
                prompt=brief_prompt(facts, self.profile(), [d["text"] for d in self.decisions()]),
                source="system",
            )
            if str(data.get("headline", "")).strip():
                facts.headline = str(data["headline"]).strip()
            facts.opportunities = [str(x) for x in (data.get("opportunities") or [])][:3]
            facts.suggestions = [str(x) for x in (data.get("suggestions") or [])][:3]
        except Exception:
            log.exception("morning_brief model step failed; returning plain facts")
        self.state.set_kv(self.founder_id, "last_brief", str(time.time()))
        return facts

    # -- Dialogue -------------------------------------------------------------------------------
    async def chat(self, user_message: str) -> CofounderDialogueResponse:
        session_history = self.session_manager.get_conversation_context()
        company_records = await self.memory.query_all_scopes(user_message, top_k=3)
        company_facts = (
            "\n".join(f"- {r.get('content', '')[:600]}" for r in company_records)
            if company_records else "None."
        )
        brief = self.memory.company_brief() or "Nothing recorded yet."
        open_work = self.open_work()
        open_txt = "\n".join(f"- {w['task_id']} {w['title']}: {w['status']}" for w in open_work[:10]) or "None."
        site = self.website_info()
        site_txt = (f"Built website '{site['name']}' with pages: {', '.join(site['pages'])}. "
                    "Changes to it are applied as targeted edits." if site else "No website has been built yet.")
        full_prompt = (
            f"=== Company Profile, Decisions & Goals ===\n{brief}\n\n"
            f"=== Active Work ===\n{self.active_work_text()}\n\n"
            f"=== Current Website ===\n{site_txt}\n\n"
            f"=== Open Work (needs the founder) ===\n{open_txt}\n\n"
            f"=== Long-Term Company Facts ===\n{company_facts}\n\n"
            f"=== Session Conversation History ===\n{session_history}\n\n"
            f"=== Founder Message ===\n{user_message}"
        )
        try:
            parsed = await llm.ask_json(
                self._model_client, name="cofounder_dialogue",
                system_message=DIALOGUE_SYSTEM_PROMPT, prompt=full_prompt, source="founder",
                validate=CofounderDialogueResponse.model_validate,
            )
        except llm.LLMJSONError as exc:
            parsed = CofounderDialogueResponse(
                intent="conversational_inquiry",
                reply=strip_think(exc.raw) or "I could not formulate a response — please rephrase.",
            )

        parsed.status_line = self._status_line(parsed)
        self._remember_turn("founder", user_message)
        self._remember_turn("cofounder", parsed.reply, artifacts=[f"intent:{parsed.intent}"])
        for d in parsed.decisions:
            await self.record_decision(d)
        if parsed.profile_updates:
            await self.update_profile(parsed.profile_updates)
        return parsed

    def _status_line(self, parsed: CofounderDialogueResponse) -> str:
        """One plain line under the co-founder's reply: is this continuing, new, resuming or a restart?"""
        st = self.work_status()
        if parsed.intent == "restart_session":
            return "🔄 Starting a fresh session. Your company memory and earlier runs stay saved."
        if parsed.intent == "resume_work":
            if st is None or not (st["can_continue"] or st["failed"]):
                return "Nothing to resume: there is no unfinished work."
            n_fail = len([f for f in st["failed"] if not f["rejected"]])
            return (f"▶ Picking up where we stopped: retrying {n_fail} failed task(s) and running {len(st['waiting'])} waiting. "
                    "Finished work is kept.")
        if parsed.intent == "ready_for_execution":
            if st is not None and parsed.work_relation != "new":
                parsed.work_relation = "continues"
                return (f"↪ Continuing your current work ({st['done']} of {st['total']} tasks done): "
                        "adding to the same plan, finished work is kept.")
            parsed.work_relation = "new"
            if st is None:
                return ""  # nothing earlier to continue: no need to announce anything
            extra = (f" Your {st['total'] - st['done']} unfinished task(s) stay saved; say 'continue' to pick them up."
                     if st is not None and st["unfinished"] else "")
            return "✨ This is new work, so I'm starting a fresh plan." + extra
        return ""

    # -- Planning -------------------------------------------------------------------------------
    def _existing_work_text(self) -> str:
        """Every task of the active plan with its status and a one-line result, for 'continue' planning."""
        g, eng = self._active_graph, self._active_engine
        if g is None or eng is None:
            return ""
        lines = []
        for t in g.tasks:
            res = eng.results.get(t.task_id)
            gist = f" -> {_one_line_summary(res.output)[:160]}" if res is not None and t.status == TaskStatus.COMPLETED else ""
            lines.append(f"- {t.task_id} [{t.department.value}] {t.title}: {t.status.value}{gist}")
        site = self.website_info()
        if site:
            lines.append(f"A website '{site['name']}' already exists (pages: {', '.join(site['pages'])}). "
                         "Do NOT plan a new build; changes to it are made as targeted edits.")
        return "\n".join(lines)

    def _renumber_new_tasks(self, plan: DecompositionPlan) -> DecompositionPlan:
        """New tasks get ids after the existing ones (never trust the model's numbering); dependencies on
        existing tasks are kept, anything unknown is dropped."""
        existing = set(self._active_graph.tasks_by_id) if self._active_graph else set()
        nums = [int(m.group(1)) for tid in existing if (m := re.fullmatch(r"T(\d+)", tid))]
        nxt = max(nums, default=0) + 1
        mapping = {}
        for t in plan.tasks:
            mapping[t.task_id] = f"T{nxt}"
            nxt += 1
        for t in plan.tasks:
            t.depends_on = [mapping.get(d, d) for d in t.depends_on if d in mapping or d in existing]
            t.task_id = mapping[t.task_id]
        return plan

    async def decompose(self, founder_prompt: str, continuing: bool = False) -> DecompositionPlan:
        """Plans the founder's directive. With continuing=True the active work is shown to the planner and only the
        NEW work is planned (ids continue after the existing tasks)."""
        session_ctx = self.session_manager.get_conversation_context()
        brief = self.memory.company_brief()
        existing_txt = self._existing_work_text() if continuing else ""
        continuing = bool(existing_txt)
        full_prompt = (
            (f"{brief}\n\n" if brief else "")
            + (f"=== Existing Work ===\n{existing_txt}\n\n" if continuing else "")
            + f"{session_ctx}\n\nFounder Intent for Execution:\n{founder_prompt}"
        )

        def _validate(data: dict) -> DecompositionPlan:
            plan = DecompositionPlan.model_validate(data)
            if continuing:
                plan = self._renumber_new_tasks(plan)
                TaskGraph([t.model_copy(deep=True) for t in self._active_graph.tasks] + list(plan.tasks))
            else:
                TaskGraph(plan.tasks)  # unique ids, known deps, no cycles
            return plan

        plan = await llm.ask_json(
            self._model_client, name="intent_decomposer",
            system_message=DECOMPOSITION_SYSTEM_PROMPT, prompt=full_prompt,
            source="founder", validate=_validate,
        )
        plan.founder_prompt = founder_prompt
        if continuing and self.website_info():
            for t in plan.tasks:  # the site exists: never rebuild it as a side effect of new work
                t.should_build = False
        else:
            ensure_build_task(plan)
        return plan

    # -- Execution ------------------------------------------------------------------------------
    def _new_run_id(self) -> str:
        return f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"

    async def _run_pipeline(self, plan: DecompositionPlan) -> List[TaskResult]:
        graph = TaskGraph([
            t.model_copy(deep=True, update={"status": TaskStatus.PENDING}) for t in plan.tasks
        ])
        self.hitl_gate = HITLGate()
        self.hitl_gate.apply(graph)
        self.memory.reset_task_context()

        run_id = self._new_run_id()
        engine = TaskOrchestrationEngine(
            graph=graph,
            executives={dept: exe.handle for dept, exe in self._executives.items()},
            memory=self.memory, hitl_gate=self.hitl_gate,
            session_manager=self.session_manager, run_id=run_id,
        )
        engine.on_change = self._save_progress
        self._active_graph, self._active_engine, self._active_run_id = graph, engine, run_id
        self._active_plan, self._active_prompt = plan, plan.founder_prompt
        self._recorded_turns = set()
        self._persist_run()  # the plan survives even if the process dies mid-run

        results = await engine.run()
        self._sync_session(results)
        self._persist_run()
        return results

    execute = _run_pipeline

    async def add_work(self, plan: DecompositionPlan) -> List[TaskResult]:
        """CONTINUES the active run: the plan's new tasks join the same graph (finished work stays as it is, new
        tasks can use its outputs) and only they run."""
        eng = self._require_engine()
        new = [t.model_copy(deep=True, update={"status": TaskStatus.PENDING}) for t in plan.tasks]
        eng.graph.add_tasks(new)
        self.hitl_gate.apply(eng.graph)
        for t in new:
            for dep in t.depends_on:
                done = eng.results.get(dep)
                if done is not None and eng.graph.get(dep).status == TaskStatus.COMPLETED:
                    self.memory.pass_upstream_output(dep, t.task_id, done.output)
        if self._active_plan is not None:
            self._active_plan.tasks.extend(plan.tasks)
            self._active_plan.summary = f"{self._active_plan.summary}\n+ {plan.summary}".strip()
        self._persist_run()
        results = await eng.run()
        self._sync_session(results)
        self._persist_run()
        return results

    # -- Unfinished work: status, retry, continue --------------------------------------------------------------
    def work_status(self) -> Optional[Dict[str, Any]]:
        """Where the active run stands, or None when there is no run. `unfinished` is True while anything is not
        completed. Lists: failed (with the reason), waiting_approval, waiting (pending / blocked on a dependency /
        interrupted)."""
        g, eng = self._active_graph, self._active_engine
        if g is None or eng is None:
            return None
        info: Dict[str, Any] = {"total": len(g.tasks), "done": 0, "failed": [], "waiting_approval": [], "waiting": []}
        for t in g.tasks:
            row = {"task_id": t.task_id, "title": t.title, "department": t.department.value}
            if t.status == TaskStatus.COMPLETED:
                info["done"] += 1
            elif t.status == TaskStatus.FAILED:
                res = eng.results.get(t.task_id)
                info["failed"].append({**row, "error": (res.output if res else "")[:300],
                                       "rejected": bool(res and (res.data or {}).get("rejected"))})
            elif t.status == TaskStatus.BLOCKED_ON_HITL:
                info["waiting_approval"].append(row)
            elif t.status != TaskStatus.IN_PROGRESS:
                info["waiting"].append(row)
        info["unfinished"] = info["done"] < info["total"]
        info["can_continue"] = bool([f for f in info["failed"] if not f["rejected"]] or info["waiting"])
        return info

    async def retry_failed(self, task_ids: Optional[List[str]] = None) -> List[TaskResult]:
        """Re-runs only the failed task(s); everything finished is kept and waiting tasks follow automatically."""
        results = await self._require_engine().retry_failed(task_ids)
        self._sync_session(results)
        self._persist_run()
        return results

    async def continue_work(self) -> List[TaskResult]:
        """Continue exactly where things stopped: retry failed tasks, run waiting or interrupted ones."""
        results = await self._require_engine().continue_work()
        self._sync_session(results)
        self._persist_run()
        return results

    def active_work_text(self) -> str:
        st = self.work_status()
        if st is None:
            return "None (no plan has been run in this session)."
        lines = [f"Request: {self._active_prompt[:300]}",
                 f"{st['done']} of {st['total']} tasks done."]
        for key, label in (("failed", "FAILED"), ("waiting_approval", "WAITING FOR THE FOUNDER'S APPROVAL"), ("waiting", "WAITING / NOT STARTED")):
            for r in st[key]:
                lines.append(f"- {r['task_id']} {r['title']} [{r['department']}]: {label}")
        return "\n".join(lines)

    def restart_session(self) -> None:
        """'Restart the entire session': a clean slate for the conversation and the active run. Nothing is deleted;
        company memory, decisions, goals and past runs stay saved."""
        self.reset_session()
        self.state.set_kv(self.founder_id, "session_start", str(time.time()))
        self._remember_turn("cofounder", "Fresh session started. Your company memory and earlier runs are still saved.")

    def build_progress(self) -> Optional[Dict[str, Any]]:
        """While a website is being generated: {stage, project_dir, done: [pages], total, version}; else None.
        project_dir is None until the site plan exists."""
        prog = self._executives[Department.ENGINEERING].build_progress
        return dict(prog) if prog else None

    def current_results(self) -> List[TaskResult]:
        return list(self._active_engine.results.values()) if self._active_engine else []

    def _sync_session(self, results: List[TaskResult]) -> None:
        for r in results:
            key = (self._active_run_id or "", r.task_id)
            if r.status == "completed" and key not in self._recorded_turns:
                self._recorded_turns.add(key)
                self._remember_turn("executive", r.output[:500], department=r.department.value,
                                    task_id=r.task_id, artifacts=r.artifacts)

    def _require_engine(self) -> TaskOrchestrationEngine:
        if self._active_engine is None:
            raise RuntimeError("No active run. Call decompose() and execute() first.")
        return self._active_engine

    async def approve(self, task_id: str) -> List[TaskResult]:
        results = await self._require_engine().resume_after_approval(task_id)
        self._sync_session(results); self._persist_run()
        return results

    async def approve_all(self, task_ids: List[str]) -> List[TaskResult]:
        results = await self._require_engine().approve_multiple(task_ids)
        self._sync_session(results); self._persist_run()
        return results

    async def reject(self, task_id: str, reason: str = "") -> TaskResult:
        result = await self._require_engine().reject(task_id, reason)
        self._persist_run()
        return result

    async def modify_and_resume(self, task_id: str, new_instruction: str) -> List[TaskResult]:
        results = await self._require_engine().modify_and_resume(task_id, new_instruction)
        self._sync_session(results); self._persist_run()
        return results

    # -- Website edits (targeted; never a rebuild) ---------------------------------------------------------
    def website_info(self) -> Optional[Dict[str, Any]]:
        """The most recent built website of the active run, or None."""
        if not self._active_engine:
            return None
        for tid in reversed(list(self._active_engine.results)):
            r = self._active_engine.results[tid]
            pv = (r.data or {}).get("preview") if r.department == Department.ENGINEERING else None
            if pv and pv.get("project_dir") and os.path.isdir(pv["project_dir"]):
                pages = sorted(f for f in os.listdir(pv["project_dir"]) if f.endswith(".html"))
                return {"task_id": tid, "project_dir": pv["project_dir"], "pages": pages,
                        "name": os.path.basename(pv["project_dir"]), "can_undo": bool(list_snapshots(pv["project_dir"]))}
        return None

    async def edit_website(self, change: str) -> EditOutcome:
        """Applies ONE requested change to the existing website: only the pages the change needs are
        regenerated; every other page is left byte-for-byte as it was. The previous files are snapshotted
        so `undo_website_edit()` can restore them."""
        info = self.website_info()
        if info is None:
            raise RuntimeError("There is no built website to edit yet.")
        builder = self._executives[Department.ENGINEERING].builder
        out = await edit_site(builder, info["project_dir"], change, company=self.memory.company_brief())
        if out.changed:
            res = self._active_engine.results[info["task_id"]]
            edits = list((res.data or {}).get("edits", []))
            edits.append({"at": time.time(), "change": change, "summary": out.summary,
                          "edited": out.edited, "added": out.added})
            res.data = {**(res.data or {}), "edits": edits}
            res.data.setdefault("preview", {})["pages"] = sorted(
                f for f in os.listdir(info["project_dir"]) if f.endswith(".html"))
            self._remember_turn("executive", f"Website edit: {out.summary or change}", department="engineering",
                                task_id=info["task_id"])
            self._persist_run()
        return out

    def undo_website_edit(self) -> Optional[EditOutcome]:
        info = self.website_info()
        out = revert_last_edit(info["project_dir"]) if info else None
        if out is not None:
            res = self._active_engine.results[info["task_id"]]
            res.data.setdefault("preview", {})["pages"] = sorted(
                f for f in os.listdir(info["project_dir"]) if f.endswith(".html"))
            res.data["edits"] = list(res.data.get("edits", []))[:-1]
            self._persist_run()
        return out

    async def rebuild_prototype(self, task_id: str) -> TaskResult:
        engine = self._require_engine()
        task, result = engine._get_task(task_id), engine.results.get(task_id)
        if task is None or result is None or task.department != Department.ENGINEERING:
            raise ValueError(f"'{task_id}' is not a finished engineering task")
        ctx = {
            "run_id": self._active_run_id,
            "task": self.memory.get_task_context(task_id),  # upstream Product/Design outputs
            "company": self.memory.company_brief(),
        }
        await self._executives[Department.ENGINEERING].build_prototype(task, result, ctx)
        self._persist_run()
        return result

    # -- Synthesis ------------------------------------------------------------------------------
    async def synthesize(
        self, founder_prompt: str, plan: DecompositionPlan, results: Optional[List[TaskResult]] = None,
    ) -> ExecutiveBriefing:
        latest: Dict[str, TaskResult] = {}
        for r in (results if results is not None else self.current_results()):
            latest[r.task_id] = r
        tasks = self._active_graph.tasks_by_id if self._active_graph else {t.task_id: t for t in plan.tasks}

        conflicts = await self._conflict_resolver.detect_and_resolve(tasks, latest)
        conflict_strings = [f"[{c.summary}] Resolution: {c.resolution_proposal}" for c in conflicts]
        pending = self.hitl_gate.pending_confirmations(self._active_graph) if self._active_graph else []

        preview_url = None
        for r in latest.values():
            preview = (r.data or {}).get("preview")
            if preview and preview.get("index_path"):
                preview_url = preview["index_path"]

        deliverables: List[str] = []
        all_risks: List[str] = []
        for tid, r in latest.items():
            title = tasks[tid].title if tid in tasks else tid
            dept = r.department.value
            if r.status == "completed":
                files = f" [{len(r.artifacts)} file(s)]" if r.artifacts else ""
                deliverables.append(f"{tid} ({dept}) — {title}: {_one_line_summary(r.output)}{files}")
            elif r.status == "blocked_on_hitl":
                deliverables.append(f"{tid} ({dept}) — {title}: awaiting founder approval")
            else:
                deliverables.append(f"{tid} ({dept}) — {title}: {r.status}")
            for risk in r.risks:
                if risk not in all_risks:
                    all_risks.append(risk)

        task_status = {tid: t.status.value for tid, t in tasks.items()}
        active_goals = self.goals("active")
        payload = {
            "founder_prompt": founder_prompt,
            "plan_summary": plan.summary,
            "company_profile": self.profile(),
            "founder_decisions": [d["text"] for d in self.decisions()][-12:],
            "active_goals": [g["title"] for g in active_goals],
            "task_status": task_status,
            "results": [
                {
                    "task_id": r.task_id,
                    "title": tasks[r.task_id].title if r.task_id in tasks else r.task_id,
                    "department": r.department.value,
                    "status": r.status,
                    "output_head": r.output[:900],
                    "risks": r.risks,
                }
                for r in latest.values()
            ],
            "conflicts": conflict_strings,
            "pending_confirmations": pending,
        }

        try:
            briefing = await llm.ask_json(
                self._model_client, name="executive_synthesizer",
                system_message=SYNTHESIS_SYSTEM_PROMPT,
                prompt=json.dumps(payload, indent=2), source="system",
                validate=ExecutiveBriefing.model_validate,
            )
        except (llm.LLMJSONError, RuntimeError) as exc:
            lines = [f"- {tid}: {status}" for tid, status in task_status.items()]
            raw = getattr(exc, "raw", "")
            briefing = ExecutiveBriefing(
                strategy_summary=(
                    f"Automatic briefing unavailable ({type(exc).__name__}). Task status:\n" + "\n".join(lines)
                    + (f"\n\nModel's raw reply:\n{strip_think(raw)}" if raw else "")
                ),
            )

        briefing.deliverables = deliverables
        if not briefing.risks:
            briefing.risks = all_risks
        if not briefing.conflicts:
            briefing.conflicts = conflict_strings
        for title in pending:
            if not any(title in a for a in briefing.next_actions):
                briefing.next_actions.append(f"Founder decision needed: approve or reject '{title}'")
        briefing.pending_confirmations = pending
        briefing.goals = [g["title"] for g in active_goals]
        briefing.preview_url = preview_url
        return briefing

    async def run(self, founder_prompt: str) -> ExecutiveBriefing:
        plan = await self.decompose(founder_prompt)
        await self.execute(plan)
        return await self.synthesize(founder_prompt, plan)

    def reset_session(self) -> None:
        """Forget the live conversation and active run. Saved company state
        (profile, decisions, goals, vector memory, run history) is kept."""
        self.session_manager.clear()
        self.memory.reset_task_context()
        self.hitl_gate = HITLGate()
        self._active_graph = self._active_engine = self._active_run_id = self._active_plan = None
        self._recorded_turns.clear()

    async def close(self) -> None:
        await self._router.close()
        self.state.close()
