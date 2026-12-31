import asyncio, json
import pytest
from neefeel import llm
from neefeel.cofounder import AICofounder, DECOMPOSITION_SYSTEM_PROMPT, DIALOGUE_SYSTEM_PROMPT
from neefeel.executives.ceo import parse_goals
from neefeel.memory.embeddings import DeterministicHashEmbedding
from neefeel.memory.sqlite_store import SQLitePersistentStore
from neefeel.models import Department, StructuredTask
from neefeel.safety.hitl import keyword_flags_hitl
from neefeel.state.store import CompanyStateStore, safe_founder_id


def run(c): return asyncio.run(c)


# ---- state store -------------------------------------------------------------
def test_safe_founder_id():
    assert safe_founder_id("  Ada L./../x ") == "ada-l-x"
    assert safe_founder_id("") == "default"


def test_state_roundtrip_dedupe_and_isolation(tmp_path):
    db = tmp_path / "s.db"
    s = CompanyStateStore(db)
    s.set_profile("a", "market", "africa"); s.set_profile("a", "market", "nigeria")
    assert s.get_profile("a") == {"market": "nigeria"} and s.get_profile("b") == {}
    assert s.add_decision("a", "Use Paystack") and not s.add_decision("a", "use paystack")
    s.upsert_goal("a", "10 pilots", metric="pilots", target="10")
    s.upsert_goal("a", "10 pilots", status="done")
    assert [g["status"] for g in s.list_goals("a")] == ["done"]
    assert s.list_decisions("b") == [] and s.list_goals("b") == []
    s.close()
    s2 = CompanyStateStore(db)  # new connection = "restart"
    assert s2.get_profile("a")["market"] == "nigeria" and len(s2.list_decisions("a")) == 1


def test_vector_store_persists_and_isolates(tmp_path):
    st = CompanyStateStore(tmp_path / "v.db"); emb = DeterministicHashEmbedding()
    a = SQLitePersistentStore(st, "a", emb); b = SQLitePersistentStore(st, "b", emb)
    run(a.upsert("ns", "k", "pricing is monthly"))
    assert [r.text for r in run(a.semantic_query("ns", "pricing"))] == ["pricing is monthly"]
    assert run(b.semantic_query("ns", "pricing")) == [] and run(b.get("ns", "k")) is None
    again = SQLitePersistentStore(CompanyStateStore(tmp_path / "v.db"), "a", emb)
    assert run(again.get("ns", "k")).text == "pricing is monthly"


# ---- CEO ------------------------------------------------------------------------
def test_parse_goals():
    txt = "Priorities\n1. x\n\nGOALS:\n- Sign 10 pilots | metric: signed | target: 10 | due: Q1\n- Ship MVP\n\nRisks: None"
    g = parse_goals(txt)
    assert g[0] == {"title": "Sign 10 pilots", "metric": "signed", "target": "10", "due": "Q1"}
    assert g[1]["title"] == "Ship MVP" and parse_goals("no block") == [] and parse_goals("GOALS:\n- None\n") == []


# ---- department parsing + gate ---------------------------------------------------------
@pytest.mark.parametrize("raw,exp", [("Customer Success", "customer_success"), ("customer-success", "customer_success"),
    ("Marketing", "growth"), ("HR", "people"), ("CEO Office", "ceo"), ("CEO", "ceo"), ("Legal", "legal")])
def test_department_spellings(raw, exp):
    t = StructuredTask(task_id="T1", department=raw, title="t", instruction="i")
    assert t.department.value == exp


@pytest.mark.parametrize("text,flag", [
    ("Design the checkout payment screen", False), ("Write the billing policy", False),
    ("Draft a pilot term sheet for Acme", False), ("Plan the launch checklist", False),
    ("Model unit economics and pricing", False),
    ("Deploy to production on Netlify", True), ("Charge customers monthly via Paystack", True),
    ("Send email to customers about the outage", True), ("Publish the page", True),
    ("Delete old user records", True), ("Sign the contract with Acme", True),
    ("Prepare the page, then publish it", True),
])
def test_hitl_matrix(text, flag):
    assert keyword_flags_hitl(text) is flag


# ---- prompt alignment ----------------------------------------------------------------------
def test_planner_and_dialogue_know_every_office():
    for d in Department:
        if d.value in ("ceo", "customer_success"):
            assert d.value in DECOMPOSITION_SYSTEM_PROMPT
        else:
            assert d.value in DECOMPOSITION_SYSTEM_PROMPT
    for key in ("decisions", "profile_updates", "execution_brief"):
        assert key in DIALOGUE_SYSTEM_PROMPT


def test_ceo_prompt_has_goal_contract():
    from neefeel.executives.ceo import CEOExecutive
    assert "GOALS:" in CEOExecutive.system_prompt and "Priorities" in CEOExecutive.system_prompt


# ---- end to end with a fake model ----------------------------------------------------------------
PLAN = {"founder_prompt": "x", "summary": "Pilot plan", "tasks": [
    {"task_id": "T1", "department": "Product", "title": "PRD", "instruction": "Write the PRD."},
    {"task_id": "T2", "department": "Customer Success", "title": "Onboarding", "instruction": "Design onboarding.", "depends_on": ["T1"]},
    {"task_id": "T3", "department": "Legal", "title": "Compliance checklist", "instruction": "Draft a compliance checklist.", "depends_on": ["T1"]},
    {"task_id": "T4", "department": "CEO", "title": "Plan", "instruction": "Set priorities.", "depends_on": ["T2", "T3"]},
]}


def fake(prompts):
    async def _ask(model_client, *, name, system_message, prompt, **kw):
        prompts.append((name, prompt))
        if name == "cofounder_dialogue":
            return json.dumps({"intent": "ready_for_execution", "reply": "Go.", "execution_brief": "Build pilots.",
                               "decisions": ["Target market is design agencies"], "profile_updates": {"market": "design agencies"}})
        if name == "intent_decomposer":
            return json.dumps(PLAN)
        if name == "ceoexecutive":
            return "Priorities\n1. Pilots\n\nGOALS:\n- Sign 10 pilots | metric: signed | target: 10 | due: Q1\n\nRisks: None"
        if name == "executive_synthesizer":
            return json.dumps({"strategy_summary": "ok", "risks": [], "conflicts": [], "next_actions": []})
        return "Some deliverable.\nRisks: None"
    return _ask


def make(tmp_path, founder="ada"):
    return AICofounder(api_key="k", base_url="http://localhost:1", data_dir=str(tmp_path), founder_id=founder)


def test_memory_survives_restart_and_is_founder_scoped(tmp_path, monkeypatch):
    prompts = []; monkeypatch.setattr(llm, "ask", fake(prompts))
    c = make(tmp_path)
    parsed = run(c.chat("We build for design agencies. Go."))
    assert parsed.intent == "ready_for_execution"
    plan = run(c.decompose(parsed.execution_brief))
    assert {t.department.value for t in plan.tasks} == {"product", "customer_success", "legal", "ceo"}
    run(c.execute(plan))
    # legal is gated -> CEO waits; nothing leaked, goals not yet persisted
    assert c.goals() == []
    assert sorted(w["task_id"] for w in c.open_work()) == ["T3", "T4"]
    # the decision reached the offices' prompts
    assert any(n == "productexecutive" and "Target market is design agencies" in p for n, p in prompts)

    # ---- restart: brand-new objects, same disk ----
    c2 = make(tmp_path)
    assert c2.profile()["market"] == "design agencies"
    assert [d["text"] for d in c2.decisions()] == ["Target market is design agencies"]
    assert "Go." in c2.session_manager.get_conversation_context()
    plan2 = c2.load_run()
    assert plan2 is not None and {t.task_id for t in plan2.tasks} == {"T1", "T2", "T3", "T4"}
    assert [t.task_id for t in c2._active_graph.pending_hitl()] == ["T3"]
    run(c2.approve("T3"))                      # approval after restart -> unblocks the CEO
    assert all(t.status.value == "completed" for t in c2._active_graph.tasks)
    assert c2.goals()[0]["title"] == "Sign 10 pilots" and c2.open_work() == []
    brief = run(c2.synthesize(plan2.founder_prompt, plan2))
    assert brief.goals == ["Sign 10 pilots"]

    # ---- another founder sees nothing ----
    other = make(tmp_path, "bola")
    assert other.profile() == {} and other.decisions() == [] and other.goals() == [] and other.load_run() is None
    assert run(other.memory.query_all_scopes("design agencies")) == []


def test_run_directories_are_per_founder(tmp_path):
    assert make(tmp_path, "ada").project_root != make(tmp_path, "bola").project_root
