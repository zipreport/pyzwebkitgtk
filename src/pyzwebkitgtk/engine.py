"""pyzwebkitgtk engine — headless HTML/CSS -> PDF on ZWebKitGTK's print path.

Phase 0b spike: use the WebKit port's existing printing facilities (no WebCore
patches yet). WebKitGTK 2.52 paints through the Skia/PDF backend, so output is
vector with embedded/subset fonts and selectable text.

Entry points:
  * ``WebKitSession`` — owns one ephemeral context + window/WebView and renders
    many documents (the warm-worker building block).
  * ``WebKitEngine``  — convenience wrapper holding a session for its lifetime.

Security (ADR-001 / untrusted HTML):
  * page JavaScript, plugins, media, WebGL, storage and persistence are off;
  * the context is ephemeral (no cookies, cache or site data persisted);
    * the document and its assets are served through a custom ``webprint://``
    scheme confined to a bundle directory (path-traversal safe, per-asset size
    capped); oversized documents are rejected before load;
  * main-frame navigation is locked to the initial document; the doc is loaded
    from a non-file origin so local ``file://`` reads are blocked by WebKit;
  * network egress cannot be blocked from inside WebKitGTK (2.52 forbids
    overriding built-in schemes), so untrusted documents must be rendered under
    the process sandbox in ``scripts/webprint-sandbox.sh`` (bubblewrap,
    ``--unshare-net``).
"""
import mimetypes
import os
import pathlib
import re
import shutil
import threading
import subprocess
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402
from gi.repository import WebKit as WebKit2  # 6.0 namespace, aliased to limit churn

PAGE_SIZES = {"A4": Gtk.PAPER_NAME_A4, "A3": Gtk.PAPER_NAME_A3,
              "A5": Gtk.PAPER_NAME_A5, "LETTER": Gtk.PAPER_NAME_LETTER,
              "LEGAL": Gtk.PAPER_NAME_LEGAL}
_UNIT_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72.0, "px": 25.4 / 96.0}


def _iter_page_blocks(css):
    i = 0
    while True:
        j = css.find("@page", i)
        if j < 0:
            return
        k = css.find("{", j)
        if k < 0:
            return
        depth, p = 1, k + 1
        while p < len(css) and depth:
            depth += (css[p] == "{") - (css[p] == "}")
            p += 1
        yield css[j:p]
        i = p


def _strip_nested_blocks(body):
    """Drop nested `{...}` blocks *and their prelude* (e.g. margin at-rules), so
    page-level declarations are not confused with ones inside
    `@top-center { margin: 0 }` and the at-rule name is not glued to the next
    declaration."""
    out, depth = [], 0
    for ch in body:
        if ch == "{":
            if depth == 0:
                # Remove the at-rule/selector prelude before this block.
                while out and out[-1] not in ";}":
                    out.pop()
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _load_page_css(html_path):
    """HTML text plus local linked stylesheets (for @page discovery)."""
    import re
    try:
        css = open(html_path, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""
    base = os.path.dirname(os.path.abspath(html_path))
    root = os.path.realpath(base)
    for m in re.finditer(r"<link\b[^>]*>", css, re.I):
        tag = m.group(0)
        if "stylesheet" not in tag.lower():
            continue
        href = re.search(r"""href\s*=\s*["']([^"']+)["']""", tag, re.I)
        if not href:
            continue
        ref = href.group(1).split("?")[0].split("#")[0]
        if ref.startswith(("http:", "https:", "//", "data:")) or os.path.isabs(ref):
            continue
        path = os.path.realpath(os.path.join(base, ref))
        # Confine to the document's directory and cap the size (untrusted HTML).
        if path != root and not path.startswith(root + os.sep):
            continue
        try:
            if os.path.getsize(path) > 64 * 1024 * 1024:
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                css += "\n" + f.read()
        except OSError:
            pass
    return __import__("re").sub(r"/\*.*?\*/", "", css, flags=__import__("re").S)


def _load_print_css(html_path):
    """CSS text only (inline <style> blocks + local linked stylesheets)."""
    import re
    try:
        html = open(html_path, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""
    parts = re.findall(r"<style\b[^>]*>(.*?)</style\s*>", html, re.I | re.S)
    base = os.path.dirname(os.path.abspath(html_path))
    root = os.path.realpath(base)
    for m in re.finditer(r"<link\b[^>]*>", html, re.I):
        tag = m.group(0)
        if "stylesheet" not in tag.lower():
            continue
        href = re.search(r"""href\s*=\s*["']([^"']+)["']""", tag, re.I)
        if not href:
            continue
        ref = href.group(1).split("?")[0].split("#")[0]
        if ref.startswith(("http:", "https:", "//", "data:")) or os.path.isabs(ref):
            continue
        path = os.path.realpath(os.path.join(base, ref))
        if path != root and not path.startswith(root + os.sep):
            continue
        try:
            if os.path.getsize(path) > 64 * 1024 * 1024:
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                parts.append(f.read())
        except OSError:
            pass
    return re.sub(r"/\*.*?\*/", "", "\n".join(parts), flags=re.S)


def _top_level_blocks(css):
    """Yield (prelude, body) for top-level {}, skipping at-rule blocks."""
    blocks = []
    i = 0
    start = 0
    n = len(css)
    while i < n:
        c = css[i]
        if c == "{":
            prelude = css[start:i].strip()
            depth = 0
            j = i
            while j < n:
                if css[j] == "{":
                    depth += 1
                elif css[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j >= n:
                break
            blocks.append((prelude, css[i + 1:j]))
            i = j + 1
            start = i
            continue
        if c == ";" and css[start:i].strip().startswith("@"):
            start = i + 1
        i += 1
    return blocks


def _declarations(body):
    decls = {}
    for part in body.split(";"):
        if ":" not in part:
            continue
        name, value = part.split(":", 1)
        decls[name.strip().lower()] = value.strip()
    return decls


def _multicol_height_overrides(css):
    """In paged media a multi-column box should fragment when its content does
    not fit. WebKit clips fixed-height multicol overflow instead, so neutralise
    `height`/`max-height` for such boxes (unless the author clips explicitly).
    """
    overrides = []
    for prelude, body in _top_level_blocks(css):
        if not prelude or prelude.startswith("@") or "{" in body:
            continue
        decls = _declarations(body)
        count = decls.get("column-count", "").lower()
        width = decls.get("column-width", "").lower()
        columns = decls.get("columns", "").lower()
        multicol = (count.isdigit() and int(count) > 1) or (
            width not in ("", "auto", "none")) or (
            columns not in ("", "auto", "none"))
        if not multicol:
            continue
        if not any(k in decls for k in ("height", "max-height")):
            continue
        overflow = " ".join(decls.get(k, "") for k in
                            ("overflow", "overflow-x", "overflow-y")).lower()
        if any(v in overflow for v in ("hidden", "clip", "scroll", "auto")):
            continue
        overrides.append(
            f"{prelude}{{height:auto !important;max-height:none !important}}")
    return "".join(overrides)


def _strip_inline_multicol_heights(html):
    """Remove fixed height/max-height from inline multicol styles with visible
    overflow (same rationale as the stylesheet overrides above)."""
    import re

    def repl(match):
        quote, css = match.group(1), match.group(2)
        decls = _declarations(css)
        count = decls.get("column-count", "").lower()
        width = decls.get("column-width", "").lower()
        columns = decls.get("columns", "").lower()
        multicol = (count.isdigit() and int(count) > 1) or (
            width not in ("", "auto", "none")) or (
            columns not in ("", "auto", "none"))
        if not multicol or not any(k in decls for k in ("height", "max-height")):
            return match.group(0)
        overflow = " ".join(decls.get(k, "") for k in
                            ("overflow", "overflow-x", "overflow-y")).lower()
        if any(v in overflow for v in ("hidden", "clip", "scroll", "auto")):
            return match.group(0)
        kept = []
        for part in css.split(";"):
            name = part.split(":", 1)[0].strip().lower()
            if name in ("height", "max-height"):
                continue
            if part.strip():
                kept.append(part.strip())
        return f"style={quote}{'; '.join(kept)}{quote}"

    return re.sub(r"style\s*=\s*([\"'])(.*?)\1", repl, html,
                  flags=re.I | re.S)


def _body_page_name(css):
    """The `page: <name>` value on html/body, if any (named page applies to the
    whole document)."""
    import re
    m = re.search(r"(?:^|[},])\s*(?:html|body)\b[^{}]*\{[^{}]*\bpage\s*:\s*([-\w]+)",
                  css, re.I)
    return m.group(1) if m else None


def _parse_page_box(body):
    """(size, margins, orientation) from an @page declaration body."""
    import re
    size = re.search(r"(?:^|;|\s)size\s*:\s*([^;]+)", body)
    margin = re.search(r"(?:^|;|\s)margin\s*:\s*([^;]+)", body)
    size_name = None
    orientation = None
    if size:
        value = size.group(1)
        for tok in value.split():
            if tok.upper() in PAGE_SIZES:
                size_name = tok.upper()
                break
        lowered = value.lower()
        if "landscape" in lowered:
            orientation = "landscape"
        elif "portrait" in lowered:
            orientation = "portrait"
        if size_name is None and re.search(r"\d+(?:\.\d+)?\s*(?:mm|cm|in|pt|px)", value, re.I):
            # Arbitrary size: `<length>{1,2}` (units required; "B5" is not a length).
            lengths = [float(n) * _UNIT_MM.get((u or "mm").lower(), 1.0)
                       for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(mm|cm|in|pt|px)?", value, re.I)
                       if n]
            if len(lengths) >= 2:
                size_name = (lengths[0], lengths[1])
            elif len(lengths) == 1:
                size_name = (lengths[0], lengths[0])
    margins = None
    if margin:
        vals = [float(n) * _UNIT_MM.get((u or "mm").lower(), 1.0)
                for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(mm|cm|in|pt|px)?", margin.group(1), re.I)]
        if len(vals) == 1:
            margins = {s: vals[0] for s in ("top", "bottom", "left", "right")}
        elif len(vals) == 2:
            margins = {"top": vals[0], "bottom": vals[0],
                       "left": vals[1], "right": vals[1]}
        elif len(vals) >= 4:
            margins = {"top": vals[0], "right": vals[1],
                       "bottom": vals[2], "left": vals[3]}
    return size_name, margins, orientation


def _select_page_box(html_path):
    """Pick the effective @page box: the named page for html/body, else base."""
    css = _load_page_css(html_path)
    base = None
    named = {}
    for block in _iter_page_blocks(css):
        head = block[:block.find("{")][len("@page"):].strip()
        if ":" in head:          # pseudo page (:first/:left/...)
            continue
        body = _strip_nested_blocks(block[block.find("{") + 1:block.rfind("}")])
        parsed = _parse_page_box(body)
        if head:
            named[head] = parsed
        else:
            base = parsed
    page_name = _body_page_name(css)
    if page_name and page_name in named:
        return named[page_name]
    return base or (None, None, None)


def parse_page_css(html_path):
    """Effective @page size/margins (named page when html/body sets `page`)."""
    size, margins, _ = _select_page_box(html_path)
    return size, margins


def parse_page_orientation(html_path):
    """Return 'landscape'/'portrait' from the effective @page size, else None."""
    _, _, orientation = _select_page_box(html_path)
    return orientation


SERVE_SCHEME = "webprint"
VENDOR_PREFIX = "_webprint/"
VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
# sha256 of vendor/paged.polyfill.js; guards against an unexpected/modified
# vendored script being injected into every page under --paged.
_RENDER_LOCK = threading.Lock()

PAGED_JS_SHA256 = "f59f361802416c770d549a647958649af2cf6601999924bc00e4f507dad5269f"


def _paged_source():
    _verify_vendor()
    with open(os.path.join(VENDOR_DIR, "paged.polyfill.js"), "r", encoding="utf-8") as f:
        return f.read()


def _verify_vendor():
    import hashlib
    path = os.path.join(VENDOR_DIR, "paged.polyfill.js")
    try:
        with open(path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
    except OSError:
        raise RenderError(f"vendored Paged.js missing at {path}") from None
    if digest != PAGED_JS_SHA256:
        raise RenderError(
            "vendored paged.polyfill.js does not match the pinned hash "
            f"({digest}); refusing to inject it")
_WEBPRINT_READY = "webprintReady"
MIME = mimetypes.MimeTypes()
for _ext, _t in {".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf",
                 ".otf": "font/otf", ".svg": "image/svg+xml", ".webp": "image/webp",
                 ".json": "application/json", ".mjs": "text/javascript"}.items():
    MIME.add_type(_t, _ext)


class SecurityPolicy:
    """Resource policy for rendering untrusted documents."""

    def __init__(self, js=False, max_doc_bytes=64 * 1024 * 1024,
                 max_asset_bytes=64 * 1024 * 1024, max_pages=10000,
                 max_total_bytes=256 * 1024 * 1024):
        self.js = js
        self.max_doc_bytes = max_doc_bytes
        self.max_asset_bytes = max_asset_bytes
        self.max_pages = max_pages
        self.max_total_bytes = max_total_bytes

    def __repr__(self):
        return (f"SecurityPolicy(js={self.js}, max_doc_mb={self.max_doc_bytes >> 20}, "
                f"max_asset_mb={self.max_asset_bytes >> 20})")


class RenderError(RuntimeError):
    pass


class RenderResult:
    __slots__ = ("path", "bytes", "load_s", "print_s", "total_s", "pages",
                 "rss_mb", "hwm_mb", "blocked_assets", "paged_ready")

    def __init__(self, path, nbytes, load_s, print_s, total_s, pages, rss_mb=None,
                 hwm_mb=None, blocked_assets=0, paged_ready=False):
        self.path, self.bytes = path, nbytes
        self.load_s, self.print_s, self.total_s = load_s, print_s, total_s
        self.pages, self.rss_mb, self.hwm_mb = pages, rss_mb, hwm_mb
        self.blocked_assets = blocked_assets
        self.paged_ready = paged_ready

    def as_dict(self):
        d = {"path": self.path, "bytes": self.bytes, "load_s": round(self.load_s, 4),
             "print_s": round(self.print_s, 4), "total_s": round(self.total_s, 4),
             "pages": self.pages, "blocked_assets": self.blocked_assets}
        if self.rss_mb is not None:
            d["rss_mb"] = round(self.rss_mb, 1)
            d["hwm_mb"] = round(self.hwm_mb, 1)
        return d


def process_rss_mb():
    rss = hwm = 0.0
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) / 1024
                elif line.startswith("VmHWM:"):
                    hwm = int(line.split()[1]) / 1024
    except OSError:
        pass
    return rss, hwm


class WebKitSession:
    """Owns one ephemeral context + view; renders documents sequentially."""

    # Custom URI schemes live on WebKitGTK's process-global default context, so
    # the handler is installed once and dispatched to whichever session is
    # currently rendering (otherwise later sessions' handlers never run).
    _scheme_installed = False
    _active = None

    def __init__(self, policy=None, user_agent=None, bundle_root=None, ready_message=None,
                 paged=False):
        self.policy = policy or SecurityPolicy()
        self.user_agent = user_agent
        # An explicit bundle_root is fixed for the session; otherwise it is
        # recomputed per render from the input path (see render()).
        self._bundle_root_fixed = os.path.realpath(bundle_root) if bundle_root else None
        self.bundle_root = self._bundle_root_fixed
        # The fork dumps the element id -> page map when this env var is set.
        # Set it at session creation so a warm WebProcess (spawned on the first
        # render) also has it; the path is stable for the session.
        self._target_pages_file = os.environ.get("WEBPRINT_TARGET_PAGES_FILE")
        self._owns_pages_dir = False
        if not self._target_pages_file:
            import tempfile
            pages_dir = tempfile.mkdtemp(prefix="wp_pages_")
            self._target_pages_file = os.path.join(pages_dir, "pages.txt")
            os.environ["WEBPRINT_TARGET_PAGES_FILE"] = self._target_pages_file
            self._owns_pages_dir = True
        self.paged = paged
        self.ready_message = ready_message or (_WEBPRINT_READY if paged else None)
        self._win = None
        self._web = None
        self._ctx = None
        self._allowed_uri = None
        self._start_print = None
        self.blocked_assets = 0
        self._extra_style = ""
        self._measure_only = False
        self._ready_received = False
        self.served_bytes = 0
        self._budget_exceeded = False
        self._main_rel = None
        self._main_path = None
        self._main_uri_name = None
        self._dead = False

    @staticmethod
    def _dispatch(request, *args):
        session = WebKitSession._active
        if session is None:
            request.finish(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(b"")),
                           0, "text/plain")
            return
        return session._serve(request, *args)

    def _on_ready(self, ucm, result):
        self._ready_received = True
        if callable(self._start_print):
            self._start_print()

    # -- setup -----------------------------------------------------------
    def _ensure(self):
        if self._web is not None:
            return
        if self.paged:
            _verify_vendor()
        # WebKitGTK 6.0: custom schemes live on the (default) WebContext; the
        # per-view isolation comes from an ephemeral NetworkSession.
        ctx = WebKit2.WebContext.get_default()
        if not WebKitSession._scheme_installed:
            ctx.register_uri_scheme(SERVE_SCHEME, WebKitSession._dispatch)
            WebKitSession._scheme_installed = True
        self._ctx = ctx

        session = WebKit2.NetworkSession.new_ephemeral()
        self._web = WebKit2.WebView(settings=self._settings(), network_session=session)
        self._web.connect("decide-policy", self._on_decide_policy)
        if (self.ready_message and self.policy.js) or self.paged:
            ucm = self._web.get_user_content_manager()
            if self.ready_message and self.policy.js:
                ucm.register_script_message_handler(self.ready_message)
                ucm.connect(f"script-message-received::{self.ready_message}", self._on_ready)
            if self.paged and self.ready_message:
                # Inject via the user content manager so a page CSP cannot
                # block the polyfill (unlike an inline <script>).
                config = (
                    "window.PagedConfig={auto:true,after:function(){try{"
                    f"window.webkit.messageHandlers.{self.ready_message}.postMessage('ready')"
                    "}catch(e){}}};")
                for source in (config, _paged_source()):
                    ucm.add_script(WebKit2.UserScript.new(
                        source,
                        WebKit2.UserContentInjectedFrames.TOP_FRAME,
                        WebKit2.UserScriptInjectionTime.END, None, None))
        self._win = Gtk.Window()
        self._win.set_child(self._web)
        self._win.set_default_size(1024, 768)
        self._win.present()

    def _settings(self):
        s = WebKit2.Settings()
        s.set_enable_javascript(self.policy.js)
        for setter, val in (
            ("set_enable_plugins", False), ("set_enable_webgl", False),
            ("set_enable_webaudio", False), ("set_enable_mediasource", False),
            ("set_enable_media", False), ("set_enable_hyperlink_auditing", False),
            ("set_enable_dns_prefetching", False), ("set_enable_offline_web_application_cache", False),
            ("set_enable_page_cache", False), ("set_enable_html5_local_storage", False),
            ("set_enable_html5_database", False), ("set_enable_smooth_scrolling", False),
            ("set_allow_file_access_from_file_urls", False),
            ("set_allow_universal_access_from_file_urls", False),
        ):
            try:
                getattr(s, setter)(val)
            except (AttributeError, TypeError):
                pass
        if self.user_agent:
            s.set_user_agent(self.user_agent)
        return s

    # -- scheme handlers -------------------------------------------------
    def _empty(self, request, mime="text/plain"):
        request.finish(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(b"")), 0, mime)

    def _inject(self, data):
        """Inject the Paged.js polyfill (when paged) and engine-generated CSS.

        The engine CSS (target-counter overrides) is appended *after* author
        rules so equal-specificity overrides win, and never before the doctype.
        """
        import re
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", data, re.I)
        charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
        try:
            s = data.decode(charset, "replace")
        except LookupError:
            charset = "utf-8"
            s = data.decode("utf-8", "replace")
        changed = False
        # Never let author HTML assert the engine's measure-only print marker.
        marker_re = r"\s+data-webprint-target-pages-only(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+))?"

        def strip_marker(match):
            return re.sub(marker_re, "", match.group(0), flags=re.I)

        stripped = re.sub(r"<[^>]+>", strip_marker, s)
        if stripped != s:
            s = stripped
            changed = True
        if self._measure_only:
            # Fork print path: dump the target page map and skip painting.
            marked, n = re.subn(r"<html\b",
                                '<html data-webprint-target-pages-only="1"', s, count=1, flags=re.I)
            if n:
                s = marked
                changed = True
        if not self.paged:
            normalized = _strip_inline_multicol_heights(s)
            if normalized != s:
                s = normalized
                changed = True
        if self._extra_style:
            style = f"<style>{self._extra_style}</style>"
            for tag in (r"</head\s*>", r"</body\s*>"):
                if re.search(tag, s, re.I):
                    s = re.sub(tag, lambda m: style + m.group(0), s, count=1, flags=re.I)
                    break
            else:
                s += style
            changed = True
        if not changed:
            return data
        return s.encode(charset, "replace")

    def _serve_file(self, request, root, rel, inject=False, exempt_budget=False):
        target = os.path.realpath(os.path.join(root, rel))
        if target != root and not target.startswith(root + os.sep):
            self.blocked_assets += 1                       # path traversal
            self._empty(request)
            return
        if not os.path.isfile(target):
            self.blocked_assets += 1
            self._empty(request)
            return
        size = os.path.getsize(target)
        is_main = bool(self._main_rel) and rel == self._main_rel
        limit = self.policy.max_doc_bytes if is_main else self.policy.max_asset_bytes
        if size > limit:
            self.blocked_assets += 1                       # oversized asset
            self._empty(request)
            return
        if not exempt_budget and self.served_bytes + size > self.policy.max_total_bytes:
            self.blocked_assets += 1                       # aggregate budget
            self._budget_exceeded = True
            self._empty(request)
            return
        self.served_bytes += size
        with open(target, "rb") as f:
            data = f.read()
        if inject and target.lower().endswith((".html", ".htm")):
            data = self._inject(data)
        mime = MIME.guess_type(target)[0] or "application/octet-stream"
        request.finish(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data)), len(data), mime)

    def _serve(self, request, *_):
        """Serve bundle files, or vendored engine assets under ``_webprint/``."""
        rel = (request.get_path() or "").lstrip("/")
        if rel.startswith(VENDOR_PREFIX):
            return self._serve_file(request, os.path.realpath(VENDOR_DIR),
                                    rel[len(VENDOR_PREFIX):], exempt_budget=True)
        if self._main_uri_name and rel == self._main_uri_name and self._main_path:
            return self._serve_file(request, os.path.dirname(self._main_path),
                                    os.path.basename(self._main_path),
                                    inject=True)
        if self.bundle_root is None:
            self.blocked_assets += 1
            self._empty(request)
            return
        return self._serve_file(request, self.bundle_root, rel)

    def _on_decide_policy(self, webview, decision, dtype):
        if dtype == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri() if action else None
            if self._allowed_uri and uri == self._allowed_uri:
                decision.use()
            else:
                decision.ignore()
            return True
        if dtype == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            return True
        return False

    # -- render ----------------------------------------------------------
    def render(self, html_path, out_pdf, base_uri=None, page_size=None,
               margin_mm=None, timeout=60, dpi=None):
        with _RENDER_LOCK:
            return self._render_document(html_path, out_pdf, base_uri, page_size,
                                         margin_mm, timeout, dpi)

    def _render_document(self, html_path, out_pdf, base_uri=None, page_size=None,
                         margin_mm=None, timeout=60, dpi=None):
        """Render a document. When it uses target-counter(attr(href), page), do a
        two-pass render: resolve the id -> page map, then inject per-anchor
        content overrides (WebKit cannot resolve it in layout)."""
        deadline = time.monotonic() + timeout
        # Paged.js handles fragmentation itself; only normalise the native path.
        multicol_style = ""
        if not self.paged:
            css = _load_print_css(html_path)
            if css:
                multicol_style = _multicol_height_overrides(css)
        self._extra_style = multicol_style
        if not base_uri:
            try:
                try:
                    from . import target_counter
                except ImportError:
                    import target_counter
                # Do not read the whole document before the size cap is applied
                # (the canonical error is raised by _render_once).
                if os.path.getsize(html_path) <= self.policy.max_doc_bytes:
                    with open(html_path, encoding="utf-8", errors="replace") as f:
                        html_text = f.read()
                    pseudo = (target_counter.find_pseudo(html_text)
                              if target_counter.uses_target_counter(html_text) else None)
                else:
                    pseudo = None
            except OSError:
                pseudo = None
                target_counter = None
            if pseudo:
                import tempfile
                started = time.perf_counter()
                first_dir = tempfile.mkdtemp(prefix="wp_tc1_")
                try:
                    # The dump path was fixed at session creation, so it works
                    # even when the WebProcess was spawned by an earlier render.
                    self._measure_only = True
                    try:
                        first = self._render_once(html_path, os.path.join(first_dir, "out.pdf"),
                                                  base_uri, page_size, margin_mm,
                                                  max(1, int(deadline - time.monotonic())), dpi)
                    finally:
                        self._measure_only = False
                    page_map = target_counter.read_page_map(self._target_pages_file)
                finally:
                    shutil.rmtree(first_dir, ignore_errors=True)
                # F9: don't silently emit placeholders if the page map is missing.
                if target_counter.href_targets(html_text) and not page_map:
                    raise RenderError("could not resolve target-counter (page map unavailable)")
                overrides = target_counter.build_overrides(html_text, page_map, pseudo)
                if overrides:
                    # Pass 2 reuses the loaded page: inject the overrides as a
                    # user style sheet and print again instead of reloading the
                    # document. A reload would re-serve and re-parse the HTML
                    # for no benefit (the DOM is unchanged apart from the
                    # generated ::after content).
                    eff_size, eff_margins, eff_orientation = self._page_params(
                        html_path, base_uri, page_size, margin_mm)
                    try:
                        res = self._print_loaded(
                            out_pdf, eff_size, eff_margins, eff_orientation, dpi,
                            max(1, int(deadline - time.monotonic())), overrides)
                    finally:
                        self._extra_style = ""
                    res.load_s = first.load_s
                    res.print_s = first.print_s + res.print_s
                    res.total_s = time.perf_counter() - started
                    return res
        try:
            return self._render_once(html_path, out_pdf, base_uri, page_size,
                                     margin_mm, max(1, int(deadline - time.monotonic())), dpi)
        finally:
            self._extra_style = ""

    @staticmethod
    def _page_params(html_path, base_uri, page_size, margin_mm):
        """Effective page size/margins/orientation for a document."""
        eff_size, eff_margins = page_size, margin_mm
        eff_orientation = None
        if not base_uri:
            p_size, p_margins = parse_page_css(html_path)
            if eff_size is None:
                eff_size = p_size
            if eff_margins is None:
                eff_margins = p_margins
            eff_orientation = parse_page_orientation(html_path)
        return eff_size, eff_margins, eff_orientation

    def _render_once(self, html_path, out_pdf, base_uri=None, page_size=None,
                     margin_mm=None, timeout=60, dpi=None):
        if self._dead:
            self._reset_view()
            self._dead = False
        self._ensure()
        WebKitSession._active = self
        out_pdf = os.path.abspath(out_pdf)
        if os.path.exists(out_pdf):
            os.remove(out_pdf)
        self.blocked_assets = 0
        self._ready_received = False
        self.served_bytes = 0
        self._budget_exceeded = False

        if not base_uri:
            if not os.path.isfile(html_path):
                raise RenderError(f"input not found: {html_path}")
            size = os.path.getsize(html_path)
            if size > self.policy.max_doc_bytes:
                raise RenderError(f"document exceeds size limit ({size} > {self.policy.max_doc_bytes} bytes)")

        if base_uri:
            uri = self._allowed_uri = base_uri
            # Never serve stale webprint:// content from a previous local job.
            self.bundle_root = self._bundle_root_fixed
        else:
            if self._bundle_root_fixed is not None:
                self.bundle_root = self._bundle_root_fixed
            else:
                self.bundle_root = os.path.realpath(os.path.dirname(os.path.abspath(html_path)))
            self._main_rel = os.path.basename(html_path)
            self._main_path = os.path.abspath(html_path)
            self._main_uri_name = "__webprint_doc__.html"
            uri = self._allowed_uri = f"{SERVE_SCHEME}://local/{self._main_uri_name}"

        eff_size, eff_margins, eff_orientation = self._page_params(
            html_path, base_uri, page_size, margin_mm)

        loop = GLib.MainLoop()
        st = {"t0": time.perf_counter(), "t_load": None, "error": None,
              "printed": False, "fb_tid": None}

        def stop():
            if loop.is_running():
                loop.quit()

        def on_failed(wv, event, failed_uri, err):
            st["error"] = f"load failed ({failed_uri}): {err.message}"
            stop()

        def start_print():
            if st["printed"]:
                return
            st["printed"] = True
            st["t_load"] = time.perf_counter()
            op = WebKit2.PrintOperation.new(self._web)
            settings = Gtk.PrintSettings()
            settings.set("printer", "Print to File")
            settings.set("output-uri", pathlib.Path(out_pdf).as_uri())
            settings.set("output-file-format", "pdf")
            if dpi:
                settings.set_resolution(int(dpi))
                settings.set_resolution_xy(int(dpi), int(dpi))
            op.set_print_settings(settings)
            if eff_size or eff_margins is not None or eff_orientation:
                op.set_page_setup(self._page_setup(eff_size, eff_margins, eff_orientation))
            op.connect("finished", lambda *a: stop())
            op.connect("failed", lambda o, e: (st.__setitem__("error", e.message), stop()))
            st["op"] = op
            op.print_()

        def on_load(wv, event):
            if event != WebKit2.LoadEvent.FINISHED:
                return
            if self.ready_message and self.policy.js:
                # wait for the page (e.g. Paged.js) to signal completion
                if st["fb_tid"] is not None:
                    GLib.source_remove(st["fb_tid"])
                st["fb_tid"] = GLib.timeout_add_seconds(
                    max(1, timeout - 1),
                    lambda: (start_print(), st.__setitem__("fb_tid", None), False)[-1])
            else:
                start_print()

        def on_timeout():
            st["error"] = st["error"] or f"timeout after {timeout}s"
            # Abort the load/print, not just the wait, so a hung page cannot
            # wedge the (warm) process or leave a partial PDF behind.
            try:
                self._web.stop_loading()
            except Exception:  # noqa: BLE001
                pass
            if st.get("op"):
                try:
                    st["op"].cancel()
                except Exception:  # noqa: BLE001
                    pass
            try:
                self._web.terminate_web_process()   # kill a hung JS loop
            except Exception:  # noqa: BLE001
                pass
            self._dead = True
            stop()
            return False

        handlers = [self._web.connect("load-failed", on_failed),
                    self._web.connect("load-changed", on_load)]
        self._start_print = start_print
        tid = GLib.timeout_add_seconds(timeout, on_timeout)
        try:
            self._web.load_uri(uri)
            loop.run()
        finally:
            if WebKitSession._active is self:
                WebKitSession._active = None
            self._start_print = None
            GLib.source_remove(tid)
            if st["fb_tid"] is not None:
                GLib.source_remove(st["fb_tid"])
                st["fb_tid"] = None
            for hid in handlers:
                self._web.disconnect(hid)

        total = time.perf_counter() - st["t0"]
        if st["error"]:
            if os.path.exists(out_pdf):
                try:
                    os.remove(out_pdf)
                except OSError:
                    pass
            raise RenderError(st["error"])
        if self._budget_exceeded:
            if os.path.exists(out_pdf):
                try:
                    os.remove(out_pdf)
                except OSError:
                    pass
            raise RenderError(f"asset budget exceeded ({self.served_bytes} bytes)")
        pages = _count_pages(out_pdf)
        if self.policy.max_pages and pages < 0:
            raise RenderError("could not determine page count")
        if self.policy.max_pages and pages > self.policy.max_pages:
            try:
                os.remove(out_pdf)
            except OSError:
                pass
            raise RenderError(f"page limit exceeded ({pages} > {self.policy.max_pages})")
        if not os.path.exists(out_pdf):
            raise RenderError("no PDF produced")
        rss, hwm = process_rss_mb()
        load_s = (st["t_load"] - st["t0"]) if st["t_load"] else total
        print_s = (total - load_s) if st["t_load"] else 0.0
        return RenderResult(out_pdf, os.path.getsize(out_pdf), load_s, print_s,
                            total, pages, rss, hwm,
                            blocked_assets=self.blocked_assets,
                            paged_ready=self._ready_received)

    def _print_loaded(self, out_pdf, page_size, margin_mm, orientation, dpi,
                      timeout, extra_css=""):
        """Print the already-loaded document again, optionally with extra CSS
        injected as a user style sheet. Used by the target-counter second pass:
        avoids reloading/re-serving/re-parsing the document."""
        if self._dead:
            self._reset_view()
            self._dead = False
        self._ensure()
        WebKitSession._active = self
        out_pdf = os.path.abspath(out_pdf)
        if os.path.exists(out_pdf):
            os.remove(out_pdf)

        loop = GLib.MainLoop()
        st = {"t0": time.perf_counter(), "error": None}

        def stop():
            if loop.is_running():
                loop.quit()

        op = WebKit2.PrintOperation.new(self._web)
        settings = Gtk.PrintSettings()
        settings.set("printer", "Print to File")
        settings.set("output-uri", pathlib.Path(out_pdf).as_uri())
        settings.set("output-file-format", "pdf")
        if dpi:
            settings.set_resolution(int(dpi))
            settings.set_resolution_xy(int(dpi), int(dpi))
        op.set_print_settings(settings)
        if page_size or margin_mm is not None or orientation:
            op.set_page_setup(self._page_setup(page_size, margin_mm, orientation))
        op.connect("finished", lambda *a: stop())
        op.connect("failed", lambda o, e: (st.__setitem__("error", e.message), stop()))
        st["op"] = op

        def on_timeout():
            st["error"] = st["error"] or f"timeout after {timeout}s"
            try:
                op.cancel()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._web.terminate_web_process()
            except Exception:  # noqa: BLE001
                pass
            self._dead = True
            stop()
            return False

        ucm = self._web.get_user_content_manager()
        sheet = None
        if extra_css:
            sheet = WebKit2.UserStyleSheet.new(
                extra_css, WebKit2.UserContentInjectedFrames.TOP_FRAME,
                WebKit2.UserStyleLevel.USER, None, None)
            ucm.add_style_sheet(sheet)

        tid = GLib.timeout_add_seconds(timeout, on_timeout)
        started = [False]
        sid = [None]

        def start():
            sid[0] = None
            if not started[0]:
                started[0] = True
                op.print_()
            return False

        # Give the style sheet a main-loop turn to trigger style recalc before
        # printing when overrides were injected.
        if extra_css:
            sid[0] = GLib.idle_add(start)
        else:
            start()
        try:
            loop.run()
        finally:
            if sid[0] is not None:
                GLib.source_remove(sid[0])
            GLib.source_remove(tid)
            if sheet is not None:
                try:
                    ucm.remove_style_sheet(sheet)
                except Exception:  # noqa: BLE001
                    pass
            if WebKitSession._active is self:
                WebKitSession._active = None

        total = time.perf_counter() - st["t0"]
        if st["error"]:
            if os.path.exists(out_pdf):
                try:
                    os.remove(out_pdf)
                except OSError:
                    pass
            raise RenderError(st["error"])
        if self._budget_exceeded:
            if os.path.exists(out_pdf):
                try:
                    os.remove(out_pdf)
                except OSError:
                    pass
            raise RenderError(f"asset budget exceeded ({self.served_bytes} bytes)")
        pages = _count_pages(out_pdf)
        if self.policy.max_pages and pages < 0:
            raise RenderError("could not determine page count")
        if self.policy.max_pages and pages > self.policy.max_pages:
            try:
                os.remove(out_pdf)
            except OSError:
                pass
            raise RenderError(f"page limit exceeded ({pages} > {self.policy.max_pages})")
        if not os.path.exists(out_pdf):
            raise RenderError("no PDF produced")
        rss, hwm = process_rss_mb()
        return RenderResult(out_pdf, os.path.getsize(out_pdf), 0.0, total, total,
                            pages, rss, hwm,
                            blocked_assets=self.blocked_assets,
                            paged_ready=self._ready_received)

    @staticmethod
    def _page_setup(page_size, margins, orientation=None):
        """margins: None, a float (uniform mm), or a dict mm per side."""
        setup = Gtk.PageSetup()
        if orientation == "landscape":
            setup.set_orientation(Gtk.PageOrientation.LANDSCAPE)
        elif orientation == "portrait":
            setup.set_orientation(Gtk.PageOrientation.PORTRAIT)
        if isinstance(page_size, (list, tuple)):
            w_mm, h_mm = page_size
            setup.set_paper_size(Gtk.PaperSize.new_custom(
                "webprint", "webprint", w_mm, h_mm, Gtk.Unit.MM))
        elif page_size:
            paper = Gtk.PaperSize.new(PAGE_SIZES.get(page_size.upper(), page_size))
            if paper is None:
                raise RenderError(f"unknown page size: {page_size}")
            setup.set_paper_size(paper)
        if margins is not None:
            if isinstance(margins, (int, float)):
                margins = {"top": margins, "bottom": margins,
                           "left": margins, "right": margins}
            for side in ("top", "bottom", "left", "right"):
                if side in margins:
                    getattr(setup, f"set_{side}_margin")(
                        float(margins[side]), Gtk.Unit.MM)
        return setup

    def _reset_view(self):
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._win = self._web = None

    def reset(self):
        if self._web is not None:
            try:
                self._web.stop_loading()
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        if getattr(self, "_owns_pages_dir", False):
            shutil.rmtree(os.path.dirname(self._target_pages_file), ignore_errors=True)
            if os.environ.get("WEBPRINT_TARGET_PAGES_FILE") == self._target_pages_file:
                os.environ.pop("WEBPRINT_TARGET_PAGES_FILE", None)
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._win = self._web = self._ctx = None


class WebKitEngine:
    """Single-document convenience API; holds a session for repeated renders."""

    def __init__(self, js=False, timeout=60, base_uri=None, page_size=None,
                 margin_mm=None, user_agent=None, policy=None, bundle_root=None, dpi=None,
                 ready_message=None, paged=False):
        self.timeout = timeout
        self.paged = paged
        self.ready_message = ready_message
        self.base_uri = base_uri
        self.page_size = page_size
        self.margin_mm = margin_mm
        self.user_agent = user_agent
        self.policy = policy or SecurityPolicy(js=js or paged)
        if paged:
            self.policy.js = True               # Paged.js requires JS
        self.bundle_root = bundle_root
        self.dpi = dpi
        self._session = None

    def render(self, html_path, out_pdf, timeout=None):
        if self._session is None:
            self._session = WebKitSession(policy=self.policy, user_agent=self.user_agent,
                                          bundle_root=self.bundle_root,
                                          ready_message=self.ready_message, paged=self.paged)
        return self._session.render(html_path, out_pdf, base_uri=self.base_uri,
                                    page_size=self.page_size, margin_mm=self.margin_mm,
                                    timeout=timeout or self.timeout, dpi=self.dpi)

    def close(self):
        if self._session is not None:
            self._session.close()
            self._session = None


def _count_pages(pdf_path):
    try:
        out = subprocess.run(["pdfinfo", pdf_path], capture_output=True, text=True,
                             timeout=10).stdout
        m = re.search(r"^Pages:\s+(\d+)", out, re.M)
        if m:
            return int(m.group(1))
    except Exception:  # noqa: BLE001
        pass
    try:
        from pypdf import PdfReader
        return len(PdfReader(pdf_path).pages)
    except Exception:  # noqa: BLE001
        return -1
