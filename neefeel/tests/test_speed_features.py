import asyncio, json, os
from neefeel import llm, model_registry as reg
from neefeel.builder.code_builder import CodeBuilderEngine
from neefeel.cofounder import DECOMPOSITION_SYSTEM_PROMPT
from neefeel.executives import base
from neefeel.executives.engineering import EngineeringExecutive
from neefeel.models import Department as D
from helpers import mk
from test_site_builder import PLAN, router


def test_executive_prompt_is_concise_by_default_and_full_on_request(monkeypatch):
    monkeypatch.delenv("NEEFEEL_DETAIL", raising=False)
    assert "Be concise" in base.detail_rules()
    monkeypatch.setenv("NEEFEEL_DETAIL", "full")
    assert base.detail_rules() == ""
    seen = {}

    async def fake(mc, *, system_message, **kw):
        seen["s"] = system_message
        return "ok\nRisks: None"
    monkeypatch.setattr(llm, "ask", fake)
    monkeypatch.delenv("NEEFEEL_DETAIL")
    asyncio.run(_handle(fake))
    assert "Be concise" in seen["s"] and "Risks:" in seen["s"]


def _handle(fake, tmp="/tmp/neefeel_t"):
    ex = base.BaseExecutive(object(), tmp)
    ex.department = D.PRODUCT
    return ex.handle(mk("T1"), {"run_id": "r"})


def test_output_budget_is_smaller_when_concise(monkeypatch):
    monkeypatch.delenv("NEELFEEL_MAX_TOKENS", raising=False)
    monkeypatch.delenv("NEEFEEL_DETAIL", raising=False)
    r = reg.ModelRouter(api_key="k")
    assert r.client("FINANCE")._inner._create_args["max_tokens"] == 4000
    monkeypatch.setenv("NEEFEEL_DETAIL", "full")
    assert reg.ModelRouter(api_key="k").client("FINANCE")._inner._create_args["max_tokens"] == 8000


def test_decomposer_is_told_to_keep_plans_small():
    assert "SMALLEST plan" in DECOMPOSITION_SYSTEM_PROMPT and "1-6 tasks" in DECOMPOSITION_SYSTEM_PROMPT


def test_home_page_is_generated_first_and_alone_then_pages_are_announced_as_they_finish(monkeypatch):
    order, events = [], []

    async def fake(mc, *, name, prompt="", **kw):
        if name == "site_planner":
            return json.dumps(PLAN)
        path = prompt.split("path: ")[1].split("\n")[0]
        order.append(("start", path))
        await asyncio.sleep(0.05 if path == "index.html" else 0.01)
        order.append(("end", path))
        return await router()(mc, name=name, prompt=prompt)
    monkeypatch.setattr(llm, "ask", fake)
    eng = CodeBuilderEngine(object())
    eng.hook = lambda event, **d: events.append((event, d))
    asyncio.run(eng.generate("spec"))
    assert order[0] == ("start", "index.html") and order[1] == ("end", "index.html")   # nothing else started before home finished
    kinds = [e for e, _ in events]
    assert kinds[0] == "plan" and kinds.count("page") == 4
    plan_files = events[0][1]["files"]
    assert "Building" in plan_files["pricing.html"] and "assets/app.js" in plan_files and "index.html" not in plan_files
    assert [len(d["done"]) for e, d in events if e == "page"] == [1, 2, 3, 4]
    assert events[-1][1]["total"] == 4


def test_live_files_land_in_the_final_project_folder_and_progress_clears(tmp_path, monkeypatch):
    seen = {}

    async def fake(mc, *, name, prompt="", **kw):
        if name == "engineeringexecutive":
            return "Architecture.\nRisks: None"
        if name == "site_page" and "path: about.html" in prompt:
            ex_ = seen["ex"]
            prog = ex_.build_progress
            seen["mid"] = dict(prog)
            seen["mid_files"] = sorted(os.listdir(prog["project_dir"]))
        return await router()(mc, name=name, prompt=prompt)
    monkeypatch.setattr(llm, "ask", fake)
    ex = EngineeringExecutive(object(), str(tmp_path))
    seen["ex"] = ex
    res = asyncio.run(ex.handle(mk("T3", D.ENGINEERING, should_build=True), {"run_id": "r1"}))
    assert seen["mid"]["stage"] == "building" and seen["mid"]["total"] == 4
    assert "index.html" in seen["mid_files"] and "pricing.html" in seen["mid_files"]    # visible mid-build
    assert os.path.realpath(seen["mid"]["project_dir"]) == os.path.realpath(res.data["preview"]["project_dir"])
    assert ex.build_progress is None
    assert "Building" not in open(os.path.join(res.data["preview"]["project_dir"], "about.html")).read()


def test_default_first_build_is_five_pages_but_edits_may_grow_the_site(monkeypatch):
    monkeypatch.delenv("NEELFEEL_MAX_PAGES", raising=False)
    e = CodeBuilderEngine(object())
    assert e.max_pages == 5 and e.max_site_pages == 10 and e.concurrency == 4
