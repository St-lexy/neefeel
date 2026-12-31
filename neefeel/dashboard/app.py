"""
Founder Web Dashboard — Streamlit.
Conversational co-founder loop + 11-office executive pod (CEO, Product, Design, Engineering,
Marketing, Sales, Finance, Operations, Customer Success, Legal, HR) with per-founder
persistent memory (profile, decisions, goals, run history).

Run from the directory that CONTAINS the `neefeel` package folder:
    streamlit run neefeel/dashboard/app.py
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

PROJECT_PARENT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_PARENT) not in sys.path:
    sys.path.insert(0, str(PROJECT_PARENT))

load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / ".env")
load_dotenv()

from neefeel.cofounder import AICofounder
from neefeel.dashboard.graph_render import graph_to_dot
from neefeel.dashboard.preview_embed import sandboxed_preview_html
from neefeel.dashboard.security import load_server_config, model_configured, redact
from neefeel.models import Department
from neefeel.state.store import CompanyStateStore, founder_id_for_name

load_server_config()  # keys / model settings live on the server (env, .env or Streamlit secrets), never in the UI
DATA_DIR = os.environ.get("NEEFEEL_DATA_DIR", "./neefeel_data")

st.set_page_config(page_title="Neefeel — AI Co-founder", layout="wide")

# Streamlit replaced use_container_width=True with width="stretch"; support both.
STRETCH = (
    {"width": "stretch"} if "width" in inspect.signature(st.button).parameters
    else {"use_container_width": True}
)


def show_html(markup: str, height: int) -> None:
    """Render trusted wrapper markup (st.components.v1.html is being removed)."""
    if hasattr(st, "iframe"):
        st.iframe(markup, height=height)
    else:
        st.components.v1.html(markup, height=height + 20, scrolling=True)


@st.cache_resource
def _background_loop() -> asyncio.AbstractEventLoop:
    """ONE long-lived event loop for the whole app. The async HTTP client inside
    the model client binds to the loop it first runs on; creating a new loop per
    call (asyncio.run) breaks it on the second call with 'Event loop is closed'."""
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True, name="neefeel-loop").start()
    return loop


def run_async(coro):
    try:
        return asyncio.run_coroutine_threadsafe(coro, _background_loop()).result()
    except Exception as exc:  # provider errors can echo part of a key; nothing key-shaped may reach the UI
        raise RuntimeError(redact(exc)) from None


# ---- Server configuration check (no key, URL or model is ever shown or editable here) ---------
if not model_configured():
    logging.getLogger("neefeel").error(
        "No model endpoint configured. Set NEEFEEL_API_KEY (or FIREWORKS_API_KEY / LOCAL_BASE_URL) "
        "in the environment, neefeel/.env or .streamlit/secrets.toml.")
    st.title("Neefeel — AI Co-founder")
    st.error("The AI service is not set up on this server yet. Please contact the administrator.")
    st.stop()


# ---- Name gate: the co-founder is not loaded until we know who is talking ---------------------
def _clean_name(raw: str):
    name = " ".join((raw or "").split())
    if len(name) < 2 or not re.search(r"\w", name):
        return None
    return name[:48]


def _sign_out() -> None:
    cf = st.session_state.get("cofounder")
    if cf is not None:
        try:
            run_async(cf.close())  # also closes the founder's database connection
        except Exception:
            pass
    st.session_state.clear()
    st.rerun()


if "user_name" not in st.session_state:
    st.title("Welcome to Neefeel")
    st.write("Your AI co-founder and executive team. First, what should I call you?")
    with st.form("name_form"):
        _raw_name = st.text_input("Your name", max_chars=48, placeholder="e.g. Ada Lovelace")
        _go = st.form_submit_button("Continue", type="primary")
    if _go:
        _name = _clean_name(_raw_name)
        if _name is None:
            st.warning("Please enter your name (at least 2 characters).")
        else:
            _state = CompanyStateStore(os.path.join(DATA_DIR, "neefeel.db"))
            _fid = founder_id_for_name(_name)
            _saved = _state.get_profile(_fid).get("founder_name")
            if not _saved:
                _state.set_profile(_fid, "founder_name", _name)   # saved to this user before anything loads
            st.session_state.update(user_name=_saved or _name, founder_id=_fid, returning=bool(_saved), _state_store=_state)
            st.rerun()
    st.stop()

user_name = st.session_state.user_name
founder_id = st.session_state.founder_id


# ---- Sidebar ------------------------------------------------------------------------------
st.sidebar.markdown(f"**Signed in as {user_name}**")
if st.sidebar.button("Switch user", key="btn_switch_user"):
    _sign_out()
auto_mobilize = st.sidebar.checkbox(
    "Auto-mobilize the pod when the co-founder says it's ready",
    value=True,
    help="Each run makes several model calls and generates a prototype. Turn off to confirm first.",
)

# ---- Load the co-founder (once per signed-in user) ----------------------------------------------
needs_init = "cofounder" not in st.session_state

if needs_init:
    cofounder_instance = AICofounder(
        auto_open_preview=False,  # the dashboard embeds the preview itself
        founder_id=founder_id, data_dir=DATA_DIR,
        state=st.session_state._state_store,  # the connection the name gate already opened
    )  # model, base URL and key are read from the server environment only
    st.session_state.cofounder = cofounder_instance
    st.session_state.proactive_brief = None
    st.session_state.brief_since = cofounder_instance.mark_seen()  # when the founder was last here
    for key, default in (("chat_messages", []), ("plan", None), ("briefing", None),
                         ("brief", ""), ("pending_brief", "")):
        st.session_state[key] = default
    # Resume where this founder left off: conversation + the latest run (pending approvals included).
    st.session_state.chat_messages = [
        {"role": "user" if t["role"] == "founder" else "assistant", "content": t["content"]}
        for t in cofounder_instance.state.recent_turns(cofounder_instance.founder_id, limit=40,
                                                       since=cofounder_instance.session_start())
        if t["role"] in ("founder", "cofounder")
    ]
    if not st.session_state.chat_messages:
        st.session_state.chat_messages = [{"role": "assistant", "content": (
            f"Nice to meet you, {user_name.split()[0]}. I'm your AI co-founder. Tell me what you're building, "
            "who it's for, and what you want done first.")}]
    elif st.session_state.get("returning"):
        st.toast(f"Welcome back, {user_name.split()[0]}.")
    _saved_plan = cofounder_instance.load_run()
    if _saved_plan is not None:
        st.session_state.plan = _saved_plan
        st.session_state.brief = _saved_plan.founder_prompt
        _ws = cofounder_instance.work_status()
        if _ws and _ws["unfinished"] and st.session_state.get("returning"):
            st.toast(f"You have unfinished work: {_ws['done']} of {_ws['total']} tasks done. It is saved below.")

cofounder: AICofounder = st.session_state.cofounder

# ---- Company memory panel ---------------------------------------------------------------------
with st.sidebar.expander("🧠 Company memory", expanded=True):
    _profile = cofounder.profile()
    st.caption(f"Founder: {user_name}")
    if _profile:
        st.markdown("**Profile**\n" + "\n".join(f"- {k.replace('_', ' ')}: {v}" for k, v in _profile.items()))
    _decisions = cofounder.decisions()
    if _decisions:
        st.markdown("**Decisions**\n" + "\n".join(f"- {d['text']}" for d in _decisions[-8:]))
    _goals = cofounder.goals()
    if _goals:
        st.markdown("**Active goals**\n" + "\n".join(
            f"- {g['title']}" + (f" ({g['target']} by {g['due']})" if g["target"] and g["due"] else "")
            for g in _goals))
    _open = cofounder.open_work()
    if _open:
        st.markdown("**Needs you**\n" + "\n".join(f"- {w['task_id']} {w['title']} — {w['status']}" for w in _open[:8]))
    if not (_profile or _decisions or _goals or _open):
        st.caption("Nothing saved yet. Tell the co-founder about your company; it will remember.")

def _fresh_session_ui() -> None:
    st.session_state.update(
        chat_messages=[{"role": "assistant", "content":
                        "Fresh session started. Your company memory and earlier runs are still saved. What's next?"}],
        plan=None, briefing=None, brief="", pending_brief="", last_edit=None, proactive_brief=None, job_error=None)


if st.sidebar.button("Restart session (saved memory is kept)", **STRETCH, key="btn_reset_session",
                     disabled=bool((_j := st.session_state.get("job")) and not _j["future"].done())):
    cofounder.restart_session()  # clears the live chat and active run for good; company memory and past runs stay saved
    _fresh_session_ui()
    st.rerun()


# ---- Background work: the pod runs in the background so the page stays alive and shows progress ------------
def start_job(label: str, coro) -> None:
    """Runs `coro` on the app's background loop and returns immediately; the page then polls its progress."""
    st.session_state.job = {"future": asyncio.run_coroutine_threadsafe(coro, _background_loop()),
                            "label": label, "started": time.time(), "sig": None}
    st.session_state.pop("job_error", None)
    st.rerun()


_job = st.session_state.get("job")
if _job is not None and _job["future"].done():
    try:
        _job["future"].result()
    except Exception as _exc:  # provider errors can echo part of a key
        st.session_state.job_error = redact(_exc)
    st.session_state.job = _job = None
job_running = _job is not None


def mobilize(brief: str, continues: bool = False) -> None:
    """Decompose the brief (a few seconds), then run the pod in the background. `brief` is the co-founder's
    self-contained directive, not the founder's last (possibly one-word) message. When `continues` is set and
    there is a run in progress, the new tasks join that same plan and nothing finished is repeated."""
    continuing = continues and cofounder.work_status() is not None
    with st.spinner("Planning the work..."):
        plan = run_async(cofounder.decompose(brief, continuing=continuing))
    st.session_state.briefing = None
    st.session_state.pending_brief = ""
    if continuing:
        start_job("Adding to your current work", cofounder.add_work(plan))
    st.session_state.plan = plan
    st.session_state.brief = brief
    start_job("Running the executive pod", cofounder.execute(plan))


def _progress_signature():
    bp = cofounder.build_progress() or {}
    return (len(cofounder.current_results()), bp.get("stage"), len(bp.get("done", [])), bp.get("project_dir"))


_STATUS_ICON = {"pending": "⏳", "in_progress": "🔄", "completed": "✅", "failed": "❌",
                "blocked_on_hitl": "✋", "blocked_on_dependency": "⏳"}


def _render_live_progress() -> None:
    """Which offices are done / working, and the website's page count. Re-runs the whole page when something new
    finishes (a result or a website page), so deliverables and the preview appear as they are ready."""
    job = st.session_state.get("job")
    if job is None or job["future"].done():
        st.rerun()
        return
    if job["sig"] is not None and _progress_signature() != job["sig"]:
        st.rerun()
        return
    g = cofounder._active_graph
    bp = cofounder.build_progress()
    with st.container(border=True):
        st.markdown(f"**{job['label']}** · {int(time.time() - job['started'])}s")
        if g is not None:
            for t in g.tasks:
                note = ""
                if t.department == Department.ENGINEERING and bp and t.status.value == "in_progress":
                    note = (f" — website: planning" if not bp.get("project_dir")
                            else f" — website: {len(bp['done'])}/{bp['total']} pages")
                st.markdown(f"{_STATUS_ICON.get(t.status.value, '•')} **{t.title}** · {t.department.value.replace('_', ' ')}{note}")
        st.caption("Results appear below as each office finishes. You can keep reading; chat is paused until the run ends.")


# ---- Which website (if any) to show: the one being built right now, else the latest finished one ----------
_results = cofounder.current_results() if st.session_state.plan is not None else []
_bp = cofounder.build_progress() if job_running else None
site_dir = None
if _bp and _bp.get("project_dir") and os.path.exists(os.path.join(_bp["project_dir"], "index.html")):
    site_dir = _bp["project_dir"]
else:
    for _r in _results:
        _pv = (_r.data or {}).get("preview")
        if _pv and _pv.get("project_dir") and os.path.exists(_pv["project_dir"]):
            site_dir = _pv["project_dir"]
if job_running:
    st.session_state.job["sig"] = _progress_signature()

st.title("Neefeel — AI Co-founder Workspace")

# Chat input is pinned to the bottom of the page, so it is created outside the columns.
user_input = st.chat_input("Discuss strategy, specify features, or instruct the pod...", disabled=job_running)

left = st.container()

with left:
    if st.session_state.get("job_error"):
        st.error(f"The last run hit a problem: {st.session_state.job_error}")

    # ---- Proactive brief: what changed and what needs the founder, before they ask ------------------------
    _brief = st.session_state.get("proactive_brief") or cofounder.brief_facts(st.session_state.get("brief_since"))
    if not _brief.empty:
        with st.container(border=True):
            st.markdown("**Today with your co-founder**" + (f" — {_brief.headline}" if _brief.headline else ""))
            if _brief.items:
                st.markdown("**Needs you**\n" + "\n".join(f"- {i.text}" for i in _brief.items[:8]))
            if _brief.completed:
                st.markdown("**Done since you were last here**\n" + "\n".join(f"- {i.text}" for i in _brief.completed))
            if _brief.risks:
                st.markdown("**Risks**\n" + "\n".join(f"- {r}" for r in _brief.risks))
            if _brief.opportunities:
                st.markdown("**Opportunities** _(hypotheses to test)_\n" + "\n".join(f"- {o}" for o in _brief.opportunities))
            if _brief.suggestions:
                st.markdown("**Recommended next moves**\n" + "\n".join(f"- 💡 {x}" for x in _brief.suggestions))
            if _brief.departments:
                with st.expander(f"Office updates ({len(_brief.departments)})", expanded=False):
                    st.markdown("\n".join(f"- {d}" for d in _brief.departments))
            if st.button("Ask the co-founder for today's brief", key="btn_morning_brief", disabled=job_running):
                with st.spinner("Reviewing your company..."):
                    st.session_state.proactive_brief = run_async(cofounder.morning_brief(st.session_state.get("brief_since")))
                st.rerun()

    # ---- Dialogue ---------------------------------------------------------------------------------------
    chat_container = st.container()
    with chat_container:
        for msg in st.session_state.chat_messages:
            with st.chat_message(msg["role"]):
                st.write(msg["content"])
                if msg.get("missing"):
                    st.warning("⚠️ **Missing Context Identified:**\n" + "\n".join(f"- {m}" for m in msg["missing"]))
                if msg.get("recalled"):
                    st.caption("🧠 **Recalled from History:** " + ", ".join(msg["recalled"]))
                if msg.get("status"):
                    st.caption(msg["status"])

    if user_input:
        st.session_state.chat_messages.append({"role": "user", "content": user_input})
        with chat_container:
            with st.chat_message("user"):
                st.write(user_input)
            with st.chat_message("assistant"):
                with st.spinner("Analyzing intent and recalling context..."):
                    dialogue = run_async(cofounder.chat(user_input))
                st.write(dialogue.reply)
                if dialogue.missing_information:
                    st.warning("⚠️ **Missing Context Identified:**\n" + "\n".join(f"- {m}" for m in dialogue.missing_information))
                if dialogue.recalled_facts:
                    st.caption("🧠 **Recalled from History:** " + ", ".join(dialogue.recalled_facts))
                if dialogue.status_line:
                    st.caption(dialogue.status_line)

        st.session_state.chat_messages.append({
            "role": "assistant", "content": dialogue.reply,
            "missing": dialogue.missing_information, "recalled": dialogue.recalled_facts,
            "status": dialogue.status_line,
        })

        if dialogue.intent == "restart_session":
            cofounder.restart_session()
            _fresh_session_ui()
            st.rerun()

        if dialogue.intent == "resume_work":
            _ws = cofounder.work_status()
            if _ws and _ws["can_continue"]:
                start_job("Continuing where we stopped", cofounder.continue_work())
            elif _ws and _ws["waiting_approval"]:
                st.info("Nothing to re-run: the remaining tasks are waiting for your approval below.")

        if dialogue.intent == "edit_website":
            # A change to an existing site is a targeted edit, never a rebuild.
            if cofounder.website_info() is None:
                st.warning("There is no built website to edit yet, so nothing was changed.")
            else:
                with st.spinner("Applying your change (only the pages it needs)..."):
                    st.session_state.last_edit = run_async(
                        cofounder.edit_website(dialogue.edit_request.strip() or user_input)
                    ).model_dump()
                st.rerun()

        if dialogue.intent == "ready_for_execution":
            brief = dialogue.execution_brief.strip() or user_input
            if auto_mobilize:
                st.info("🚀 Strategy aligned. Mobilizing the executive pod...")
                mobilize(brief, continues=dialogue.work_relation == "continues")
            else:
                st.session_state.pending_brief = brief
                st.session_state.pending_continues = dialogue.work_relation == "continues"
                st.rerun()

    if st.session_state.pending_brief and not job_running:
        st.info("The co-founder considers this ready for execution.")
        with st.expander("Execution brief", expanded=False):
            st.write(st.session_state.pending_brief)
        if st.button("🚀 Mobilize the pod", type="primary", key="btn_mobilize"):
            mobilize(st.session_state.pending_brief, continues=bool(st.session_state.get("pending_continues")))

    # ---- Execution view ---------------------------------------------------------------------------------
    plan = st.session_state.plan
    if plan is not None and cofounder._active_graph is not None:
        graph = cofounder._active_graph
        engine = cofounder._active_engine

        st.subheader("Task DAG Execution")
        st.graphviz_chart(graph_to_dot(graph), **STRETCH)

        if job_running:
            if hasattr(st, "fragment"):
                st.fragment(run_every=2)(_render_live_progress)()
            else:  # older Streamlit: poll by re-running the page
                _render_live_progress()
                time.sleep(2)
                st.rerun()

        _ws = None if job_running else cofounder.work_status()
        if _ws and (_ws["failed"] or _ws["can_continue"]):
            with st.container(border=True):
                st.markdown(f"**Unfinished work** · {_ws['done']} of {_ws['total']} tasks done. Finished work is kept; "
                            "retrying runs only what is listed here.")
                for _f in _ws["failed"]:
                    _c1, _c2 = st.columns([4, 1])
                    _c1.markdown(f"❌ **{_f['title']}** · {_f['department'].replace('_', ' ')}"
                                 + (" · rejected by you" if _f["rejected"] else "")
                                 + (f"\n\n`{_f['error']}`" if _f["error"] and not _f["rejected"] else ""))
                    if _c2.button("🔁 Retry", key=f"btn_retry_{_f['task_id']}", **STRETCH):
                        start_job(f"Retrying '{_f['title']}'", cofounder.retry_failed([_f["task_id"]]))
                for _w in _ws["waiting"]:
                    st.markdown(f"⏳ **{_w['title']}** · {_w['department'].replace('_', ' ')} · waiting")
                if _ws["can_continue"] and st.button("▶ Continue where we stopped", type="primary", key="btn_continue_work"):
                    start_job("Continuing where we stopped", cofounder.continue_work())

        pending_tasks = [] if job_running else graph.pending_hitl()
        if pending_tasks:
            st.subheader("⚠️ Awaiting Founder Authorization")
            st.info(f"{len(pending_tasks)} task(s) need your decision before dependent work can proceed.")

            if len(pending_tasks) > 1:
                if st.button(f"✅ Approve All ({len(pending_tasks)} Tasks)", type="primary",
                             **STRETCH, key="btn_approve_all_tasks"):
                    start_job("Authorizing tasks and resuming the pipeline",
                              cofounder.approve_all([t.task_id for t in pending_tasks]))

            for task in pending_tasks:
                held = engine.held_result(task.task_id)
                with st.expander(f"{task.title} · {task.department.value} · risk: {task.risk_level.value}", expanded=True):
                    if held is not None:
                        st.caption("The executive finished this draft and flagged it for your review. "
                                   "Approving accepts it as-is (no re-run); modifying re-runs it.")
                        st.write(held.output)
                        if held.risks:
                            st.warning("Risks Flagged: " + "; ".join(held.risks))
                    else:
                        st.caption("Held BEFORE execution. Approving lets the task run."
                                   + (" The prototype preview appears only after this task runs." if task.should_build else ""))
                    st.write(f"**Instruction:** {task.instruction}")

                    approve_col, reject_col = st.columns(2)
                    if approve_col.button("✅ Approve", key=f"btn_approve_{task.task_id}", **STRETCH):
                        start_job(f"Resuming '{task.title}'", cofounder.approve(task.task_id))
                    if reject_col.button("❌ Reject", key=f"btn_reject_{task.task_id}", **STRETCH):
                        run_async(cofounder.reject(task.task_id, "Rejected by founder"))
                        st.rerun()

                    if task.department == Department.ENGINEERING and task.should_build:
                        st.caption("⚠️ Resubmitting a build task re-runs the whole build and replaces the website. "
                                   "To change an existing site, use 'Change something on the website' next to the preview.")
                    new_instruction = st.text_area("Modify instruction and resubmit", value=task.instruction,
                                                   key=f"txt_modify_{task.task_id}")
                    if st.button("✏️ Modify & Resubmit", key=f"btn_modify_{task.task_id}", **STRETCH):
                        start_job(f"Resubmitting '{task.title}'", cofounder.modify_and_resume(task.task_id, new_instruction))

        results = _results

        st.subheader("Executive Pod Deliverables")
        all_departments = list(Department)
        for tab, dept in zip(st.tabs([d.value.replace('_', ' ').title() if d.value != 'ceo' else 'CEO' for d in all_departments]), all_departments):
            with tab:
                dept_results = [r for r in results if r.department == dept]
                if not dept_results:
                    st.caption("No deliverables submitted for this department.")
                for r in dept_results:
                    with st.expander(f"{r.task_id} — {r.status.upper()}", expanded=True):
                        st.write(r.output)
                        if r.risks:
                            st.warning("Risks Flagged: " + "; ".join(r.risks))
                        if r.artifacts:
                            st.caption("Generated files: " + ", ".join(r.artifacts))

        # Always say what happened to the prototype, so a missing preview is never a mystery.
        build_tasks = [t for t in graph.tasks if t.department == Department.ENGINEERING and t.should_build]
        for bt in build_tasks:
            br = engine.results.get(bt.task_id)
            if job_running:
                continue  # the live panel above shows build progress
            if br is not None and br.data.get("build_error"):
                st.error(f"Prototype build for '{bt.title}' failed: {redact(br.data['build_error'])}")
                if st.button("🔁 Retry prototype build", key=f"btn_rebuild_{bt.task_id}"):
                    start_job("Rebuilding the prototype", cofounder.rebuild_prototype(bt.task_id))
            elif br is not None and (br.data or {}).get("build_notes"):
                _pv = (br.data or {}).get("preview") or {}
                st.warning(f"Prototype built with notes ({len(_pv.get('pages', []))} page(s), mode: {_pv.get('mode', '?')}):\n"
                           + "\n".join(f"- {n}" for n in br.data["build_notes"]))
                st.caption("Rebuilding regenerates the WHOLE site and replaces what you have now. "
                           "To change one thing, use 'Change something on the website' next to the preview.")
                if st.button("🔁 Rebuild the whole website", key=f"btn_rebuild_{bt.task_id}"):
                    start_job("Rebuilding the website", cofounder.rebuild_prototype(bt.task_id))
            elif br is None or (br.status in ("blocked_on_hitl", "failed") and not (br.data or {}).get("preview")):
                st.info(f"Prototype for '{bt.title}' is not built yet (status: {bt.status.value}).")
        if not build_tasks:
            st.caption("This plan has no engineering build task, so there is no prototype to preview.")

        if site_dir:
            st.subheader("Interactive Website Preview")
            if _bp:
                _total = max(1, _bp.get("total") or 1)
                _done = len(_bp.get("done", []))
                st.progress(min(1.0, _done / _total), text=f"Building the website: {_done}/{_total} pages ready"
                            if _bp.get("total") else "Planning the website...")
            _last = st.session_state.get("last_edit")
            if _last and not job_running:
                if _last.get("changed"):
                    st.success(
                        (_last.get("summary") or "Website updated.")
                        + (f"\n\nChanged: {', '.join(_last['edited'])}" if _last.get("edited") else "")
                        + (f"\n\nAdded: {', '.join(_last['added'])}" if _last.get("added") else "")
                        + "\n\nEvery other page was left exactly as it was."
                    )
                else:
                    st.info(_last.get("summary") or "Nothing was changed.")
                for _n in _last.get("notes", []):
                    st.warning(_n)
            st.caption("Click through the pages. Data you add on one page is kept on the others (stored in the preview only).")
            try:
                show_html(sandboxed_preview_html(site_dir, 600), 620)
            except Exception as e:
                st.caption(f"Could not render preview: {redact(e)}")
            _site = None if job_running else cofounder.website_info()
            if _site:
                with st.expander("✏️ Change something on the website", expanded=False):
                    st.caption("Describe one change. Only the pages it needs are rewritten; the rest stay exactly as they are. "
                               "You can undo it.")
                    _change = st.text_area("What should change?", key="txt_site_change",
                                           placeholder="e.g. Make the pricing page headline shorter and add a 'Contact sales' button")
                    _c1, _c2 = st.columns(2)
                    if _c1.button("Apply change", type="primary", key="btn_site_change"):
                        if not _change.strip():
                            st.warning("Describe the change first.")
                        else:
                            with st.spinner("Applying your change..."):
                                st.session_state.last_edit = run_async(cofounder.edit_website(_change.strip())).model_dump()
                            st.rerun()
                    if _c2.button("↩ Undo last change", key="btn_site_undo", disabled=not _site["can_undo"]):
                        _o = cofounder.undo_website_edit()
                        st.session_state.last_edit = _o.model_dump() if _o else None
                        st.rerun()

        # Executive briefing
        st.subheader("Synthesized Executive Briefing")
        if pending_tasks or job_running:
            st.caption("Resolve pending approvals and wait for the run to finish before generating the final briefing.")
        else:
            if st.button("Generate Executive Briefing", type="primary", key="btn_gen_briefing_main"):
                with st.spinner("Synthesizing status across all departments..."):
                    st.session_state.briefing = run_async(
                        cofounder.synthesize(st.session_state.brief or plan.founder_prompt, plan)
                    )
                st.rerun()

            briefing = st.session_state.briefing
            if briefing is not None:
                st.markdown(briefing.strategy_summary)
                for heading, items in (("Active goals", briefing.goals), ("Risks", briefing.risks), ("Conflicts", briefing.conflicts),
                                       ("Next actions", briefing.next_actions)):
                    if items:
                        st.markdown(f"**{heading}**\n" + "\n".join(f"- {i}" for i in items))
                if briefing.deliverables:
                    with st.expander(f"📦 Deliverables ({len(briefing.deliverables)})", expanded=False):
                        for d in briefing.deliverables:
                            st.markdown(f"- {d}")

