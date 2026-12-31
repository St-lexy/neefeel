"""
Multi-page website support for the builder.

A real product needs several pages (landing, pricing, sign-in, dashboard, ...), which cannot
come out of one model reply. The builder therefore works in stages:

  1. a PLAN (pages, data collections, colours) from the architecture/product/design spec
  2. SHARED assets that this module writes itself (styles.css, app.js): identical on every
     page, so navigation, look and the data API can never drift between separately generated pages
  3. one model call PER PAGE, told the exact shared API and the site map
  4. a LINK CHECK across the finished site

Pages are flat files (`pricing.html`) next to `assets/`, so every page uses the same relative
paths and the site also works opened straight from disk.
"""

from __future__ import annotations

import json
import re
from typing import Dict, List

from pydantic import BaseModel, Field, field_validator

PAGE_PATH_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*\.html$")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_MAX_PAGES = 5  # first version: home + 4 pages; more can be added later through a website edit
DEFAULT_MAX_SITE_PAGES = 10  # ceiling for the whole site once edits add pages
PLAN_FILE = "site_plan.json"


class SiteCollection(BaseModel):
    name: str
    fields: str = ""   # e.g. "name, email, plan, status"
    seed: str = ""     # what realistic demo rows to create


class SitePage(BaseModel):
    path: str
    title: str
    purpose: str = ""
    sections: List[str] = Field(default_factory=list)
    in_nav: bool = True

    @field_validator("path", mode="before")
    @classmethod
    def _norm_path(cls, v):
        p = str(v).strip().lower().strip("/").replace("/", "-").replace(" ", "-")
        if not p.endswith(".html"):
            p += ".html"
        p = re.sub(r"[^a-z0-9_.-]", "", p)
        if not PAGE_PATH_RE.match(p):
            raise ValueError(f"bad page path {v!r}")
        return p

    @field_validator("sections", mode="before")
    @classmethod
    def _sections(cls, v):
        return [str(x) for x in v] if isinstance(v, list) else []


class SitePlan(BaseModel):
    project: str = "neefeel-site"
    site_name: str = "Prototype"
    summary: str = ""
    primary: str = "#2563eb"
    accent: str = "#f59e0b"
    dark: bool = False
    collections: List[SiteCollection] = Field(default_factory=list)
    pages: List[SitePage] = Field(min_length=1)

    @field_validator("primary", "accent", mode="before")
    @classmethod
    def _hex(cls, v, info):
        default = {"primary": "#2563eb", "accent": "#f59e0b"}[info.field_name]
        return v.strip() if isinstance(v, str) and HEX_RE.match(v.strip()) else default


def normalize_plan(plan: SitePlan, max_pages: int = DEFAULT_MAX_PAGES) -> SitePlan:
    """index.html first, unique paths, capped page count."""
    seen: Dict[str, SitePage] = {}
    for p in plan.pages:
        seen.setdefault(p.path, p)
    if "index.html" not in seen:
        first = next(iter(seen.values()))
        seen = {"index.html": SitePage(path="index.html", title=plan.site_name, purpose="Home page", sections=first.sections), **seen}
    ordered = [seen["index.html"]] + [p for k, p in seen.items() if k != "index.html"]
    plan.pages = ordered[: max(1, max_pages)]
    plan.project = re.sub(r"[^a-z0-9-]+", "-", plan.project.lower()).strip("-") or "neefeel-site"
    return plan


# ---- shared assets ---------------------------------------------------------------------------

def shared_css(plan: SitePlan) -> str:
    bg, fg, card, border, muted = (
        ("#0f172a", "#e2e8f0", "#1e293b", "#334155", "#94a3b8") if plan.dark
        else ("#f8fafc", "#0f172a", "#ffffff", "#e2e8f0", "#64748b")
    )
    return f""":root{{--primary:{plan.primary};--accent:{plan.accent};--bg:{bg};--fg:{fg};--card:{card};--border:{border};--muted:{muted};--radius:12px}}
*{{box-sizing:border-box}}html{{scroll-behavior:smooth}}
body{{margin:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--fg);line-height:1.55}}
a{{color:var(--primary)}}img{{max-width:100%}}
.container{{max-width:1120px;margin:0 auto;padding:0 20px}}
.section{{padding:56px 0}}.muted{{color:var(--muted)}}.center{{text-align:center}}
h1{{font-size:clamp(2rem,4vw,3rem);line-height:1.15;margin:0 0 12px}}h2{{font-size:1.75rem;margin:0 0 12px}}h3{{margin:0 0 8px}}
.nf-nav{{position:sticky;top:0;z-index:20;background:var(--card);border-bottom:1px solid var(--border)}}
.nf-nav .container{{display:flex;align-items:center;gap:20px;height:60px}}
.nf-brand{{font-weight:800;font-size:1.1rem;color:var(--fg);text-decoration:none}}
.nf-links{{display:flex;gap:4px;flex:1;flex-wrap:wrap}}
.nf-links a{{padding:8px 12px;border-radius:8px;color:var(--fg);text-decoration:none;font-size:.95rem}}
.nf-links a:hover{{background:var(--border)}}.nf-links a.active{{background:var(--primary);color:#fff}}
.nf-user{{display:flex;align-items:center;gap:10px;font-size:.9rem}}
.nf-footer{{border-top:1px solid var(--border);padding:28px 0;margin-top:40px;color:var(--muted);font-size:.9rem}}
.hero{{padding:72px 0;text-align:center;background:linear-gradient(180deg,color-mix(in srgb,var(--primary) 12%,var(--bg)),var(--bg))}}
.hero p{{max-width:640px;margin:0 auto 24px;font-size:1.15rem;color:var(--muted)}}
.grid{{display:grid;gap:20px}}.cols-2{{grid-template-columns:repeat(auto-fit,minmax(300px,1fr))}}
.cols-3{{grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}}.cols-4{{grid-template-columns:repeat(auto-fit,minmax(190px,1fr))}}
.card{{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);padding:20px}}
.stat{{font-size:2rem;font-weight:800}}
.btn{{display:inline-block;border:1px solid var(--border);background:var(--card);color:var(--fg);padding:10px 18px;border-radius:10px;font:inherit;font-weight:600;cursor:pointer;text-decoration:none}}
.btn:hover{{filter:brightness(.96)}}.btn-primary{{background:var(--primary);border-color:var(--primary);color:#fff}}
.btn-ghost{{background:transparent}}.btn-danger{{background:#dc2626;border-color:#dc2626;color:#fff}}.btn-sm{{padding:6px 12px;font-size:.85rem}}
.field{{display:flex;flex-direction:column;gap:6px;margin-bottom:14px}}.label{{font-size:.85rem;font-weight:600}}
.input,select,textarea{{width:100%;padding:10px 12px;border:1px solid var(--border);border-radius:10px;background:var(--bg);color:var(--fg);font:inherit}}
.input:focus,select:focus,textarea:focus{{outline:2px solid var(--primary);outline-offset:1px}}
.table{{width:100%;border-collapse:collapse}}.table th,.table td{{text-align:left;padding:10px 12px;border-bottom:1px solid var(--border)}}
.table th{{font-size:.8rem;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}}
.badge{{display:inline-block;padding:2px 10px;border-radius:999px;font-size:.78rem;font-weight:700;background:color-mix(in srgb,var(--primary) 18%,transparent);color:var(--primary)}}
.badge-ok{{background:#dcfce7;color:#166534}}.badge-warn{{background:#fef3c7;color:#92400e}}.badge-bad{{background:#fee2e2;color:#991b1b}}
.row{{display:flex;gap:12px;align-items:center;flex-wrap:wrap}}.spread{{justify-content:space-between}}.stack>*+*{{margin-top:12px}}
.nf-modal-bg{{position:fixed;inset:0;background:rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center;z-index:50;padding:16px}}
.nf-modal{{background:var(--card);border-radius:var(--radius);padding:24px;width:min(520px,100%);max-height:90vh;overflow:auto}}
.nf-toast{{position:fixed;right:16px;bottom:16px;z-index:60;background:var(--fg);color:var(--bg);padding:12px 18px;border-radius:10px;box-shadow:0 8px 24px rgba(0,0,0,.25)}}
@media(max-width:640px){{.nf-nav .container{{height:auto;flex-wrap:wrap;padding-top:8px;padding-bottom:8px}}.section{{padding:36px 0}}}}
"""


_SHARED_JS = r"""(function () {
  var SITE = __SITE__;
  var PREFIX = 'nf:' + SITE.project + ':';
  function read(c) { try { return JSON.parse(localStorage.getItem(PREFIX + c) || '[]'); } catch (e) { return []; } }
  function write(c, a) { try { localStorage.setItem(PREFIX + c, JSON.stringify(a)); } catch (e) {} }
  var Store = {
    list: function (c) { return read(c); },
    get: function (c, id) { return read(c).filter(function (x) { return x.id === id; })[0] || null; },
    add: function (c, o) {
      var r = Object.assign({ id: 'id' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6), createdAt: new Date().toISOString() }, o);
      var a = read(c); a.push(r); write(c, a); return r;
    },
    update: function (c, id, patch) {
      var out = null;
      write(c, read(c).map(function (x) { if (x.id === id) { out = Object.assign({}, x, patch); return out; } return x; }));
      return out;
    },
    remove: function (c, id) { write(c, read(c).filter(function (x) { return x.id !== id; })); },
    seed: function (c, rows) { if (read(c).length === 0) { rows.forEach(function (o) { Store.add(c, o); }); } },
    clear: function (c) { write(c, []); }
  };
  var Session = {
    user: function () { try { return JSON.parse(localStorage.getItem(PREFIX + '_session') || 'null'); } catch (e) { return null; } },
    login: function (u) { try { localStorage.setItem(PREFIX + '_session', JSON.stringify(u)); } catch (e) {} return u; },
    logout: function () { try { localStorage.removeItem(PREFIX + '_session'); } catch (e) {} }
  };
  function currentPage() { return window.__neefeelPage || (location.pathname.split('/').pop() || 'index.html'); }
  function go(p) { if (typeof window.__neefeelNav === 'function') { window.__neefeelNav(p); } else { location.href = p; } }
  function toast(msg) {
    var t = document.createElement('div'); t.className = 'nf-toast'; t.textContent = msg;
    document.body.appendChild(t); setTimeout(function () { t.remove(); }, 2600);
  }
  var Modal = {
    open: function (title, html) {
      Modal.close();
      var bg = document.createElement('div'); bg.className = 'nf-modal-bg'; bg.id = 'nf-modal-bg';
      bg.innerHTML = '<div class="nf-modal"><div class="row spread"><h3>' + title + '</h3><button class="btn btn-sm btn-ghost" data-nf-close>&times;</button></div><div class="nf-modal-body">' + html + '</div></div>';
      bg.addEventListener('click', function (e) { if (e.target === bg || e.target.hasAttribute('data-nf-close')) { Modal.close(); } });
      document.body.appendChild(bg); return bg.querySelector('.nf-modal-body');
    },
    close: function () { var b = document.getElementById('nf-modal-bg'); if (b) { b.remove(); } }
  };
  var fmt = {
    money: function (n, cur) { try { return new Intl.NumberFormat(undefined, { style: 'currency', currency: cur || 'USD' }).format(n); } catch (e) { return (cur || '$') + n; } },
    date: function (d) { try { return new Date(d).toLocaleDateString(); } catch (e) { return String(d); } }
  };
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function chrome() {
    var cur = currentPage();
    var nav = document.getElementById('site-nav');
    if (!nav) { nav = document.createElement('div'); nav.id = 'site-nav'; document.body.insertBefore(nav, document.body.firstChild); }
    var links = SITE.pages.filter(function (p) { return p.in_nav; }).map(function (p) {
      return '<a href="' + p.path + '" class="' + (p.path === cur ? 'active' : '') + '">' + esc(p.title) + '</a>';
    }).join('');
    var u = Session.user();
    var hasLogin = SITE.pages.some(function (p) { return p.path === 'login.html'; });
    var right = u ? '<span>' + esc(u.name || u.email || 'Account') + '</span><button class="btn btn-sm btn-ghost" id="nf-logout">Log out</button>'
                  : (hasLogin && cur !== 'login.html' ? '<a class="btn btn-sm btn-primary" href="login.html">Log in</a>' : '');
    nav.innerHTML = '<nav class="nf-nav"><div class="container"><a class="nf-brand" href="index.html">' + esc(SITE.site_name) + '</a><div class="nf-links">' + links + '</div><div class="nf-user">' + right + '</div></div></nav>';
    var lo = document.getElementById('nf-logout');
    if (lo) { lo.addEventListener('click', function () { Session.logout(); go('index.html'); }); }
    var foot = document.getElementById('site-footer');
    if (!foot) { foot = document.createElement('div'); foot.id = 'site-footer'; document.body.appendChild(foot); }
    foot.innerHTML = '<footer class="nf-footer"><div class="container">' + esc(SITE.site_name) + ' &middot; Prototype built with Neefeel. Data is stored in your browser only.</div></footer>';
    document.title = (SITE.pages.filter(function (p) { return p.path === cur; })[0] || { title: SITE.site_name }).title + ' — ' + SITE.site_name;
  }
  window.Neefeel = { SITE: SITE, Store: Store, session: Session, go: go, toast: toast, modal: Modal, fmt: fmt, esc: esc, renderChrome: chrome };
  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', chrome); } else { chrome(); }
})();
"""


def shared_js(plan: SitePlan) -> str:
    site = {
        "project": plan.project, "site_name": plan.site_name,
        "pages": [{"path": p.path, "title": p.title, "in_nav": p.in_nav} for p in plan.pages],
        "collections": [c.name for c in plan.collections],
    }
    payload = json.dumps(site).replace("</", "<\\/")
    return _SHARED_JS.replace("__SITE__", payload)


SHARED_API_DOC = """SHARED FILES (already written for you; do NOT rewrite them):
  assets/styles.css  and  assets/app.js  are loaded by every page. app.js draws the top navigation and the
  footer for you (never write your own nav/footer), sets the document title, and defines window.Neefeel:
    Neefeel.Store.list(collection) -> array          Neefeel.Store.get(collection, id) -> object|null
    Neefeel.Store.add(collection, obj) -> obj (gets id, createdAt)     Neefeel.Store.update(collection, id, patch) -> obj
    Neefeel.Store.remove(collection, id)             Neefeel.Store.seed(collection, arrayOfObjects)   // only if empty
    Neefeel.session.user() -> {name,email,...}|null  Neefeel.session.login(userObj)   Neefeel.session.logout()
    Neefeel.go('page.html')   // the ONLY way to navigate from JavaScript
    Neefeel.toast('msg')      Neefeel.modal.open(title, html) -> body element   Neefeel.modal.close()
    Neefeel.fmt.money(n, 'USD')   Neefeel.fmt.date(iso)   Neefeel.esc(text)  // escape user text before innerHTML
  CSS classes available: container, section, hero, grid + cols-2/cols-3/cols-4, card, stat, btn (+ btn-primary,
  btn-ghost, btn-danger, btn-sm), field, label, input (also styles select/textarea), table, badge (+ badge-ok,
  badge-warn, badge-bad), row, spread, stack, muted, center, and CSS variables --primary --accent --bg --fg
  --card --border --muted. Add page-specific rules in a <style> block if you need more."""


# ---- link checking -------------------------------------------------------------------------------

_HREF_RE = re.compile(r"""href\s*=\s*["']([^"'#?]+\.html)(?:[#?][^"']*)?["']""", re.IGNORECASE)
_GO_RE = re.compile(r"""(?:Neefeel\.go|location\.href\s*=|window\.location(?:\.href)?\s*=|location\.assign)\s*\(?\s*["']([^"'#?]+\.html)(?:[#?][^"']*)?["']""")


def local_targets(content: str) -> List[str]:
    out: List[str] = []
    for rx in (_HREF_RE, _GO_RE):
        for m in rx.finditer(content):
            t = m.group(1).strip()
            if not re.match(r"^[a-z]+://", t, re.IGNORECASE) and not t.startswith(("//", "mailto:")):
                out.append(t.lstrip("./").lstrip("/"))
    return out


def dangling_links(files: Dict[str, str], pages: List[str]) -> Dict[str, List[str]]:
    """{missing_target: [pages that link to it]} for every internal .html link without a page."""
    known = set(pages)
    missing: Dict[str, List[str]] = {}
    for path, content in files.items():
        if not path.endswith(".html"):
            continue
        for t in dict.fromkeys(local_targets(content)):  # first-appearance order: deterministic
            if t not in known:
                missing.setdefault(t, []).append(path)
    return missing


def redirect_dangling(content: str, targets: List[str], to: str = "index.html") -> str:
    for t in targets:
        content = re.sub(rf"""(["']){re.escape(t)}((?:[#?][^"']*)?)(["'])""", rf"\1{to}\2\3", content)
    return content


def building_page(plan: SitePlan, page: SitePage) -> str:
    """Shown for a page that is still being generated; replaced as soon as the page is ready."""
    esc = lambda t: str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{esc(page.title)}</title><link rel="stylesheet" href="assets/styles.css"></head><body>'
        '<main class="container section"><div class="card stack">'
        f'<h2>{esc(page.title)}</h2><p class="muted">{esc(page.purpose)}</p>'
        '<p><span class="badge">Building</span> This page is still being written. It appears here automatically when it is ready.</p>'
        '<a class="btn btn-primary" href="index.html">Back to home</a></div></main>'
        '<script src="assets/app.js"></script></body></html>'
    )


def placeholder_page(plan: SitePlan, page: SitePage, reason: str) -> str:
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{esc(page.title)}</title><link rel="stylesheet" href="assets/styles.css"></head><body>'
        '<main class="container section"><div class="card stack">'
        f'<h2>{esc(page.title)}</h2><p class="muted">{esc(page.purpose)}</p>'
        f'<p><span class="badge badge-warn">Not generated</span> This page could not be built ({esc(reason)}). '
        'Use "Retry prototype build" in the dashboard to try again.</p>'
        '<a class="btn btn-primary" href="index.html">Back to home</a></div></main>'
        '<script src="assets/app.js"></script></body></html>'
    )
