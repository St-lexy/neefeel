# Neefeel — AI Co-founder

One co-founder the founder talks to, who remembers the company and coordinates 11 offices:
CEO, Product, Design, Engineering, Marketing (`growth`), Sales, Finance, Operations,
Customer Success, Legal (basic), People/HR (`people`, basic).

## Run

Configure the model on the SERVER (never in the dashboard): set `NEEFEEL_API_KEY` (`FIREWORKS_API_KEY` is still
accepted) and optionally `NEEFEEL_BASE_URL` (default `https://api.harogo.ai/v1`) in the environment, in `neefeel/.env`,
or in `.streamlit/secrets.toml` (see `.streamlit/secrets.toml.example`).

## One model per office

One key and one base URL serve everything; each office runs on its own model (`neefeel/model_registry.py`):

| Office | Model | Office | Model |
|---|---|---|---|
| AI Co-founder | gpt-6-astra | Sales | gpt-6.1-terra |
| CEO | claude-fable-5-1 | Finance | deepseek-v4-pro |
| Product | claude-sonnet-5-5 | Operations | glm-5.3 |
| Engineering (incl. every website page) | claude-opus-5-5 | Customer Success | gpt-6-luna |
| Design | kimi-k3.1-pro | Legal | qwen3.8-max |
| Marketing | minimax-m3 | HR | claude-haiku-5-5 |

- Override any office with `NEEFEEL_MODEL_<OFFICE>` (COFOUNDER, CEO, PRODUCT, ENGINEERING, DESIGN, MARKETING, SALES,
  FINANCE, OPERATIONS, CUSTOMER_SUCCESS, LEGAL, HR), or force one model everywhere with `NEEFEEL_MODEL_ALL`.
- **Fallback:** if an office's model fails (after its own retries), or keeps returning unusable JSON, the call is retried once
  on a general model (`NEEFEEL_FALLBACK_MODEL`, default `claude-sonnet-5-5`). A `[neefeel] WARNING ... -> retrying on fallback`
  line is printed in the terminal running the server, followed by `OK` or `FAILED`. Nothing about this is shown in the
  dashboard. An office whose own model already is the fallback model has no second model to try.
- A model that answers 403/404 (no access, wrong ID) is not retried: the first call falls back at once, a terminal notice
  says so, and that model is skipped for 30 minutes (`NEEFEEL_MODEL_COOLDOWN_S`). A model that times out is not asked
  again either; the fallback takes over immediately.
- **Check the model IDs** against your gateway any time: `python -m neefeel.check_models` (or `... FINANCE` for one office).

```
pip install -r neefeel/requirements.txt
cp neefeel/.env.example neefeel/.env          # add your key
streamlit run neefeel/dashboard/app.py         # from the folder that CONTAINS neefeel/
python -m neefeel.main "Build a client portal ..."
python -m pytest neefeel/tests -q
```

## What it remembers (per founder)

Everything is keyed by **Founder ID** (sidebar field / `NEEFEEL_FOUNDER_ID`) and stored in one SQLite
file, `neefeel_data/neefeel.db` (`NEEFEEL_DATA_DIR` to move it):

| Stored | Written by | Used by |
|---|---|---|
| Company profile (market, stage, stack ...) | chat (`profile_updates`) | every office's prompt, the chat |
| Founder decisions | chat (`decisions`) | every office's prompt (binding), chat, briefing |
| Goals | CEO Office (`GOALS:` block) | chat, planner, briefing, dashboard |
| Conversation | chat, office outputs | reloaded on restart |
| Run snapshots (plan, results, statuses, approvals) | every run / approval | `load_run()` resumes pending approvals after a restart |
| Vector memory (global + per-office) | office outputs, decisions | semantic recall |

Founders are isolated: another Founder ID sees none of it. Prototypes and deliverables are written to
`neefeel_data/projects/<founder>/<run_id>/`.

## Speed and layout

- **Concise by default:** offices write about 250-450 words and the output budget is 4,000 tokens, which is much faster
  to generate and to read. `NEEFEEL_DETAIL=full` restores long documents (8,000 tokens).
- **Smaller plans:** the planner is told to use the smallest set of offices (usually 2-4 tasks, at most 6 unless you ask
  for broad coverage).
- **Website builds progressively:** the home page is generated first and appears in the preview; the other pages fill in as
  each finishes (4 at a time, `NEEFEEL_PAGE_CONCURRENCY`). The first build is the home page plus up to 4 more
  (`NEELFEEL_MAX_PAGES`, default 5); website edits can grow the site up to `NEEFEEL_MAX_SITE_PAGES` (default 10).
- **Live progress:** the pod runs in the background. The page shows each office as working or done and the website's page
  count, and results appear as offices finish. Chat is paused while a run is going. Needs Streamlit 1.37+.

## Continuing, retrying and restarting

- **Retry:** a task that fails shows its reason and a 🔁 Retry button. Only that task re-runs, using the saved results of
  the finished ones; tasks that were waiting on it start by themselves once it succeeds. "Continue where we stopped"
  retries every failed task (except ones you rejected) and runs whatever was waiting or interrupted. Tasks waiting for
  your approval stay waiting for you.
- **Progress is saved task by task**, so a closed tab, crash or restart loses at most the tasks that were running. Sign in
  with the same name and the plan, deliverables, website and chat are back, with the unfinished work listed.
- **New requests continue by default:** the co-founder says in one line under its reply whether it is
  "Continuing your current work", starting "new work", resuming, or restarting. A request that builds on current work
  adds tasks to the same plan (finished work is never repeated, and an existing website is never rebuilt; change it with
  "Change something on the website" or by asking). Only an unrelated request starts a fresh plan.
- **Say "continue"** to resume unfinished work. **Say "restart the entire session"** (or press Restart session in the
  sidebar) to start with a clean chat and no active plan. Nothing is deleted: company memory, decisions, goals and past
  runs stay saved. The SQLite database waits for other users instead of failing (WAL mode), for shared deployments.
- **Preview:** it sits below the results, full width, with a Full screen button (press Esc to leave).

## Sign-in and keys

- The dashboard asks for your **name first**. The AI co-founder is not loaded until you give it. The name is saved to
  that user (profile key `founder_name`) and the user's id is derived from it ("Ada Lovelace" -> `ada-lovelace`), so
  the same name later brings back the same company, chat and run. "Switch user" returns to the name screen.
- A name is **not a password**: anyone who types the same name opens the same company. Use it for a private or
  trusted deployment, or add a PIN/login before exposing the dashboard publicly.
- The dashboard has no key, base URL or model field. Users cannot see or change them, and cannot point a server-side key
  at a host of their choice. If nothing is configured, users see a generic "not set up" message and the details go to the
  server log.
- Provider errors are scrubbed (`neefeel/redact.py`) before they are stored or shown, and `.streamlit/config.toml` hides
  Streamlit's error details from users.

## Daily briefing

On open, the dashboard shows "Today with your co-founder". Everything in it except the last two items is computed
from saved state with no model call:
- **Needs you**: approvals waiting, failed or blocked work, goals, profile gaps, a catch-up nudge after 3 quiet days
- **Done since you were last here**: tasks finished since your previous visit (`mark_seen()` records visits)
- **Risks**: consolidated from the latest run
- **Office updates**: one status line per office in the latest run
- **Opportunities** and **Recommended next moves**: written by the model from those facts when you press
  "Ask the co-founder for today's brief" (`AICofounder.morning_brief(since)`); opportunities are labelled hypotheses.
  If the model call fails you still get everything above.

## Website builder

Engineering no longer builds one page. For a build task it works in stages (`builder/code_builder.py`, `builder/site.py`):
1. **Plan**: 4-8 pages, data collections and brand colours from the architecture, Product and Design outputs and the
   company profile (max pages: `NEELFEEL_MAX_PAGES`, default 8).
2. **Shared assets** written by the system, identical on every page: `assets/styles.css` and `assets/app.js`
   (navigation, footer, a small browser data store `Neefeel.Store`, simulated login, modals, toasts).
3. **One model call per page** (3 at a time), told the site map and the exact shared API.
4. **Link check**: pages that were linked but never planned are generated (up to 2); remaining dead links are pointed
   at the home page. A page that fails gets a visible placeholder; if the home page fails the build fails.
If planning itself fails it falls back to a single page and records that in the build notes.
Output is plain HTML/CSS/JS in `neefeel_data/projects/<founder>/<run>/<site>/`, openable from disk.
The dashboard preview lets you click between pages and keeps data you add on one page for the others.

## Changing the website (targeted edits, not rebuilds)

Once a site exists, a change request is an EDIT. In chat the co-founder routes it as `edit_website` (never
`ready_for_execution`, which would rebuild everything), or use "Change something on the website" under the preview.
`AICofounder.edit_website(change)` (`builder/site_edit.py`):
1. asks the model which pages the change needs (usually one), and whether it adds a page or only changes colours / menu labels
2. sends only those pages, in full, with an instruction to change nothing else; colours, menu titles and menu visibility are
   changed by the system with no page rewrite
3. refuses a rewrite that drops most of a page, keeps the old file and says so
4. snapshots the files it changes to `<site>/.history/`, so "Undo last change" restores them (and removes pages that edit added)
Pages the change does not need are never sent to the model and never rewritten. The edit planner never deletes pages.
"Rebuild the whole website" and "Modify & Resubmit" on the build task still regenerate everything and say so.

## Safety

Nothing irreversible runs without the founder. Gating has three layers: Legal tasks always gate; the
planner marks tasks that perform live actions; a deterministic scan gates deploy/publish/delete/charge/send
to customers etc., but not drafting ("write the billing policy"). Offices that produce binding or
committing content also self-report `STATUS: blocked_on_hitl`, and the finished draft is held for review.
Approve accepts a held draft without re-running it; Modify re-runs it.

## Layout

```
cofounder.py          AICofounder: chat -> decompose -> execute -> synthesize, persistence, resume
state/store.py        CompanyStateStore (SQLite): profile, decisions, goals, turns, runs, vectors
memory/               CompanyMemory (3 tiers), InMemory / SQLite / Pinecone stores, embeddings
executives/           ceo.py ... people.py (+ base.py shared contract, engineering.py + builder/)
orchestration/        task_graph.py (DAG), engine.py (parallel waves, HITL states)
proactive.py          daily briefing: facts from saved state + optional model wording
builder/              code_builder.py (staged site build), site.py (plan, shared css/js, link check),
                      site_edit.py (targeted edits + undo), preview.py
safety/               hitl.py (gate), conflict.py (cross-office conflicts)
llm.py                the one place that calls the model (fresh agent per call, timeout, JSON repair)
dashboard/            Streamlit app
```

## Known limits

- Embeddings default to `DeterministicHashEmbedding` (stable, NOT semantic). Pass an `OpenAIEmbedding`
  for real semantic recall; the profile/decisions/goals path does not depend on it.
- Prototypes are static multi-page HTML/CSS/JS with browser-stored data (no real backend, auth or payments);
  Engineering does not deploy anything.
- The CEO/office outputs are model drafts; the system adds structure and approval gates, not facts.
