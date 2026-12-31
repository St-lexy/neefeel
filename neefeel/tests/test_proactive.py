import asyncio, json, time
from neefeel import llm
from neefeel.cofounder import AICofounder
from neefeel.proactive import deterministic_brief
from neefeel.state.store import CompanyStateStore

DAY = 86400


def run(c): return asyncio.run(c)


def seeded(tmp_path):
    s = CompanyStateStore(tmp_path / "p.db")
    s.add_turn("a", "founder", "hi")
    s.set_profile("a", "market", "design agencies")
    s.upsert_goal("a", "10 pilots", target="10", due="Q1")
    s.save_run("a", "r1", "p", {"tasks": [{"task_id": "T1", "title": "Terms"}, {"task_id": "T2", "title": "Pricing"},
               {"task_id": "T3", "title": "Deploy"}]}, {}, {"T1": "blocked_on_hitl", "T2": "blocked_on_dependency", "T3": "failed"})
    return s


def test_empty_company_has_no_brief(tmp_path):
    assert deterministic_brief(CompanyStateStore(tmp_path / "e.db"), "x").empty


def test_facts_ordered_and_complete(tmp_path):
    b = deterministic_brief(seeded(tmp_path), "a")
    kinds = [i.kind for i in b.items]
    assert kinds[:3] == ["approval", "failed", "blocked"]
    assert "goal" in kinds and "gap" in kinds
    assert b.items[0].text.startswith("T1 Terms") and "2 thing(s)" in b.headline


def test_stale_detection_and_isolation(tmp_path):
    s = seeded(tmp_path)
    b = deterministic_brief(s, "a", now=time.time() + 5 * DAY)
    assert any(i.kind == "stale" and "5 days" in i.text for i in b.items)
    assert deterministic_brief(s, "someone-else").empty


def test_morning_brief_uses_model_and_falls_back(tmp_path, monkeypatch):
    c = AICofounder(api_key="k", base_url="http://localhost:1", data_dir=str(tmp_path), founder_id="a")
    c.state.add_turn("a", "founder", "hi"); c.state.save_run("a", "r1", "p", {"tasks": [{"task_id": "T1", "title": "Terms"}]}, {}, {"T1": "blocked_on_hitl"})

    async def ok(mc, *, name, **kw):
        assert name == "proactive_brief"
        return json.dumps({"headline": "Approve Terms first.", "suggestions": ["Ask Legal for a checklist", "b", "c", "dropped"]})
    monkeypatch.setattr(llm, "ask", ok)
    b = run(c.morning_brief())
    assert b.headline == "Approve Terms first." and len(b.suggestions) == 3

    async def boom(mc, **kw): raise RuntimeError("down")
    monkeypatch.setattr(llm, "ask", boom)
    b2 = run(c.morning_brief())
    assert not b2.empty and b2.items[0].kind == "approval" and b2.suggestions == []


# ---- fuller briefing: completed since last visit, office lines, risks, opportunities ----------------
from neefeel.proactive import ago, completed_since, department_lines, latest_risks


def with_run(tmp_path, now):
    s = CompanyStateStore(tmp_path / "b.db")
    s.add_turn("a", "founder", "hi")
    plan = {"tasks": [{"task_id": "T1", "department": "finance", "title": "Pricing model"},
                      {"task_id": "T2", "department": "legal", "title": "Compliance checklist"},
                      {"task_id": "T3", "department": "growth", "title": "Launch plan"},
                      {"task_id": "T4", "department": "ceo", "title": "Priorities"}]}
    res = {"T1": {"status": "completed", "department": "finance", "output": "# Pricing\nThree tiers from $20.\n\nRisks: x",
                  "risks": ["Paystack fees cut margin 8%"], "data": {"completed_at": now - 3600}},
           "T2": {"status": "blocked_on_hitl", "department": "legal", "output": "draft", "risks": ["Gated by HITL policy before execution", "Binding ToS clause"], "data": {}},
           "T3": {"status": "completed", "department": "growth", "output": "Old plan.", "risks": [], "data": {"completed_at": now - 9 * 86400}},
           "T4": {"status": "failed", "department": "ceo", "output": "Rejected", "risks": ["Rejected by founder"], "data": {}}}
    s.save_run("a", "r1", "p", plan, {"results": res, "held": ["T2"], "approved": []},
               {"T1": "completed", "T2": "blocked_on_hitl", "T3": "completed", "T4": "failed"})
    return s


def test_completed_since_uses_visit_time(tmp_path):
    now = time.time(); s = with_run(tmp_path, now)
    assert completed_since(s, "a", None) == []                                   # first visit: nothing to compare
    done = completed_since(s, "a", now - 86400, now)
    assert len(done) == 1 and done[0].text.startswith("Finance: Pricing model — Three tiers from $20.") and "1h ago" in done[0].text
    assert len(completed_since(s, "a", now - 30 * 86400, now)) == 2               # older visit: both completed tasks
    assert completed_since(s, "other", now - 30 * 86400, now) == []


def test_office_lines_and_risks(tmp_path):
    s = with_run(tmp_path, time.time())
    lines = department_lines(s, "a")
    assert lines[0].startswith("Finance — Pricing model: done · Three tiers")
    assert "Legal — Compliance checklist: waiting for your approval" in lines
    assert "CEO — Priorities: failed or rejected" in lines and "Marketing — Launch plan: done" in lines[2]
    assert latest_risks(s, "a") == ["Paystack fees cut margin 8%", "Binding ToS clause"]   # no HITL placeholder, no failed-task risk


def test_brief_has_all_sections_and_headline(tmp_path):
    now = time.time(); s = with_run(tmp_path, now)
    b = deterministic_brief(s, "a", since=now - 86400)
    assert b.items[0].kind == "approval" and len(b.completed) == 1 and b.risks and b.departments
    assert "need you" in b.headline
    assert ago(now - 7200, now) == "2h ago" and ago(now - 10, now) == "just now"


def test_mark_seen_and_full_morning_brief(tmp_path, monkeypatch):
    c = AICofounder(api_key="k", base_url="http://localhost:1", data_dir=str(tmp_path), founder_id="a")
    assert c.mark_seen() is None                          # first ever visit
    t1 = c.mark_seen()
    assert t1 is not None and c.mark_seen() >= t1         # later visits get the previous time
    now = time.time(); c.state.add_turn("a", "founder", "hi")
    c.state.save_run("a", "r1", "p", {"tasks": [{"task_id": "T1", "department": "finance", "title": "Pricing"}]},
                     {"results": {"T1": {"status": "completed", "department": "finance", "output": "Tiers.", "risks": [], "data": {"completed_at": now}}}},
                     {"T1": "completed"})
    prompts = []
    async def ok(mc, *, name, prompt="", **kw):
        prompts.append(prompt)
        return json.dumps({"headline": "Pricing is done.", "opportunities": ["Pilot agencies may pay annually", "b", "c", "x"],
                           "suggestions": ["Ask Sales for an outreach draft"]})
    monkeypatch.setattr(llm, "ask", ok)
    b = run(c.morning_brief(since=now - 100))
    assert b.headline == "Pricing is done." and len(b.opportunities) == 3 and b.suggestions == ["Ask Sales for an outreach draft"]
    assert "completed_since_last_visit" in prompts[0] and "Finance: Pricing" in prompts[0]
