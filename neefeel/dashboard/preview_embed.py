"""
Inlines a generated project's linked CSS/JS directly into its HTML, so the
dashboard can embed the prototype in an iframe-like component without
needing a local file server (browsers block relative-path fetches from a
raw file:// or srcdoc context).

Kept dependency-free from Streamlit on purpose, so it can be unit tested
without a running dashboard.
"""

from __future__ import annotations

import html as _html
import json
import re
from pathlib import Path

_LINK_STYLESHEET_RE = re.compile(
    r'<link[^>]+rel=["\']stylesheet["\'][^>]+href=["\']([^"\']+)["\'][^>]*>', re.IGNORECASE
)
_SCRIPT_SRC_RE = re.compile(
    r'<script[^>]+src=["\']([^"\']+)["\'][^>]*>\s*</script>', re.IGNORECASE
)


def inline_preview_html(project_dir: str, index_filename: str = "index.html") -> str:
    """Reads index.html from `project_dir` and inlines any local
    stylesheet/script references it finds, returning one self-contained
    HTML string. Missing referenced files are left as-is (external CDN
    links, for instance, are untouched since they resolve fine on their own)."""
    project_path = Path(project_dir)
    index_path = project_path / index_filename
    html = index_path.read_text(encoding="utf-8")

    def _inline_css(match: "re.Match") -> str:
        href = match.group(1)
        css_path = project_path / href
        if css_path.exists():
            return f"<style>\n{css_path.read_text(encoding='utf-8')}\n</style>"
        return match.group(0)

    def _inline_js(match: "re.Match") -> str:
        src = match.group(1)
        js_path = project_path / src
        if js_path.exists():
            code = js_path.read_text(encoding='utf-8').replace("</script", "<\\/script")
            return f"<script>\n{code}\n</script>"
        return match.group(0)

    html = _LINK_STYLESHEET_RE.sub(_inline_css, html)
    html = _SCRIPT_SRC_RE.sub(_inline_js, html)
    return html


def list_pages(project_dir: str) -> list:
    """Every .html file in the project (flat), index.html first."""
    names = sorted(p.name for p in Path(project_dir).glob("*.html"))
    return (["index.html"] if "index.html" in names else []) + [n for n in names if n != "index.html"]


# The wrapper keeps ALL pages of the site and shows one at a time in a nested sandboxed iframe, because
# a sandboxed document cannot follow relative links to sibling files. It (a) turns link clicks and
# Neefeel.go() calls into page swaps, and (b) keeps one shared in-memory localStorage that is handed to
# every page and updated through postMessage, so data created on one page is visible on the next.
_WRAPPER = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
html,body{margin:0;height:100%;font:13px -apple-system,Segoe UI,sans-serif;background:#0f172a;color:#cbd5e1}
#bar{display:flex;gap:8px;align-items:center;height:34px;padding:0 10px;border-bottom:1px solid #334155;box-sizing:border-box}
#bar button{background:#1e293b;color:#e2e8f0;border:1px solid #334155;border-radius:6px;padding:2px 10px;cursor:pointer}
#bar button:disabled{opacity:.4;cursor:default}#fs{margin-left:4px}#path{flex:1;opacity:.8;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#f{width:100%;height:calc(100% - 34px);border:0;background:#fff;display:block}
</style></head><body><div id="bar"><button id="back" disabled>&#9664;</button><button id="home">&#8962;</button>
<span id="path"></span><span id="count"></span><button id="fs" title="Full screen">&#9974; Full screen</button></div><iframe id="f" sandbox="allow-scripts allow-forms allow-modals allow-popups"></iframe>
<script id="pages" type="application/json">__PAGES__</script>
<script>
var PAGES = JSON.parse(document.getElementById('pages').textContent);
var NAMES = Object.keys(PAGES), store = {}, hist = [], cur = null;
var frame = document.getElementById('f');
document.getElementById('count').textContent = NAMES.length + (NAMES.length === 1 ? ' page' : ' pages');
var CHILD = function (page, snapshot) {
  var m = snapshot;
  function post(o) { try { parent.postMessage(o, '*'); } catch (e) {} }
  var ls = { getItem: function (k) { return Object.prototype.hasOwnProperty.call(m, k) ? m[k] : null; },
    setItem: function (k, v) { m[k] = String(v); post({ nf: 'set', k: k, v: m[k] }); },
    removeItem: function (k) { delete m[k]; post({ nf: 'remove', k: k }); },
    clear: function () { m = {}; post({ nf: 'clear' }); }, key: function (i) { return Object.keys(m)[i] || null; } };
  Object.defineProperty(ls, 'length', { get: function () { return Object.keys(m).length; } });
  try { Object.defineProperty(window, 'localStorage', { value: ls, configurable: true }); } catch (e) {}
  window.__neefeelPage = page;
  window.__neefeelNav = function (to) { post({ nf: 'nav', to: to }); };
  document.addEventListener('click', function (e) {
    var a = e.target.closest ? e.target.closest('a[href]') : null; if (!a) return;
    var h = a.getAttribute('href') || '';
    if (/^(https?:)?\/\//i.test(h)) { a.target = '_blank'; return; }
    if (h.charAt(0) === '#' || /^(mailto|tel|javascript):/i.test(h)) return;
    e.preventDefault(); post({ nf: 'nav', to: h });
  }, true);
  document.addEventListener('submit', function (e) { if (!e.defaultPrevented) e.preventDefault(); });
};
function esc(t) { return t.replace(/<\//g, '<\\/'); }
function build(page) {
  var boot = '(' + CHILD.toString() + ')(' + JSON.stringify(page) + ',' + esc(JSON.stringify(store)) + ');';
  return '<script>' + boot + '<\/script>' + PAGES[page];
}
function norm(to) {
  var p = String(to).split('#')[0].split('?')[0].replace(/^\.\//, '').replace(/^\/+/, '');
  return p === '' ? 'index.html' : p;
}
function show(page, push) {
  if (!(page in PAGES)) {
    frame.srcdoc = '<body style="font:16px sans-serif;padding:40px"><h2>Page not found</h2><p>' + page.replace(/</g, '&lt;') + ' is not part of this site.</p></body>';
    document.getElementById('path').textContent = page + ' (missing)'; return;
  }
  if (push && cur) hist.push(cur);
  cur = page; frame.srcdoc = build(page);
  document.getElementById('path').textContent = page;
  document.getElementById('back').disabled = hist.length === 0;
}
window.addEventListener('message', function (e) {
  if (e.source !== frame.contentWindow || !e.data || !e.data.nf) return;
  var d = e.data;
  if (d.nf === 'set') store[d.k] = d.v; else if (d.nf === 'remove') delete store[d.k];
  else if (d.nf === 'clear') store = {}; else if (d.nf === 'nav') show(norm(d.to), true);
});
document.getElementById('back').onclick = function () { if (hist.length) show(hist.pop(), false); document.getElementById('back').disabled = hist.length === 0; };
document.getElementById('home').onclick = function () { show(NAMES.indexOf('index.html') >= 0 ? 'index.html' : NAMES[0], true); };
var fsBtn = document.getElementById('fs'), root = document.documentElement;
function inFs() { return !!(document.fullscreenElement || document.webkitFullscreenElement); }
fsBtn.onclick = function () {
  try {
    if (inFs()) { (document.exitFullscreen || document.webkitExitFullscreen).call(document); return; }
    var req = root.requestFullscreen || root.webkitRequestFullscreen;
    if (!req) throw new Error('unsupported');
    var p = req.call(root); if (p && p.catch) p.catch(fail);
  } catch (e) { fail(); }
};
function fail() { fsBtn.textContent = 'Full screen blocked'; setTimeout(sync, 2500); }
function sync() { fsBtn.innerHTML = inFs() ? '&#10005; Exit full screen' : '&#9974; Full screen'; }
document.addEventListener('fullscreenchange', sync); document.addEventListener('webkitfullscreenchange', sync);
show(NAMES.indexOf('index.html') >= 0 ? 'index.html' : NAMES[0], false);
</script></body></html>"""


def sandboxed_preview_html(project_dir: str, height: int = 600, index_filename: str = "index.html") -> str:
    """Embeddable preview of a generated site (one page or many).

    Prototype code is model-written, so it must not run with the dashboard's origin. Both iframes here
    omit `allow-same-origin`: scripts, forms and modals work, but the site gets an opaque origin and
    cannot reach the dashboard. Multi-page navigation and shared storage are provided by the wrapper
    document (see _WRAPPER)."""
    names = list_pages(project_dir) or [index_filename]
    pages = {n: inline_preview_html(project_dir, n) for n in names}
    payload = json.dumps(pages).replace("<", "\\u003c")
    wrapper = _WRAPPER.replace("__PAGES__", payload)
    return (
        f'<iframe sandbox="allow-scripts allow-forms allow-modals allow-popups" allow="fullscreen" allowfullscreen '
        f'style="width:100%;height:{int(height)}px;border:1px solid #334155;border-radius:8px;background:#0f172a" '
        f'srcdoc="{_html.escape(wrapper, quote=True)}"></iframe>'
    )
