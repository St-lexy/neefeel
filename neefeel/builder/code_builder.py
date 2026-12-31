"""
Phase 3: The Builder Engine.

Turns a spec into a complete set of browser-runnable files.

Output format: the model emits delimited file blocks, NOT a JSON document.
Putting whole HTML/CSS/JS files inside JSON strings requires the model to
escape every quote and newline correctly across thousands of characters, which
reasoning models routinely get wrong. Delimited blocks need no escaping.
`parse_project` still accepts the old JSON shape as a fallback.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional

from .. import llm
from ..models import GeneratedFile, GeneratedProject
from ..text_utils import extract_json, strip_think
from . import site as site_mod
from .site import SHARED_API_DOC, SitePage, SitePlan

log = logging.getLogger(__name__)

SINGLE_PAGE_SYSTEM_PROMPT = """You are an expert Frontend Prototype Engineer for Neefeel.
You build a complete, interactive, single-page web application for a founder (fallback mode).

STRICT EXECUTION RULES:
1. PURE BROWSER-RUNNABLE CODE ONLY:
   - Output standard HTML5, CSS3, and modern Vanilla JavaScript (ES6+).
   - NEVER generate framework templates or build artifacts (NO SvelteKit, Next.js, Nuxt, JSX, or uncompiled TypeScript).
   - The prototype MUST run when index.html is opened directly in a browser (file://).

2. COMPLETE & SELF-CONTAINED:
   - Prefer a single `index.html` with all styles in `<style>` and all logic in `<script>`; separate local style.css / app.js files are also fine if index.html links them with relative paths.
   - You MAY use public CDN links (e.g. Tailwind CSS CDN, Lucide / FontAwesome icons).
   - ZERO placeholders: write every form handler, state update, modal toggle, mock payment flow and UI interaction in full. No "...", no "TODO".

3. STATE & PERSISTENCE:
   - Use browser `localStorage` for persisting data (invoices, tasks, settings, profiles).
   - Payments are SIMULATED: show a clean modal/popup payment simulation that updates the UI state on completion. Never call a real payment API or embed real keys.

OUTPUT FORMAT — CRITICAL (machine-parsed, no JSON):
First line:  PROJECT: short-project-name
Then, for every file:
=== FILE: index.html ===
<the complete file content, raw, exactly as it should be saved>
=== END FILE ===
Repeat the FILE block for each additional file (e.g. style.css, app.js).
Do NOT wrap file content in markdown code fences. Do NOT output <think> tags or any
text outside the PROJECT line and the FILE blocks. There must be an index.html.
"""

_PROJECT_RE = re.compile(r"^\s*PROJECT:\s*(?P<name>.+?)\s*$", re.MULTILINE)
_FILE_RE = re.compile(
    r"^=== FILE:\s*(?P<path>.+?)\s*===[ \t]*\n(?P<body>.*?)\n?^=== END FILE ===",
    re.DOTALL | re.MULTILINE,
)
_OPEN_FILE_RE = re.compile(r"^=== FILE:\s*(?P<path>.+?)\s*===[ \t]*\n", re.MULTILINE)
_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_+-]*\n(?P<body>.*?)\n```\s*$", re.DOTALL)
_HTML_FENCE_RE = re.compile(r"```html\s*\n(?P<body>.*?)```", re.DOTALL | re.IGNORECASE)


def _unfence(body: str) -> str:
    m = _FENCE_RE.match(body)
    return m.group("body") if m else body


def parse_project(raw_text: str) -> GeneratedProject:
    """Raises ValueError if no usable project can be recovered."""
    text = strip_think(raw_text)

    files = [
        GeneratedFile(path=m.group("path").strip(), content=_unfence(m.group("body")))
        for m in _FILE_RE.finditer(text)
    ]
    name_match = _PROJECT_RE.search(text)
    name = name_match.group("name") if name_match else "neefeel-project"

    if files:
        # A reply cut off by the token limit leaves a last FILE block with no END marker.
        last_end = max(m.end() for m in _FILE_RE.finditer(text))
        tail = text[last_end:]
        m = _OPEN_FILE_RE.search(tail)
        if m:
            body = tail[m.end():]
            path = m.group("path").strip()
            if path.lower().endswith((".html", ".htm")) and "</html>" not in body.lower():
                raise ValueError(f"reply was truncated inside {path} (output token limit reached)")
            if body.strip():
                files.append(GeneratedFile(path=path, content=_unfence(body.rstrip())))
    else:
        opened = _OPEN_FILE_RE.search(text)
        if opened:  # FILE block(s) started but never ended
            body = text[opened.end():]
            path = opened.group("path").strip()
            if "</html>" in body.lower() or not path.lower().endswith((".html", ".htm")):
                files = [GeneratedFile(path=path, content=_unfence(body.rstrip()))] if path.lower().endswith((".html", ".htm")) else []
            if not files:
                raise ValueError(f"reply was truncated inside {path} (output token limit reached)")

    if not files:  # legacy JSON shape
        try:
            data = extract_json(text)
            files = [GeneratedFile(path=f["path"], content=f["content"]) for f in data["files"]]
            name = data.get("project_name", name)
        except Exception:
            pass

    if not files:  # a lone ```html block is still a runnable prototype
        m = _HTML_FENCE_RE.search(text)
        if m:
            files = [GeneratedFile(path="index.html", content=m.group("body").strip())]

    files = [f for f in files if f.path.strip() and f.content.strip()]
    if not files:
        raise ValueError("no FILE blocks (or JSON files) found in the model response")
    if not any(f.path.lower().endswith((".html", ".htm")) for f in files):
        raise ValueError("project has no HTML file to open as a preview")
    return GeneratedProject(project_name=name, files=files)


BUILDER_SYSTEM_PROMPT = SINGLE_PAGE_SYSTEM_PROMPT  # backwards-compatible name

PLAN_SYSTEM_PROMPT = """You are the lead web architect at Neefeel. From the spec (architecture, product requirements,
design flows, company context) plan a COMPLETE multi-page website prototype that a founder can click through like the real product.

Rules:
1. Plan 4-5 pages (the home page plus at most 4 more; the founder can add pages later): the public pages the product needs (home/landing, pricing or features, about/contact when relevant) PLUS the
   core product pages the spec describes (sign-in, dashboard, the main working screens). Every key user journey in the spec must be
   reachable by clicking. No page may exist only to say "coming soon".
2. Flat file names only: lowercase letters, digits, hyphens, ending .html (e.g. "pricing.html"). One page must be "index.html".
3. "in_nav": true for pages a visitor should reach from the top menu; false for detail/utility pages.
4. "collections": the browser-stored data the app works with (users, invoices, projects ...). Give realistic "fields" and the
   demo rows to "seed" so pages are not empty on first open.
5. "sections": the concrete blocks of that page, in order (not generic words).
6. "primary" / "accent": brand colours as #rrggbb taken from the design direction; "dark": true only if the brand is dark.
7. Payments, email, auth and deployment are SIMULATED in the browser; plan them that way.

Output strictly valid JSON:
{
  "project": "short-slug",
  "site_name": "Product name",
  "summary": "one sentence",
  "primary": "#2563eb", "accent": "#f59e0b", "dark": false,
  "collections": [{"name": "invoices", "fields": "number, client, amount, status, dueDate", "seed": "6 invoices across statuses"}],
  "pages": [{"path": "index.html", "title": "Home", "purpose": "...", "sections": ["hero", "features", "pricing teaser"], "in_nav": true}]
}
Do NOT output markdown code fences or <think> tags. Return pure JSON only.
"""

PAGE_SYSTEM_PROMPT = """You are a senior frontend engineer at Neefeel. You write ONE page of a multi-page website prototype.

STRICT RULES:
1. Pure browser code: HTML5, CSS3, vanilla ES6+. No frameworks, no build step, no TypeScript. Must run from file://.
2. Output ONLY these blocks, in this exact format, raw (no markdown fences, no <think>, no commentary):
=== FILE: <the page path you were given> ===
<complete HTML document>
=== END FILE ===
   Optionally ONE more block "=== FILE: assets/<page-name>.js ===" for this page's script if it is long.
3. The HTML must start with <!DOCTYPE html>, have charset + viewport meta, and in <head>:
   <link rel="stylesheet" href="assets/styles.css">
   and just before </body> (BEFORE your own scripts):  <script src="assets/app.js"></script>
4. Do NOT write the top navigation or footer: app.js draws them. Put content in <main class="container"> ... </main>.
5. Navigate only with <a href="page.html"> or Neefeel.go('page.html') to pages that appear in the SITE MAP. Never invent other
   pages, never use window.location. Page-level "Log in"/"Sign up" flows use Neefeel.session.login(...).
6. All data lives in Neefeel.Store collections from the DATA list; call Neefeel.Store.seed(...) on load so the page is not empty,
   then render from Neefeel.Store.list(...). Forms, buttons, filters, modals and tables must really work and update the UI.
7. Payments, emails and deployments are SIMULATED (a clear "simulated" modal that updates stored state). Never call real APIs
   or embed keys.
8. ZERO placeholders: no "...", no TODO, no lorem ipsum. Use realistic copy and numbers from the product context.
9. Responsive, accessible (labels, button text, alt text), and consistent with the shared CSS classes.
10. Keep the file focused: this page only, normally 120-350 lines.
"""

MAX_SPEC_CHARS = 24000


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…[truncated]"


def parse_page_reply(raw: str, path: str) -> Dict[str, str]:
    """{path: content} for the page and any optional assets/<name>.js. Raises ValueError if the page is missing or cut off."""
    text = strip_think(raw)
    files: Dict[str, str] = {}
    for m in _FILE_RE.finditer(text):
        files[m.group("path").strip().lstrip("./")] = _unfence(m.group("body"))
    if path not in files:
        m = _OPEN_FILE_RE.search(text[max((x.end() for x in _FILE_RE.finditer(text)), default=0):])
        if m:  # block opened, never closed (token limit)
            body = text[max((x.end() for x in _FILE_RE.finditer(text)), default=0):][m.end():]
            if m.group("path").strip() == path and "</html>" in body.lower():
                files[path] = _unfence(body.rstrip())
            else:
                raise ValueError(f"reply was truncated inside {m.group('path').strip()} (output token limit reached)")
    if not files:  # no FILE blocks at all: a bare ```html block / document is still usable
        fence = _HTML_FENCE_RE.search(text)
        if fence:
            files[path] = fence.group("body").strip()
        elif "<!doctype html" in text.lower() and "</html>" in text.lower():
            start = text.lower().index("<!doctype html")
            files[path] = text[start: text.lower().rindex("</html>") + 7]
    if path not in files or not files[path].strip():
        raise ValueError(f"no content for {path} in the model reply")
    if "</html>" not in files[path].lower():
        raise ValueError(f"{path} is incomplete (no closing </html>)")
    ok_assets = re.compile(r"^assets/[a-z0-9_-]+\.js$")
    return {k: v for k, v in files.items() if k == path or (ok_assets.match(k) and v.strip())}


class CodeBuilderEngine:
    def __init__(self, model_client: Any, max_pages: Optional[int] = None, concurrency: Optional[int] = None):
        self._model_client = model_client
        self.max_pages = max_pages or int(os.environ.get("NEELFEEL_MAX_PAGES", site_mod.DEFAULT_MAX_PAGES))
        # pages the whole site may reach once edits add pages (the first build stays small and fast)
        self.max_site_pages = max(self.max_pages, int(os.environ.get("NEEFEEL_MAX_SITE_PAGES", site_mod.DEFAULT_MAX_SITE_PAGES)))
        self.concurrency = max(1, concurrency or int(os.environ.get("NEEFEEL_PAGE_CONCURRENCY", "4")))
        # Called as hook(event, **data) while building so a UI can show the site as it appears:
        #   "plan"  (plan=SitePlan, files={path: content})   assets + placeholder pages are ready
        #   "page"  (path=str, files={path: content}, done=[paths], total=int)
        self.hook: Optional[Callable[..., None]] = None

    def _emit(self, event: str, **data: Any) -> None:
        if self.hook is not None:
            try:
                self.hook(event, **data)
            except Exception as exc:  # a display problem must never break the build
                log.warning("build progress hook failed: %s", exc)

    # -- public ---------------------------------------------------------------------------------
    async def generate(self, spec: str) -> GeneratedProject:
        """Plans and builds a multi-page website. If planning fails entirely it degrades to ONE page
        (and says so in `notes`); it never returns an empty project."""
        spec = _clip(spec, MAX_SPEC_CHARS)
        try:
            plan = await llm.ask_json(
                self._model_client, name="site_planner", system_message=PLAN_SYSTEM_PROMPT, prompt=spec,
                validate=lambda d: site_mod.normalize_plan(SitePlan.model_validate(d), self.max_pages),
                source="engineering_executive",
            )
        except Exception as exc:
            log.warning("site planning failed (%s); falling back to a single page", exc)
            project = await self._generate_single(spec)
            project.mode = "single_page"
            project.notes.append(f"Site plan failed ({str(exc)[:160]}); built a single page instead.")
            return project
        return await self._build_site(plan, spec)

    # -- site build ---------------------------------------------------------------------------------
    async def _build_site(self, plan: SitePlan, spec: str) -> GeneratedProject:
        notes: List[str] = []
        files: Dict[str, str] = {
            "assets/styles.css": site_mod.shared_css(plan),
            "assets/app.js": site_mod.shared_js(plan),
        }
        sem = asyncio.Semaphore(self.concurrency)
        self._emit("plan", plan=plan, files={
            **files, **{p.path: site_mod.building_page(plan, p) for p in plan.pages if p.path != "index.html"}})
        done: List[str] = []

        async def one(page: SitePage) -> Dict[str, str]:
            async with sem:
                return await self._build_page(plan, page, spec)

        def finished(page: SitePage, out: Any) -> None:
            if isinstance(out, BaseException):
                notes.append(f"{page.path} could not be generated ({str(out)[:120]}); a placeholder page was written.")
                files[page.path] = site_mod.placeholder_page(plan, page, str(out)[:120])
                got = {page.path: files[page.path]}
            else:
                files.update(out)
                got = out
            done.append(page.path)
            self._emit("page", path=page.path, files=got, done=list(done), total=len(plan.pages))

        # Home page first and on its own: the founder sees something real as early as possible.
        home, rest = plan.pages[0], plan.pages[1:]
        try:
            files.update(await one(home))
        except Exception as exc:
            raise ValueError(f"the home page could not be generated: {exc}")
        done.append(home.path)
        self._emit("page", path=home.path, files={k: files[k] for k in files if k.endswith(".html")},
                   done=list(done), total=len(plan.pages))
        pending = {asyncio.ensure_future(one(p)): p for p in rest}
        while pending:  # publish each page the moment it is ready, not when the slowest one is
            finished_now, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for fut in finished_now:
                page = pending.pop(fut)
                try:
                    out: Any = fut.result()
                except Exception as exc:
                    out = exc
                finished(page, out)

        # link check; try to build pages that were linked to but never planned, then repair the rest
        pages = [p.path for p in plan.pages]
        extra_budget = 2
        for target, sources in list(site_mod.dangling_links(files, pages).items()):
            if extra_budget <= 0 or not site_mod.PAGE_PATH_RE.match(target):
                continue
            extra_budget -= 1
            page = SitePage(path=target, title=target[:-5].replace("-", " ").title(),
                            purpose=f"Linked from {', '.join(sorted(sources))}; build the page that link implies.", in_nav=False)
            try:
                files.update(await self._build_page(plan, page, spec))
                plan.pages.append(page); pages.append(target)
                notes.append(f"{target} was linked but not planned; it was generated.")
            except Exception as exc:
                notes.append(f"{target} was linked but could not be generated ({str(exc)[:100]}).")
        still = site_mod.dangling_links(files, pages)
        if still:
            for path in list(files):
                if path.endswith((".html", ".js")) and path != "assets/app.js":
                    files[path] = site_mod.redirect_dangling(files[path], list(still))
            notes.append("Links to pages that do not exist were pointed at the home page: " + ", ".join(sorted(still)) + ".")

        # app.js must know the final page list (extras were appended after it was rendered)
        files["assets/app.js"] = site_mod.shared_js(plan)
        files[site_mod.PLAN_FILE] = plan.model_dump_json(indent=2)  # lets later edits change ONE page, not rebuild
        ordered = ["index.html"] + sorted(k for k in files if k.endswith(".html") and k != "index.html") + \
                  sorted(k for k in files if not k.endswith(".html"))
        return GeneratedProject(
            project_name=plan.project, summary=plan.summary or f"{plan.site_name}: {len(pages)} pages",
            files=[GeneratedFile(path=k, content=files[k]) for k in ordered], mode="site", notes=notes,
        )

    def _page_prompt(self, plan: SitePlan, page: SitePage, spec: str) -> str:
        sitemap = "\n".join(f"  - {p.path}  ({p.title}): {p.purpose}" for p in plan.pages)
        data = "\n".join(f"  - {c.name}: fields [{c.fields}]; demo data: {c.seed}" for c in plan.collections) or "  (none planned)"
        return (
            f"SITE: {plan.site_name} — {plan.summary}\n\nSITE MAP (the only pages you may link to):\n{sitemap}\n\n"
            f"DATA collections (Neefeel.Store):\n{data}\n\n{SHARED_API_DOC}\n\n"
            f"=== YOUR PAGE ===\npath: {page.path}\ntitle: {page.title}\npurpose: {page.purpose}\n"
            f"sections, in order: {', '.join(page.sections) or '(decide from the purpose)'}\n\n"
            f"=== SPEC (architecture, product, design, company context) ===\n{spec}"
        )

    async def _build_page(self, plan: SitePlan, page: SitePage, spec: str) -> Dict[str, str]:
        prompt, last_err = self._page_prompt(plan, page, spec), None
        for attempt in range(2):
            raw = await llm.ask(
                self._model_client, name="site_page", system_message=PAGE_SYSTEM_PROMPT,
                prompt=prompt, source="engineering_executive",
            )
            try:
                out = parse_page_reply(raw, page.path)
                if 'assets/app.js' not in out[page.path]:  # the shared runtime is mandatory
                    out[page.path] = out[page.path].replace(
                        "</body>", '<script src="assets/app.js"></script></body>', 1) if "</body>" in out[page.path].lower() else out[page.path]
                if 'assets/styles.css' not in out[page.path] and "</head>" in out[page.path].lower():
                    out[page.path] = out[page.path].replace("</head>", '<link rel="stylesheet" href="assets/styles.css"></head>', 1)
                return out
            except ValueError as exc:
                last_err = exc
                prompt = (
                    f"{self._page_prompt(plan, page, spec)}\n\n---\nYour previous reply could not be used: {exc}.\n"
                    f"Reply again with EXACTLY the block format for {page.path}, complete, and COMPACT (under ~250 lines, "
                    "inline <script>, no extra files)."
                )
        raise ValueError(str(last_err))

    # -- single-page fallback ---------------------------------------------------------------------------
    async def _generate_single(self, spec: str) -> GeneratedProject:
        prompt, raw, last_err = spec, "", None
        for _ in range(2):
            raw = await llm.ask(
                self._model_client, name="code_builder",
                system_message=SINGLE_PAGE_SYSTEM_PROMPT, prompt=prompt, source="engineering_executive",
            )
            try:
                return parse_project(raw)
            except ValueError as exc:
                last_err = exc
                prompt = (
                    f"{spec}\n\n---\nYour previous reply could not be used: {exc}.\n"
                    "Reply again using EXACTLY the PROJECT line and === FILE: path === / "
                    "=== END FILE === blocks, including a complete index.html. "
                    "Keep it COMPACT so it fits: a single index.html (inline CSS and JS), "
                    "under about 400 lines, focused on the core screens and interactions."
                )
        raise ValueError(
            f"CodeBuilderEngine: could not parse a project from the model's response "
            f"({last_err}). Raw response started with: {raw[:300]!r}"
        )
