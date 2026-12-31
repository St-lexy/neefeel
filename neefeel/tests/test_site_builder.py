import asyncio, json, os
import pytest
from neefeel import llm
from neefeel.builder import site as S
from neefeel.builder.code_builder import CodeBuilderEngine, parse_page_reply
from neefeel.builder.preview import write_project_and_preview
from neefeel.dashboard.preview_embed import list_pages, sandboxed_preview_html
from neefeel.executives.engineering import EngineeringExecutive
from neefeel.models import Department as D
from helpers import mk

PLAN = {"project": "Shop", "site_name": "Shop", "summary": "s", "pages": [
    {"path": "index.html", "title": "Home", "purpose": "p"}, {"path": "Pricing", "title": "Pricing"},
    {"path": "app/dash", "title": "Dash"}, {"path": "about.html", "title": "About"}]}


def page(body="<p>x</p>"):
    return ('<!DOCTYPE html><html><head><link rel="stylesheet" href="assets/styles.css"></head><body>' + body +
            '<script src="assets/app.js"></script></body></html>')


def router(plan=PLAN, fail=(), extra=None, record=None):
    async def fake(mc, *, name, prompt="", **kw):
        if record is not None: record.append((name, prompt))
        if name == "site_planner": return json.dumps(plan)
        path = prompt.split("path: ")[1].split("\n")[0]
        if path in fail: raise RuntimeError("boom")
        body = (extra or {}).get(path, f"<h1>{path}</h1>")
        return f"=== FILE: {path} ===\n{page(body)}\n=== END FILE ==="
    return fake


def build(monkeypatch, **kw):
    monkeypatch.setattr(llm, "ask", router(**kw))
    return asyncio.run(CodeBuilderEngine(object()).generate("spec"))


def test_plan_is_normalised_and_capped():
    p = S.normalize_plan(S.SitePlan.model_validate(PLAN), max_pages=3)
    assert [x.path for x in p.pages] == ["index.html", "pricing.html", "app-dash.html"]
    p2 = S.normalize_plan(S.SitePlan.model_validate({"pages": [{"path": "about", "title": "A"}], "primary": "red"}))
    assert p2.pages[0].path == "index.html" and p2.primary == "#2563eb"       # index added, bad colour -> default


def test_full_site_is_built_with_shared_assets(monkeypatch):
    proj = build(monkeypatch)
    paths = [f.path for f in proj.files]
    assert proj.mode == "site" and paths[0] == "index.html"
    assert {"pricing.html", "app-dash.html", "about.html", "assets/app.js", "assets/styles.css"} <= set(paths)
    app = next(f for f in proj.files if f.path == "assets/app.js").content
    assert '"app-dash.html"' in app and "window.Neefeel" in app             # nav knows every page


def test_every_page_prompt_has_sitemap_api_and_spec(monkeypatch):
    rec = []
    build(monkeypatch, record=rec)
    prompts = [p for n, p in rec if n == "site_page"]
    assert len(prompts) == 4
    for p in prompts:
        assert "SITE MAP" in p and "pricing.html" in p and "Neefeel.Store.seed" in p and "=== SPEC" in p and "spec" in p


def test_failed_page_gets_placeholder_but_home_failure_fails_build(monkeypatch):
    proj = build(monkeypatch, fail=("about.html",))
    about = next(f for f in proj.files if f.path == "about.html").content
    assert "Not generated" in about and any("about.html could not be generated" in n for n in proj.notes)
    monkeypatch.setattr(llm, "ask", router(fail=("index.html",)))
    with pytest.raises(ValueError, match="home page"):
        asyncio.run(CodeBuilderEngine(object()).generate("spec"))


def test_dangling_links_are_generated_or_repaired(monkeypatch):
    extra = {"index.html": '<a href="blog.html">Blog</a><a href="a.html">A</a><a href="b.html">B</a><a href="c.html">C</a>'}
    proj = build(monkeypatch, extra=extra)
    paths = {f.path for f in proj.files}
    assert {"blog.html", "a.html"} <= paths                                    # first two extras are built on demand
    idx = next(f for f in proj.files if f.path == "index.html").content
    assert 'href="b.html"' not in idx and 'href="c.html"' not in idx           # the rest point at the home page
    assert any("do not exist" in n for n in proj.notes)
    assert S.dangling_links({f.path: f.content for f in proj.files}, [p for p in paths if p.endswith(".html")]) == {}


def test_page_reply_parsing():
    ok = f"=== FILE: a.html ===\n{page()}\n=== END FILE ===\n=== FILE: assets/a.js ===\nvar x=1;\n=== END FILE ==="
    assert set(parse_page_reply(ok, "a.html")) == {"a.html", "assets/a.js"}
    assert "a.html" in parse_page_reply("```html\n" + page() + "\n```", "a.html")
    with pytest.raises(ValueError, match="truncated"):
        parse_page_reply("=== FILE: a.html ===\n<html><body>cut off", "a.html")
    with pytest.raises(ValueError):
        parse_page_reply("=== FILE: other.html ===\n" + page() + "\n=== END FILE ===", "a.html")
    evil = f"=== FILE: a.html ===\n{page()}\n=== END FILE ===\n=== FILE: ../../x.js ===\nz\n=== END FILE ==="
    assert set(parse_page_reply(evil, "a.html")) == {"a.html"}                  # only a.html and assets/<name>.js survive


def test_missing_runtime_links_are_added(monkeypatch):
    bare = '<!DOCTYPE html><html><head></head><body><h1>hi</h1></body></html>'
    async def fake(mc, *, name, prompt="", **kw):
        if name == "site_planner": return json.dumps({"pages": [{"path": "index.html", "title": "H"}]})
        return f"=== FILE: index.html ===\n{bare}\n=== END FILE ==="
    monkeypatch.setattr(llm, "ask", fake)
    idx = next(f for f in asyncio.run(CodeBuilderEngine(object()).generate("s")).files if f.path == "index.html").content
    assert "assets/app.js" in idx and "assets/styles.css" in idx


def test_site_written_and_preview_lists_all_pages(monkeypatch, tmp_path):
    proj = build(monkeypatch)
    info = write_project_and_preview(proj, str(tmp_path))
    assert list_pages(info.project_dir)[0] == "index.html" and len(list_pages(info.project_dir)) == 4
    html = sandboxed_preview_html(info.project_dir)
    assert "allow-same-origin" not in html and html.count("<iframe") == 1 and "about.html" in html


def test_engineering_passes_upstream_and_company_to_the_builder(tmp_path, monkeypatch):
    rec = []
    async def fake(mc, *, name, prompt="", **kw):
        rec.append((name, prompt))
        if name == "engineeringexecutive": return "Architecture.\nRisks: None"
        return await router()(mc, name=name, prompt=prompt)
    monkeypatch.setattr(llm, "ask", fake)
    ex = EngineeringExecutive(object(), str(tmp_path))
    res = asyncio.run(ex.handle(mk("T3", D.ENGINEERING, should_build=True),
                                {"run_id": "r1", "task": {"T1": "PRD: invoices and retainers"}, "company": "Founder decisions: use Paystack"}))
    planner_prompt = next(p for n, p in rec if n == "site_planner")
    assert "PRD: invoices and retainers" in planner_prompt and "use Paystack" in planner_prompt
    assert res.data["preview"]["mode"] == "site" and "pricing.html" in res.data["preview"]["pages"]
