import asyncio, json
import pytest
from neefeel import llm
from neefeel.cofounder import AICofounder
from neefeel.models import StructuredTask, Department
from neefeel.orchestration.task_graph import TaskGraph
from helpers import mk

def run(c): return asyncio.run(c)

PLAN = {"founder_prompt": "x", "summary": "s", "tasks": [
    {"task_id": "T1", "department": "Product", "title": "PRD", "instruction": "Write the PRD."},
    {"task_id": "T2", "department": "Customer Success", "title": "Onboarding", "instruction": "Design onboarding.", "depends_on": ["T1"]},
    {"task_id": "T3", "department": "Finance", "title": "Pricing", "instruction": "Model pricing."},
]}
MORE = {"founder_prompt": "x", "summary": "more", "tasks": [
    {"task_id": "T4", "department": "Sales", "title": "Outbound", "instruction": "Draft an outbound script.", "depends_on": ["T2"]},
    {"task_id": "T5", "department": "Operations", "title": "SOP", "instruction": "Draft an SOP."},
]}
# a model that ignores the numbering rule and restarts at T1: new tasks are still given fresh ids
RESTARTED = {"founder_prompt": "x", "summary": "more", "tasks": [
    {"task_id": "T1", "department": "Sales", "title": "Outbound", "instruction": "Draft an outbound script."},
    {"task_id": "T2", "department": "Operations", "title": "SOP", "instruction": "Draft an SOP.", "depends_on": ["T1"]},
]}


class World:
    """Stub model: counts calls per office; named offices can be told to fail."""
    def __init__(self, monkeypatch):
        self.calls, self.fail, self.prompts, self.plan = {}, set(), [], PLAN
        async def ask(mc, *, name, system_message, prompt, **kw):
            self.prompts.append((name, prompt))
            self.calls[name] = self.calls.get(name, 0) + 1
            if name in self.fail:
                raise RuntimeError("Request timed out.")
            if name == "intent_decomposer":
                return json.dumps(self.plan)
            if name == "cofounder_dialogue":
                return json.dumps(self.dialogue)
            return "Deliverable text.\nRisks: None"
        self.dialogue = {"intent": "conversational_inquiry", "reply": "ok"}
        monkeypatch.setattr(llm, "ask", ask)


def make(tmp, founder="ada"):
    return AICofounder(api_key="k", base_url="http://x", data_dir=str(tmp), founder_id=founder)


def statuses(c): return {t.task_id: t.status.value for t in c._active_graph.tasks}


def test_retry_reruns_only_the_failed_task_and_unblocks_dependents(tmp_path, monkeypatch):
    w = World(monkeypatch); w.fail = {"productexecutive"}
    c = make(tmp_path)
    run(c.execute(run(c.decompose("go"))))
    assert statuses(c) == {"T1": "failed", "T2": "blocked_on_dependency", "T3": "completed"}
    st = c.work_status()
    assert [f["task_id"] for f in st["failed"]] == ["T1"] and "timed out" in st["failed"][0]["error"] and st["can_continue"]
    w.fail = set()
    before = dict(w.calls)
    run(c.retry_failed(["T1"]))
    assert statuses(c) == {"T1": "completed", "T2": "completed", "T3": "completed"}
    assert w.calls["productexecutive"] == before["productexecutive"] + 1      # only the failed one re-ran
    assert w.calls["financeexecutive"] == before["financeexecutive"]          # finished work untouched
    assert c.work_status()["unfinished"] is False


def test_progress_is_saved_task_by_task_and_work_continues_after_a_restart(tmp_path, monkeypatch):
    w = World(monkeypatch)
    c = make(tmp_path)
    plan = run(c.decompose("go"))
    seen = {}
    real = c._executives[Department.CUSTOMER_SUCCESS].handle
    async def crash(task, ctx):
        row = c.state.latest_run("ada")          # what is on disk at the moment T2 starts
        seen["saved"] = dict(row["statuses"])
        raise asyncio.CancelledError()           # the process "dies" here
    c._executives[Department.CUSTOMER_SUCCESS].handle = crash
    with pytest.raises(BaseException):
        run(c._run_pipeline(plan))
    assert seen["saved"]["T1"] == "completed"    # T1 was already safe on disk before T2 started
    # ---- new process: same disk ----
    c2 = make(tmp_path)
    assert c2.load_run() is not None
    st = c2.work_status()
    assert st["unfinished"] and st["can_continue"] and st["done"] >= 1
    calls_before = dict(w.calls)
    run(c2.continue_work())
    assert all(v == "completed" for v in statuses(c2).values())
    assert w.calls["productexecutive"] == calls_before["productexecutive"]    # T1 was not redone


def test_rejected_tasks_are_not_retried_automatically(tmp_path, monkeypatch):
    World(monkeypatch)
    c = make(tmp_path)
    run(c.execute(run(c.decompose("go"))))
    run(c._require_engine().reject("T3", "no"))
    assert c.work_status()["failed"][0]["rejected"] is True and c.work_status()["can_continue"] is False
    run(c.continue_work())
    assert statuses(c)["T3"] == "failed"
    run(c.retry_failed(["T3"]))                   # an explicit retry is allowed
    assert statuses(c)["T3"] == "completed"


def test_continuing_adds_to_the_same_plan_without_redoing_finished_work(tmp_path, monkeypatch):
    w = World(monkeypatch)
    c = make(tmp_path)
    run(c.execute(run(c.decompose("go"))))
    before = dict(w.calls)
    w.plan = MORE
    more = run(c.decompose("add sales and ops", continuing=True))
    assert [t.task_id for t in more.tasks] == ["T4", "T5"]                    # renumbered after T1-T3
    assert more.tasks[0].depends_on == ["T2"]                                 # existing dependency kept
    existing_txt = [p for n, p in w.prompts if n == "intent_decomposer"][-1]
    assert "=== Existing Work ===" in existing_txt and "T1 [product] PRD: completed" in existing_txt
    w.plan = RESTARTED
    renum = run(c.decompose("again", continuing=True))
    assert [t.task_id for t in renum.tasks] == ["T4", "T5"] and renum.tasks[1].depends_on == ["T4"]
    run(c.add_work(more))
    assert len(c._active_graph.tasks) == 5 and all(v == "completed" for v in statuses(c).values())
    for office in ("productexecutive", "customer_successexecutive", "financeexecutive"):
        assert w.calls.get(office, 0) == before.get(office, 0)                # nothing finished was repeated
    c2 = make(tmp_path); c2.load_run()                                        # and it is saved as one run
    assert len(c2._active_graph.tasks) == 5


def test_restart_session_clears_the_slate_but_keeps_company_memory(tmp_path, monkeypatch):
    World(monkeypatch)
    c = make(tmp_path)
    run(c.update_profile({"market": "design agencies"}))
    run(c.record_decision("Use Paystack"))
    run(c.chat("hello"))
    run(c.execute(run(c.decompose("go"))))
    c.restart_session()
    assert c._active_graph is None and c.work_status() is None
    c2 = make(tmp_path)
    assert c2.load_run() is None and c2.open_work() == []                     # nothing old comes back
    assert [t["content"] for t in c2.state.recent_turns("ada", since=c2.session_start())
            if t["role"] == "founder"] == []                                  # old chat is not reloaded
    assert c2.profile()["market"] == "design agencies" and c2.decisions()[0]["text"] == "Use Paystack"
    assert len(c2.state.list_runs("ada")) == 1                                # the old run is still saved


def test_status_lines_say_what_is_happening(tmp_path, monkeypatch):
    w = World(monkeypatch)
    c = make(tmp_path)
    w.dialogue = {"intent": "ready_for_execution", "reply": "Go.", "execution_brief": "b", "work_relation": "new"}
    assert run(c.chat("build it")).status_line == ""                          # first request: nothing to announce
    run(c.execute(run(c.decompose("go"))))
    w.dialogue = {"intent": "ready_for_execution", "reply": "Go.", "execution_brief": "b", "work_relation": "continues"}
    assert "Continuing your current work (3 of 3" in run(c.chat("add sales")).status_line
    w.dialogue = {"intent": "ready_for_execution", "reply": "Go.", "execution_brief": "b", "work_relation": "new"}
    assert "new work" in run(c.chat("totally different")).status_line
    w.dialogue = {"intent": "resume_work", "reply": "ok"}
    assert "no unfinished work" in run(c.chat("continue")).status_line
    w.dialogue = {"intent": "restart_session", "reply": "ok"}
    assert "fresh session" in run(c.chat("restart the entire session")).status_line
    prompt = [p for n, p in w.prompts if n == "cofounder_dialogue"][-1]
    assert "=== Active Work ===" in prompt


def test_graph_add_tasks_is_all_or_nothing():
    g = TaskGraph([mk("T1")])
    with pytest.raises(ValueError):
        g.add_tasks([mk("T1")])
    with pytest.raises(Exception):
        g.add_tasks([mk("T2", deps=["T3"]), mk("T3", deps=["T2"])])
    assert [t.task_id for t in g.tasks] == ["T1"]
    g.add_tasks([mk("T2", deps=["T1"])])
    assert [t.task_id for t in g.tasks] == ["T1", "T2"]
