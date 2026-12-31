"""
Phase 4 (persistent): Scoped 3-Tier Company Memory.

Tier 1 (Global) and Tier 2 (Department) live in a `PersistentMemoryStore`
(Pinecone in production, `InMemoryPersistentStore` for local dev) and are
retrieved semantically. Tier 3 (Task) is deliberately NOT vectorized — it's
ephemeral, dependency-bound context, so it lives in a plain in-process dict
that's discarded at the end of a run, and upstream predecessor output is
passed straight into a downstream dependent's prompt with no round trip
through the vector store.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..models import Department, StructuredTask
from .persistent_store import MemoryRecord, PersistentMemoryStore

GLOBAL_NAMESPACE = "neefeel-global"


def department_namespace(department: Department) -> str:
    return f"neefeel-{department.value}"


def _reserved_departments() -> List[Department]:
    # Iterating the enum skips alias members (MARKETING, HR), so this is one per office.
    return list(Department)


class CompanyMemory:
    def __init__(self, store: PersistentMemoryStore, semantic_top_k: int = 5,
                 state: Optional[Any] = None, founder_id: Optional[str] = None):
        self._store = store
        self._top_k = semantic_top_k
        # Optional structured company state (profile / decisions / goals). When
        # present it is injected into every office's context, so decisions the
        # founder made in chat bind the offices without a vector lookup.
        self._state = state
        self._founder_id = founder_id
        self._task_context: Dict[str, Dict[str, Any]] = {}  # ephemeral, never persisted

    # -- Tier 1: Global (immutable venture anchors) ----------------------------------
    async def set_global(self, key: str, text: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        await self._store.upsert(GLOBAL_NAMESPACE, key, text, metadata)

    async def seed_global_identity(
        self, company_name: str, mission: str, vision: str, brand_assets: Optional[List[str]] = None
    ) -> None:
        await self.set_global("company_name", company_name)
        await self.set_global("mission", mission)
        await self.set_global("vision", vision)
        if brand_assets:
            await self.set_global("brand_assets", "; ".join(brand_assets))

    async def get_global_context(self, query_text: str) -> List[MemoryRecord]:
        return await self._store.semantic_query(GLOBAL_NAMESPACE, query_text, self._top_k)

    # -- Tier 2: Department (isolated per-department namespace) ------------------------
    async def record_department_fact(
        self, department: Department, key: str, text: str, metadata: Optional[Dict[str, Any]] = None
    ) -> None:
        await self._store.upsert(department_namespace(department), key, text, metadata)

    async def get_department_context(self, department: Department, query_text: str) -> List[MemoryRecord]:
        return await self._store.semantic_query(department_namespace(department), query_text, self._top_k)

    async def record_result_as_department_fact(self, task: StructuredTask, summary: str) -> None:
        await self.record_department_fact(
            task.department, task.task_id, summary,
            metadata={"task_id": task.task_id, "title": task.title},
        )

    async def query_all_scopes(self, query_text: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Semantic search across the global namespace AND every department
        namespace, merged and re-ranked by score. This deliberately breaks
        department isolation — it's for the founder-facing `AICofounder.chat()`
        assistant, which is allowed to see across the whole venture, not for
        task dispatch (which must keep using `build_context_for_task`, the
        only method that respects per-department isolation)."""
        all_hits: List[MemoryRecord] = list(await self.get_global_context(query_text))
        for department in _reserved_departments():
            all_hits.extend(await self.get_department_context(department, query_text))
        all_hits.sort(key=lambda r: r.score if r.score is not None else 0.0, reverse=True)
        return [
            {"content": r.text, "score": r.score, "metadata": r.metadata}
            for r in all_hits[:top_k]
        ]

    # -- Tier 3: Task (ephemeral, dependency-bound, never vectorized) -------------------
    def record_task_context(self, task_id: str, key: str, value: Any) -> None:
        self._task_context.setdefault(task_id, {})[key] = value

    def reset_task_context(self) -> None:
        """Tier 3 is per-run. Called when a new run starts so stale upstream
        output from an earlier run can never leak into a new plan."""
        self._task_context.clear()

    def get_task_context(self, task_id: str) -> Dict[str, Any]:
        return dict(self._task_context.get(task_id, {}))

    def pass_upstream_output(self, upstream_task_id: str, downstream_task_id: str, output: str) -> None:
        """Tier-3 task-scoped memory: pushes a completed upstream task's
        output into its downstream dependent's ephemeral task context.

        Fixed: this previously wrote to `self.task_outputs`, an attribute
        that was never initialized anywhere in this class — the first call
        (i.e. the first time any task with a real dependent completed)
        raised AttributeError and crashed the pipeline. It also wrote to a
        dict keyed by (upstream_id, downstream_id) that nothing ever read
        back out — `build_context_for_task()` reads `_task_context` via
        `get_task_context(task_id)`, which is populated by
        `record_task_context()`, not by the old `task_outputs` dict. Routing
        through `record_task_context` here is what actually makes the
        upstream output show up in the downstream task's
        "Upstream Dependency Output" context section in `executives/base.py`.
        """
        self.record_task_context(downstream_task_id, upstream_task_id, output)

    def company_brief(self, max_decisions: int = 12) -> str:
        """Profile + standing decisions + active goals as plain text ('' if none)."""
        if self._state is None or not self._founder_id:
            return ""
        fid, parts = self._founder_id, []
        profile = self._state.get_profile(fid)
        if profile:
            parts.append("Company profile:\n" + "\n".join(f"- {k}: {v}" for k, v in profile.items()))
        decisions = self._state.list_decisions(fid, limit=max_decisions)
        if decisions:
            parts.append("Founder decisions (binding unless the founder changes them):\n"
                         + "\n".join(f"- {d['text']}" for d in decisions))
        goals = self._state.list_goals(fid, status="active")
        if goals:
            lines = []
            for g in goals:
                extra = " | ".join(x for x in (g["metric"] and f"metric: {g['metric']}",
                                               g["target"] and f"target: {g['target']}",
                                               g["due"] and f"due: {g['due']}") if x)
                lines.append(f"- {g['title']}" + (f" ({extra})" if extra else ""))
            parts.append("Active goals:\n" + "\n".join(lines))
        return "\n\n".join(parts)

    # -- Composed context for dispatch ----------------------------------------------------
    async def build_context_for_task(self, task: StructuredTask) -> Dict[str, Any]:
        """The only method executives call. Global + this department's
        semantic history + this task's direct upstream context — nothing
        from any other department's namespace."""
        global_hits = await self.get_global_context(task.instruction)
        dept_hits = await self.get_department_context(task.department, task.instruction)
        return {
            "global": [r.text for r in global_hits],
            "department_history": [r.text for r in dept_hits],
            "task": self.get_task_context(task.task_id),
            "company": self.company_brief(),
        }
