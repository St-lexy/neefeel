import asyncio, json, os
from pathlib import Path
import pytest
from neefeel import llm
from neefeel.builder import site as S
from neefeel.builder.code_builder import CodeBuilderEngine
from neefeel.builder.preview import write_project_and_preview
from neefeel.builder.site_edit import edit_site, list_snapshots, load_plan, revert_last_edit
from neefeel.cofounder import AICofounder
from neefeel.models import CofounderDialogueResponse, Department as D

PLAN = {"project": "Shop", "site_name": "Shop", "summary": "s", "pages": [
    {"path": "index.html", "title": "Home"}, {"path": "pricing.html", "title": "Pricing"}, {"path": "about.html", "title": "About"}]}


def page(body):
    return ('<!DOCTYPE html><html><head><link rel="stylesheet" href="assets/styles.css"></head><body><main class="container section">'
            + body + '</main><script src="assets/app.js"></script></body></html>')


BODIES = {"index.html": '<h1 id="h">Welcome to the Shop</h1><a href="pricing.html">Pricing</a>',
          "pricing.html": '<h1 id="t">Simple pricing that scales with your whole team</h1><p>Plans from $20.</p><button id="b">Buy</button>' + "".join(f'<p class="row-{i}">Feature line {i}: invoices, retainers, reminders and reports for agencies.</p>' for i in range(14)),
          "about.html": '<h1>About us</h1><p>We started in 2024 and we care about invoices.</p>'}


def run(c): return asyncio.run(c)


def build_site(tmp_path, monkeypatch):
    async def fake(mc, *, name, prompt="", **kw):
        if name == "site_planner": return json.dumps(PLAN)
        path = prompt.split("path: ")[1].split("\n")[0]
        return f"=== FILE: {path} ===\n{page(BODIES[path])}\n=== END FILE ==="
    monkeypatch.setattr(llm, "ask", fake)
    eng = CodeBuilderEngine(object())
    info = write_project_and_preview(run(eng.generate("spec")), str(tmp_path))
    return eng, Path(info.project_dir)


def snapshot_files(root: Path):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".history" not in p.parts}


def edit_router(decision, page_reply=None, log=None):
    async def fake(mc, *, name, prompt="", **kw):
        if log is not None: log.append(name)
        if name == "site_edit_planner": return json.dumps(decision)
        if name == "site_page_edit":
            path = prompt.split("=== FILE TO EDIT: ")[1].split(" ===")[0]
            cur = prompt.split(f"=== FILE TO EDIT: {path} ===\n")[1].split("\n=== PAGE SCRIPT")[0].rstrip("\n")
            new = page_reply(path, cur) if page_reply else cur.replace("Simple pricing that scales with your whole team", "Simple pricing")
            return f"=== FILE: {path} ===\n{new}\n=== END FILE ==="
        if name == "site_page":
            path = prompt.split("path: ")[1].split("\n")[0]
            return f"=== FILE: {path} ===\n{page('<h1>New: ' + path + '</h1>')}\n=== END FILE ==="
        raise AssertionError(name)
    return fake


def test_editing_one_page_leaves_every_other_file_untouched(tmp_path, monkeypatch):
    eng, root = build_site(tmp_path, monkeypatch)
    before, calls = snapshot_files(root), []
    monkeypatch.setattr(llm, "ask", edit_router({"edit_pages": ["pricing.html"], "summary": "Shortened the pricing headline"}, log=calls))
    out = run(edit_site(eng, str(root), "make the pricing headline shorter"))
    after = snapshot_files(root)
    assert out.changed and out.edited == ["pricing.html"] and out.added == []
    assert calls == ["site_edit_planner", "site_page_edit"]                      # ONE page sent to the model, none rebuilt
    assert b"Simple pricing</h1>" in after["pricing.html"] and b"your whole team" not in after["pricing.html"]
    assert b"Plans from $20." in after["pricing.html"] and b'id="b"' in after["pricing.html"]     # everything else on the page survived
    for f in before:
        if f != "pricing.html":
            assert after[f] == before[f], f"{f} changed"                          # byte-for-byte identical (incl. shared assets)
    assert len(list_snapshots(str(root))) == 1


def test_undo_restores_the_previous_page(tmp_path, monkeypatch):
    eng, root = build_site(tmp_path, monkeypatch)
    before = snapshot_files(root)
    monkeypatch.setattr(llm, "ask", edit_router({"edit_pages": ["pricing.html"], "summary": "x"}))
    run(edit_site(eng, str(root), "shorter"))
    assert snapshot_files(root) != before
    assert revert_last_edit(str(root)).changed
    assert snapshot_files(root) == before and list_snapshots(str(root)) == [] and revert_last_edit(str(root)) is None


def test_destructive_rewrite_is_refused_and_old_page_kept(tmp_path, monkeypatch):
    eng, root = build_site(tmp_path, monkeypatch)
    before = snapshot_files(root)
    gutted = lambda path, cur: page("<h1>x</h1>")                                   # model dropped most of the page
    monkeypatch.setattr(llm, "ask", edit_router({"edit_pages": ["pricing.html"], "summary": "s"}, page_reply=gutted))
    out = run(edit_site(eng, str(root), "shorter"))
    assert not out.changed and out.edited == [] and any("pricing.html was NOT changed" in n for n in out.notes)
    assert snapshot_files(root) == before and list_snapshots(str(root)) == []        # nothing written, no snapshot


def test_unknown_page_and_no_change_are_reported(tmp_path, monkeypatch):
    eng, root = build_site(tmp_path, monkeypatch)
    before = snapshot_files(root)
    monkeypatch.setattr(llm, "ask", edit_router({"edit_pages": ["ghost.html"], "summary": "?"}))
    out = run(edit_site(eng, str(root), "change"))
    assert not out.changed and any("ghost.html" in n and "ignored" in n for n in out.notes) and "Nothing was changed." in out.notes
    assert snapshot_files(root) == before


def test_new_page_is_added_to_menu_without_touching_other_pages(tmp_path, monkeypatch):
    eng, root = build_site(tmp_path, monkeypatch)
    before = snapshot_files(root)
    dec = {"new_pages": [{"path": "faq.html", "title": "FAQ", "purpose": "Answers"}], "summary": "Added an FAQ page"}
    monkeypatch.setattr(llm, "ask", edit_router(dec))
    out = run(edit_site(eng, str(root), "add an FAQ page"))
    after = snapshot_files(root)
    assert out.added == ["faq.html"] and b"New: faq.html" in after["faq.html"]
    assert b'"faq.html"' in after["assets/app.js"]                                   # menu knows the new page
    for f in ("index.html", "pricing.html", "about.html", "assets/styles.css"):
        assert after[f] == before[f]
    revert_last_edit(str(root))
    assert not (root / "faq.html").exists() and snapshot_files(root) == before        # undo removes the added page too


def test_theme_and_menu_changes_need_no_page_rewrite(tmp_path, monkeypatch):
    eng, root = build_site(tmp_path, monkeypatch)
    before, calls = snapshot_files(root), []
    dec = {"theme": {"primary": "#ff0000", "dark": True}, "retitle": {"pricing.html": "Plans"}, "hide_from_nav": ["about.html"], "summary": "Red dark theme"}
    monkeypatch.setattr(llm, "ask", edit_router(dec, log=calls))
    out = run(edit_site(eng, str(root), "make it red and dark, call pricing 'Plans', hide About"))
    after = snapshot_files(root)
    assert calls == ["site_edit_planner"] and out.changed                             # zero page generations
    assert b"--primary:#ff0000" in after["assets/styles.css"] and b'"title": "Plans"' in after["assets/app.js"]
    assert b'{"path": "about.html", "title": "About", "in_nav": false}' in after["assets/app.js"]
    for f in ("index.html", "pricing.html", "about.html"):
        assert after[f] == before[f]


def test_sites_without_a_saved_plan_can_still_be_edited(tmp_path, monkeypatch):
    eng, root = build_site(tmp_path, monkeypatch)
    (root / S.PLAN_FILE).unlink()                                                   # a site built by an older version
    plan = load_plan(root)
    assert plan.site_name == "Shop" and {p.path for p in plan.pages} == {"index.html", "pricing.html", "about.html"}
    monkeypatch.setattr(llm, "ask", edit_router({"edit_pages": ["pricing.html"], "summary": "s"}))
    assert run(edit_site(eng, str(root), "shorter")).edited == ["pricing.html"]


def test_edit_cannot_write_other_files_or_escape(tmp_path, monkeypatch):
    eng, root = build_site(tmp_path, monkeypatch)
    before = snapshot_files(root)
    async def fake(mc, *, name, prompt="", **kw):
        if name == "site_edit_planner": return json.dumps({"edit_pages": ["pricing.html"], "summary": "s"})
        cur = prompt.split("=== FILE TO EDIT: pricing.html ===\n")[1].split("\n=== PAGE SCRIPT")[0].rstrip("\n").replace("$20", "$25")
        return (f"=== FILE: pricing.html ===\n{cur}\n=== END FILE ===\n=== FILE: about.html ===\n{page('HIJACK')}\n=== END FILE ===\n"
                "=== FILE: assets/app.js ===\nalert(1)\n=== END FILE ===\n=== FILE: ../../evil.js ===\nx\n=== END FILE ===")
    monkeypatch.setattr(llm, "ask", fake)
    run(edit_site(eng, str(root), "price"))
    after = snapshot_files(root)
    assert b"$25" in after["pricing.html"]
    assert after["about.html"] == before["about.html"] and after["assets/app.js"] == before["assets/app.js"]
    assert not (tmp_path.parent / "evil.js").exists()


# ---- through the co-founder: routing, persistence, undo ---------------------------------------------------
def make(tmp_path):
    return AICofounder(api_key="k", base_url="http://localhost:1", data_dir=str(tmp_path / "d"), founder_id="a")


def built_cofounder(tmp_path, monkeypatch, log):
    c = make(tmp_path)
    plan = {"founder_prompt": "x", "summary": "s", "tasks": [
        {"task_id": "T1", "department": "engineering", "title": "Build the website", "instruction": "Build the site", "should_build": True}]}
    async def fake(mc, *, name, prompt="", **kw):
        log.append(name)
        if name == "intent_decomposer": return json.dumps(plan)
        if name == "engineeringexecutive": return "Architecture.\nRisks: None"
        if name == "site_planner": return json.dumps(PLAN)
        if name == "site_page":
            p = prompt.split("path: ")[1].split("\n")[0]
            return f"=== FILE: {p} ===\n{page(BODIES[p])}\n=== END FILE ==="
        return await edit_router({"edit_pages": ["pricing.html"], "summary": "Shortened the pricing headline"})(mc, name=name, prompt=prompt)
    monkeypatch.setattr(llm, "ask", fake)
    p = run(c.decompose("build"))
    run(c.execute(p))
    return c


def test_cofounder_edit_is_targeted_persisted_and_undoable(tmp_path, monkeypatch):
    log = []
    c = built_cofounder(tmp_path, monkeypatch, log)
    info = c.website_info()
    assert info and set(info["pages"]) == {"index.html", "pricing.html", "about.html"} and not info["can_undo"]
    n_builds = log.count("site_page"); root = Path(info["project_dir"]); before = snapshot_files(root)

    out = run(c.edit_website("make the pricing headline shorter"))
    assert out.edited == ["pricing.html"] and log.count("site_page") == n_builds       # no page was regenerated
    assert c.website_info()["can_undo"]
    assert snapshot_files(root)["index.html"] == before["index.html"]
    run_row = c.state.latest_run("a")["results"]["results"]["T1"]["data"]
    assert run_row["edits"][0]["edited"] == ["pricing.html"]                           # persisted with the run
    assert "Website edit: Shortened the pricing headline" in c.session_manager.get_conversation_context()

    c2 = make(tmp_path); c2.load_run()                                                  # after a restart it is still editable
    assert c2.website_info() and c2.website_info()["can_undo"]
    assert c2.undo_website_edit().changed and snapshot_files(root) == before
    assert c2.state.latest_run("a")["results"]["results"]["T1"]["data"]["edits"] == []


def test_edit_without_a_site_is_an_error_not_a_rebuild(tmp_path):
    with pytest.raises(RuntimeError, match="no built website"):
        run(make(tmp_path).edit_website("change"))


def test_dialogue_knows_the_site_and_can_route_edits(tmp_path, monkeypatch):
    log, prompts = [], []
    c = built_cofounder(tmp_path, monkeypatch, log)
    async def fake(mc, *, name, prompt="", **kw):
        prompts.append(prompt)
        return json.dumps({"intent": "edit_website", "reply": "On it.", "edit_request": "Shorten the pricing headline"})
    monkeypatch.setattr(llm, "ask", fake)
    r = run(c.chat("make the pricing headline shorter"))
    assert r.intent == "edit_website" and r.edit_request == "Shorten the pricing headline"
    assert "=== Current Website ===" in prompts[0] and "pricing.html" in prompts[0]
    assert CofounderDialogueResponse(intent="ready_for_execution", reply="x").edit_request == ""
    fresh = make(tmp_path / "other")
    run(fresh.chat("hi"))
    assert "No website has been built yet." in prompts[-1]


def test_dialogue_prompt_forbids_rebuild_for_changes():
    from neefeel.cofounder import DIALOGUE_SYSTEM_PROMPT as P
    assert '"edit_website"' in P and "NEVER use \"ready_for_execution\"" in P and '"edit_request"' in P
