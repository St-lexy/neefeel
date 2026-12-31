"""Regression: a task had to be approved over and over (12+ clicks) and never completed."""
import asyncio
from neefeel.models import Department as D
from neefeel.orchestration.engine import TaskOrchestrationEngine
from neefeel.orchestration.task_graph import TaskGraph
from neefeel.memory.scopes import CompanyMemory
from neefeel.memory.persistent_store import InMemoryPersistentStore
from neefeel.memory.embeddings import DeterministicHashEmbedding
from neefeel.safety.hitl import HITLGate
from helpers import mk, ok


def test_every_department_that_self_flags_clears_with_one_approval_and_one_run():
    runs = {}
    async def h(task, ctx):
        runs[task.task_id] = runs.get(task.task_id, 0) + 1
        return ok(task, "draft", status="blocked_on_hitl")        # office tags its draft for review EVERY time
    flagging = [D.SALES, D.LEGAL, D.FINANCE, D.OPERATIONS, D.CUSTOMER_SUCCESS, D.PEOPLE]
    tasks = [mk("T0")] + [mk(f"T{i+1}", d, ["T0"]) for i, d in enumerate(flagging)]
    g = TaskGraph(tasks); gate = HITLGate(); gate.apply(g)
    e = TaskOrchestrationEngine(g, {d: h for d in D}, CompanyMemory(InMemoryPersistentStore(DeterministicHashEmbedding())), gate)
    asyncio.run(e.run())
    clicks = {}
    for _ in range(5):
        pend = [t.task_id for t in g.pending_hitl()]
        if not pend: break
        for tid in pend:
            asyncio.run(e.resume_after_approval(tid)); clicks[tid] = clicks.get(tid, 0) + 1
    assert all(t.status.value == "completed" for t in g.tasks)
    assert max(clicks.values()) == 1                                   # was 12+ and never completed
    assert all(n == 1 for n in runs.values())                          # approving never re-calls the model


def test_synthesis_uses_latest_result_per_task(monkeypatch):
    import json
    from autogen_agentchat.agents import AssistantAgent
    from autogen_agentchat.base import Response
    from autogen_agentchat.messages import TextMessage
    import neefeel.cofounder as cf
    plan = {"founder_prompt": "x", "summary": "s", "tasks": [
        {"task_id": "T1", "department": "legal", "title": "ToS", "instruction": "Draft ToS", "depends_on": []}]}
    seen = {}
    async def fake(self, messages, cancellation_token=None):
        seen[self.name] = messages[0].content
        out = {"intent_decomposer": json.dumps(plan),
               "executive_synthesizer": json.dumps({"strategy_summary": "S", "deliverables": [], "risks": [], "conflicts": [], "next_actions": []}),
               }.get(self.name, "Draft ToS.\n\nRisks: None\nSTATUS: blocked_on_hitl")
        return Response(chat_message=TextMessage(content=out, source=self.name))
    monkeypatch.setattr(AssistantAgent, "on_messages", fake)
    co = cf.AICofounder(model="m", base_url="http://x/v1", api_key="k")
    p = asyncio.run(co.decompose("go")); results = asyncio.run(co._run_pipeline(p))
    asyncio.run(co.approve("T1"))
    results.extend(asyncio.run(co.approve("T1")))                       # main.py-style accumulation must not matter
    b = asyncio.run(co.synthesize("go", p, results))
    assert len(b.deliverables) == 1 and "requires founder authorization" not in b.deliverables[0]
    assert json.loads(seen["executive_synthesizer"])["results"][0]["status"] == "completed"
    asyncio.run(co.close())
