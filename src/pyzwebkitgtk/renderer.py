"""Headless HTML -> PDF print engine on ZWebKitGTK."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
import threading
import weakref
import time
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlsplit

from . import target_counter
from .page import PageSetup
from .printing import PrintError, PrintTimeout, print_to_pdf
from .runtime import load

# Upper bound for each step after a job: loading about:blank, then clearing
# website data (so up to twice this in all).
RESET_TIMEOUT_S = 5.0


class RenderError(RuntimeError):
    """A document could not be rendered."""


@dataclass(frozen=True)
class Policy:
    """Resource policy for documents.

    ``javascript``: run page scripts (off by default). ``allowed_origins``: when
    set, only loads from these origins (``scheme://host[:port]``) plus ``data:``,
    ``blob:`` and ``about:`` URLs are allowed, enforced with a WebKit content
    filter; the document's own origin must be listed. ``timeout``: seconds per
    render (load + print); on expiry the web process is killed. ``max_pages``:
    reject longer output (requires ``pypdf``).
    """

    javascript: bool = False
    allowed_origins: tuple[str, ...] | None = None
    timeout: float = 60.0
    max_pages: int | None = None

    def __post_init__(self):
        if not (isinstance(self.timeout, (int, float)) and math.isfinite(self.timeout)
                and self.timeout > 0):
            raise ValueError(f"Policy.timeout must be a finite number > 0: {self.timeout!r}")
        if self.max_pages is not None and not (isinstance(self.max_pages, int)
                                               and self.max_pages >= 1):
            raise ValueError(f"Policy.max_pages must be None or an int >= 1: {self.max_pages!r}")


@dataclass
class RenderResult:
    path: str
    pages: int | None
    load_s: float
    print_s: float
    total_s: float


_NAVIGATED_AWAY = "the document navigated away before it finished loading (navigation refused)"
_LOAD_CANCELLED = ("the document's loads were cancelled before it finished loading "
                   "(a navigation it started, or window.stop())")


def _timeout_quit(loop, state):
    # A fired timeout source is gone: record it, so it is not removed again.
    state["timed_out"] = True
    loop.quit()
    return False


class Renderer:
    """Renders documents to PDF with one reusable (warm) WebView.

    Use from a single thread (the GTK main thread); for parallelism run one
    renderer per process. ``target_counter``: ``"auto"`` resolves
    ``target-counter(attr(href), page)`` when the document's HTML uses it,
    ``True`` looks for it in the style sheets whatever the HTML says, ``False``
    turns it off.
    """

    def __init__(self, policy: Policy | None = None, *, page_setup: PageSetup | None = None,
                 css_page_size: bool = True, target_counter: str | bool = "auto",
                 dpi: int | None = None, user_agent: str | None = None,
                 ready_message: str | None = None) -> None:
        self.policy = policy or Policy()
        if ready_message and not self.policy.javascript:
            raise ValueError("ready_message requires Policy(javascript=True)")
        if target_counter not in ("auto", True, False):
            raise ValueError("target_counter must be 'auto', True or False")
        if self.policy.max_pages and not _have_pypdf():
            raise ValueError("Policy.max_pages requires pypdf (pip install 'pyzwebkitgtk[pdf]')")
        self.page_setup = page_setup or PageSetup()
        self.css_page_size = css_page_size
        self.target_counter = target_counter
        self.dpi = dpi
        self.user_agent = user_agent
        self.ready_message = ready_message
        self._filter_rules = (origin_filter_rules(self.policy.allowed_origins)
                              if self.policy.allowed_origins is not None else None)
        self._thread = threading.get_ident()
        self._tmpdir = None           # measure PDF, filter store (not visible to the sandbox)
        self._map_dir = None          # page maps (this renderer's sandbox grant)
        self._web_context = None
        self._busy = False
        self._closed = False
        self._rt = None
        self._network_session = None
        self._content_filter = None
        self._view = None
        self._window = None
        self._ucm = None
        self._job = None
        self._resetting = False

    # -- public API ------------------------------------------------------
    def render_url(self, url: str, out: str | os.PathLike, *,
                   page_setup: PageSetup | None = None) -> RenderResult:
        """Load ``url`` and print it to the PDF file ``out``."""
        return self._render(lambda view: view.load_uri(url), out, None, page_setup)

    def render_html(self, html: str, out: str | os.PathLike, *, base_uri: str | None = None,
                    page_setup: PageSetup | None = None) -> RenderResult:
        """Print the HTML string ``html``; relative URLs resolve against ``base_uri``."""
        return self._render(lambda view: view.load_html(html, base_uri), out, html, page_setup)

    def close(self) -> None:
        if self._busy:
            raise RuntimeError("Renderer: close() during a render")
        if self._window is not None:
            self._window.destroy()
        self._window = self._view = self._ucm = self._web_context = None
        for path in (self._tmpdir, self._map_dir):
            if path:
                shutil.rmtree(path, ignore_errors=True)
        self._closed = True

    def __enter__(self) -> Renderer:
        return self

    def __exit__(self, *exc):
        self.close()

    # -- render ----------------------------------------------------------
    def _render(self, start_load, out, html_text, page_setup):
        if self._closed:
            raise RuntimeError("Renderer is closed")
        if threading.get_ident() != self._thread:
            raise RuntimeError("Renderer must be used from the thread that created it")
        if self._busy:
            raise RuntimeError("Renderer: a render is already in progress")
        self._busy = True
        try:
            return self._render_job(start_load, out, html_text, page_setup)
        finally:
            self._busy = False

    def _render_job(self, start_load, out, html_text, page_setup):
        out = os.path.abspath(os.fspath(out))
        deadline = time.monotonic() + self.policy.timeout
        started = time.perf_counter()
        view = self._ensure_view()
        try:
            self._load(view, start_load, deadline)
            loaded = time.perf_counter()

            if self.target_counter is not False and html_text is None:
                html_text = self._main_resource_text(view, deadline)
            two_pass = self.target_counter is not False and bool(html_text) and (
                self.target_counter is True or target_counter.uses_target_counter(html_text))
            options = {"page_setup": page_setup or self.page_setup,
                       "css_page_size": self.css_page_size, "dpi": self.dpi}
            try:
                if two_pass:
                    self._print_two_pass(view, out, html_text, options, deadline)
                else:
                    print_to_pdf(view, out, timeout=_remaining(deadline), **options)
            except PrintTimeout as exc:
                self._discard_view()
                raise RenderError(f"timeout after {self.policy.timeout}s") from exc
            except PrintError as exc:
                self._discard_view()
                raise RenderError(str(exc)) from exc
            printed = time.perf_counter()
        finally:
            self._job = None
            self._blank()

        pages = count_pages(out) if _have_pypdf() else None
        if self.policy.max_pages and pages is not None and pages > self.policy.max_pages:
            os.remove(out)
            raise RenderError(f"page limit exceeded ({pages} > {self.policy.max_pages})")
        finished = time.perf_counter()
        return RenderResult(out, pages, loaded - started, printed - loaded, finished - started)

    def _check_deadline(self, deadline):
        if time.monotonic() >= deadline:
            raise RenderError(f"timeout after {self.policy.timeout}s")

    def _print_two_pass(self, view, out, html_text, options, deadline):
        page_map_file = os.path.join(self._map_dir, "target-pages.txt")
        measure_pdf = os.path.join(self._tmpdir, "measure.pdf")
        if os.path.exists(page_map_file):
            os.remove(page_map_file)
        # The document's own rules read the number from a custom property, so
        # the author cascade decides which content applies.
        changed = self._isolated_eval(view, target_counter.REWRITE_SCRIPT, deadline,
                                      "rewriting target-counter").to_int32()
        if not changed:
            # No rule reads a page number: nothing to measure.
            print_to_pdf(view, out, timeout=_remaining(deadline), **options)
            return
        sheet = self._user_sheet(target_counter.PLACEHOLDER_SHEET)
        self._ucm.add_style_sheet(sheet)
        try:
            print_to_pdf(view, measure_pdf, timeout=_remaining(deadline), measure_only=True,
                         target_pages_file=page_map_file, **options)
            os.remove(measure_pdf)
            if not os.path.exists(page_map_file):
                raise RenderError("target-counter: the web process wrote no page map "
                                  "(not ZWebKitGTK, or its sandbox cannot write the map "
                                  "directory)")
            self._check_deadline(deadline)
            try:
                page_map = target_counter.read_page_map(page_map_file)
            finally:
                os.remove(page_map_file)      # nothing of this job stays in the sandbox grant
            self._check_deadline(deadline)
            try:
                overrides = target_counter.build_overrides(html_text, page_map)
                many = overrides.count("\n") > target_counter.MAX_FAST_RULES
                if many:
                    script = target_counter.build_number_script(html_text, page_map)
            except ValueError as exc:
                raise RenderError(f"target-counter: {exc}") from None
            self._check_deadline(deadline)
            if many:
                self._isolated_eval(view, script, deadline, "numbering target-counter links")
            else:
                self._ucm.remove_style_sheet(sheet)
                sheet = self._user_sheet(overrides)
                self._ucm.add_style_sheet(sheet)
            print_to_pdf(view, out, timeout=_remaining(deadline), **options)
        finally:
            if self._ucm is not None:
                self._ucm.remove_style_sheet(sheet)

    def _user_sheet(self, text):
        WebKit = self._rt.WebKit
        return WebKit.UserStyleSheet.new(text, WebKit.UserContentInjectedFrames.TOP_FRAME,
                                         WebKit.UserStyleLevel.USER, None, None)

    # -- loading ---------------------------------------------------------
    def _load(self, view, start_load, deadline):
        rt = self._rt
        loop = rt.GLib.MainLoop()
        job = self._job = {"committed": False, "loaded": False, "ready": not self.ready_message,
                           "error": None, "timed_out": False, "wake": None}

        def check_done():
            if job["error"] or (job["loaded"] and job["ready"]):
                loop.quit()

        def on_timeout():
            job["timed_out"] = True
            loop.quit()
            return False

        job["wake"] = check_done
        timer = rt.GLib.timeout_add(max(1, int(_remaining(deadline) * 1000)), on_timeout)
        try:
            start_load(view)
            loop.run()
        finally:
            job["wake"] = None
            if not job["timed_out"]:
                rt.GLib.source_remove(timer)
        if job["timed_out"]:
            self._job = None
            self._discard_view()
            what = "ready message" if job["loaded"] else "load"
            raise RenderError(f"timeout after {self.policy.timeout}s waiting for {what}")
        if job["error"]:
            self._job = None
            raise RenderError(job["error"])
        resource = view.get_main_resource()
        response = resource.get_response() if resource else None
        status = response.get_status_code() if response else 0
        if status >= 400:
            self._job = None
            raise RenderError(f"HTTP {status} for {view.get_uri()}")
        if not self._isolated_eval(view, "performance.timing.loadEventStart > 0", deadline,
                                   "checking the document's load").to_boolean():
            # A navigation a script started while the document was parsed
            # stopped the parser; WebKit still reports it loaded, minus the rest.
            self._job = None
            raise RenderError(_NAVIGATED_AWAY)

    def _isolated_eval(self, view, script, deadline, doing):
        """The result (a JSC value) of ``script`` evaluated in the document."""
        rt = self._rt
        loop = rt.GLib.MainLoop()
        state = {"timed_out": False}

        def on_result(v, task):
            try:
                state["value"] = v.evaluate_javascript_finish(task)
            except Exception as exc:  # noqa: BLE001 - GLib.Error
                state["error"] = str(exc)    # not the exception: its traceback keeps frames alive
            loop.quit()

        # In a script world of its own: the document cannot reach it, and it
        # runs with the document's JavaScript off too.
        view.evaluate_javascript(script, -1, "pyzwebkitgtk", None, None, on_result)
        timer = rt.GLib.timeout_add(max(1, int(_remaining(deadline) * 1000)),
                                    _timeout_quit, loop, state)
        loop.run()
        if state["timed_out"]:
            self._job = None
            self._discard_view()
            raise RenderError(f"timeout after {self.policy.timeout}s {doing}")
        rt.GLib.source_remove(timer)
        if "error" in state:
            self._job = None
            raise RenderError(f"{doing} failed: {state['error']}")
        return state["value"]

    def _on_load_changed(self, view, event):
        job = self._job
        if job is None:
            return
        WebKit = self._rt.WebKit
        if event == WebKit.LoadEvent.STARTED and job["committed"]:
            # Navigation lock: a new main-frame load (meta refresh, script,
            # link) after the job's document committed is stopped; the
            # committed document stays. Before that document finished loading,
            # the navigation has cancelled its pending loads: fail rather than
            # print it with content missing.
            job["nav_blocked"] = True
            view.stop_loading()
            if not job["loaded"] and job["error"] is None:
                job["error"] = _NAVIGATED_AWAY
                self._wake(job)
        elif event == WebKit.LoadEvent.COMMITTED:
            job["committed"] = True
        elif event == WebKit.LoadEvent.FINISHED and job["committed"]:
            job["loaded"] = True
            self._wake(job)

    def _on_load_failed(self, _view, _event, uri, error):
        job = self._job
        if job is None or job.get("nav_blocked"):     # the load we stopped
            return False
        WebKit = self._rt.WebKit
        if job["committed"] and error.matches(WebKit.NetworkError.quark(),
                                              WebKit.NetworkError.CANCELLED):
            # A navigation started while the committed document was still
            # loading cancelled that load (the document itself or its
            # subresources): printing it would silently drop content.
            job["nav_blocked"] = True
            if job["error"] is None:
                job["error"] = _LOAD_CANCELLED
                self._wake(job)
            return False
        if not job["loaded"] and job["error"] is None:
            job["error"] = f"load failed ({uri}): {error.message}"
            self._wake(job)
        return False

    def _on_terminated(self, _view, reason):
        job = self._job
        if job is not None and job["error"] is None:
            job["error"] = f"web process terminated ({reason.value_nick})"
            self._wake(job)

    def _on_ready_message(self, *_):
        job = self._job
        if job is not None and job["committed"]:   # ignore the previous page's messages
            job["ready"] = True
            self._wake(job)

    @staticmethod
    def _wake(job):
        if job["wake"]:
            job["wake"]()

    def _main_resource_text(self, view, deadline):
        resource = view.get_main_resource()
        if resource is None:
            return None
        rt = self._rt
        loop = rt.GLib.MainLoop()
        result = {}

        def on_data(res, task):
            try:
                result["data"] = res.get_data_finish(task)
            except Exception as exc:  # noqa: BLE001 - GLib.Error
                result["error"] = str(exc)    # not the exception: its traceback keeps frames alive
            loop.quit()

        resource.get_data(None, on_data)
        timer = rt.GLib.timeout_add(max(1, int(_remaining(deadline) * 1000)), loop.quit)
        loop.run()
        if not result:
            self._discard_view()
            raise RenderError(f"timeout after {self.policy.timeout}s reading the document")
        rt.GLib.source_remove(timer)
        if "error" in result:
            if self.target_counter is True:
                raise RenderError(f"cannot read the document for target-counter: {result['error']}")
            return None
        return decode_html(bytes(result["data"]), _response_charset(resource.get_response()))

    # -- view ------------------------------------------------------------
    def _ensure_view(self):
        if self._view is not None:
            return self._view
        rt = self._rt = self._rt or load()
        WebKit = rt.WebKit
        if self._web_context is None:
            # Own web context: its sandbox grant (set before its first web
            # process) holds only this renderer's page maps.
            self._map_dir = tempfile.mkdtemp(prefix="pyzwebkitgtk-maps-")
            weakref.finalize(self, shutil.rmtree, self._map_dir, True)    # if never closed
            self._web_context = WebKit.WebContext()
            self._web_context.add_path_to_sandbox(self._map_dir, False)
        if self._tmpdir is None:
            self._tmpdir = tempfile.mkdtemp(prefix="pyzwebkitgtk-renderer-")
            weakref.finalize(self, shutil.rmtree, self._tmpdir, True)
        if self._network_session is None:
            self._network_session = WebKit.NetworkSession.new_ephemeral()
        self._ucm = WebKit.UserContentManager()
        if self._filter_rules is not None:
            self._ucm.add_filter(self._compile_filter())
        if self.ready_message:
            self._ucm.register_script_message_handler(self.ready_message, None)
            self._ucm.connect(f"script-message-received::{self.ready_message}",
                              self._on_ready_message)
        view = WebKit.WebView(settings=self._settings(), network_session=self._network_session,
                              web_context=self._web_context, user_content_manager=self._ucm)
        view.connect("decide-policy", self._decide_policy)
        view.connect("load-changed", self._on_load_changed)
        view.connect("load-failed", self._on_load_failed)
        view.connect("web-process-terminated", self._on_terminated)
        window = rt.Gtk.Window()
        window.set_child(view)
        window.set_default_size(1024, 768)
        window.present()
        self._view, self._window = view, window
        return view

    def _settings(self):
        s = self._rt.WebKit.Settings()
        s.set_enable_javascript(self.policy.javascript)
        s.set_default_charset("utf-8")      # documents without a declared charset
        s.set_enable_webgl(False)
        s.set_enable_webaudio(False)
        s.set_enable_media(False)
        s.set_enable_mediasource(False)
        s.set_enable_page_cache(False)
        s.set_enable_html5_local_storage(False)
        s.set_enable_html5_database(False)
        s.set_allow_file_access_from_file_urls(False)
        s.set_allow_universal_access_from_file_urls(False)
        if self.user_agent:
            s.set_user_agent(self.user_agent)
        return s

    def _compile_filter(self):
        if self._content_filter is not None:
            return self._content_filter
        rt = self._rt
        store = rt.WebKit.UserContentFilterStore.new(os.path.join(self._tmpdir, "filters"))
        loop = rt.GLib.MainLoop()
        result = {}

        def on_saved(store_, task):
            try:
                result["filter"] = store_.save_finish(task)
            except Exception as exc:  # noqa: BLE001 - GLib.Error
                result["error"] = str(exc)    # not the exception: its traceback keeps frames alive
            loop.quit()

        source = rt.GLib.Bytes.new(json.dumps(self._filter_rules).encode())
        store.save("allowed-origins", source, None, on_saved)
        loop.run()
        if "error" in result:
            raise RenderError(f"invalid allowed_origins filter: {result['error']}")
        self._content_filter = result["filter"]
        return self._content_filter

    def _decide_policy(self, _view, decision, decision_type):
        WebKit = self._rt.WebKit
        if decision_type == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION:
            decision.ignore()
            return True
        if decision_type == WebKit.PolicyDecisionType.NAVIGATION_ACTION and self._job is None:
            # Between jobs nothing navigates; while resetting, only to about:blank.
            uri = decision.get_navigation_action().get_request().get_uri()
            if not (self._resetting and uri == "about:blank"):
                decision.ignore()
                return True
        if decision_type == WebKit.PolicyDecisionType.RESPONSE:
            # Never download: refuse attachments and types WebKit cannot show.
            response = decision.get_response()
            headers = response.get_http_headers()
            disposition = (headers.get_one("Content-Disposition") or "") if headers else ""
            if (not decision.is_mime_type_supported()
                    or disposition.strip().lower().startswith("attachment")):
                decision.ignore()
                return True
        return False

    def _blank(self):
        """Reset after a job: replace the finished document with about:blank, so
        nothing from it (scripts, timers, meta refresh) runs between jobs or into
        the next one, and clear the session's website data (cookies, caches,
        storage), so nothing reaches the next document."""
        try:
            self._load_blank()
        finally:
            self._clear_website_data()

    def _load_blank(self):
        view = self._view
        if view is None:
            return
        rt = self._rt
        loop = rt.GLib.MainLoop()
        state = {"done": False, "blank": False, "timed_out": False}

        # Done when about:blank commits and finishes, or when its load fails (a
        # navigation the document starts can cancel it). A FINISHED before the
        # commit is a stale event from a load stopped during the job.
        def on_changed(view_, event):
            if event == rt.WebKit.LoadEvent.COMMITTED:
                state["blank"] = view_.get_uri() == "about:blank"
            elif event == rt.WebKit.LoadEvent.FINISHED and state["blank"]:
                state["done"] = True
                loop.quit()

        def on_failed(_view, _event, uri, _error):
            if uri == "about:blank":
                state["done"] = True
                loop.quit()
            return False

        handlers = [view.connect("load-changed", on_changed), view.connect("load-failed", on_failed)]
        timer = rt.GLib.timeout_add(int(RESET_TIMEOUT_S * 1000), _timeout_quit, loop, state)
        self._resetting = True
        try:
            view.load_uri("about:blank")
            if not state["done"]:
                loop.run()
        finally:
            self._resetting = False
            for handler in handlers:
                view.disconnect(handler)
            if not state["timed_out"]:
                rt.GLib.source_remove(timer)
        if not state["blank"]:
            self._discard_view()

    def _clear_website_data(self):
        if self._network_session is None:
            return
        rt = self._rt
        manager = self._network_session.get_website_data_manager()
        loop = rt.GLib.MainLoop()
        state = {"done": False, "cleared": False, "timed_out": False}

        def on_cleared(manager_, task):
            try:
                state["cleared"] = manager_.clear_finish(task)
            except rt.GLib.Error:
                pass
            finally:
                state["done"] = True
                loop.quit()

        manager.clear(rt.WebKit.WebsiteDataTypes.ALL, 0, None, on_cleared)
        timer = rt.GLib.timeout_add(int(RESET_TIMEOUT_S * 1000), _timeout_quit, loop, state)
        if not state["done"]:
            loop.run()
        if not state["timed_out"]:
            rt.GLib.source_remove(timer)
        if not state["cleared"]:
            # Could not confirm the clear: start over with a fresh session.
            self._discard_view()
            self._network_session = None

    def _discard_view(self):
        """Kill the web process and drop the view; the next render builds a new one."""
        if self._view is not None:
            try:
                self._view.terminate_web_process()
            finally:
                self._window.destroy()
                self._window = self._view = self._ucm = None


def origin_filter_rules(origins: Iterable[str]) -> list[dict]:
    """WebKit content-filter rules blocking every load except ``origins``."""
    rules = [{"trigger": {"url-filter": ".*"}, "action": {"type": "block"}}]
    allowed = [r"^data:", r"^blob:", r"^about:"]
    for origin in origins:
        parts = urlsplit(origin)
        if parts.scheme == "file":
            # A local directory, e.g. file:///srv/docs/ (never the whole filesystem).
            path = parts.path
            if parts.netloc or not path.startswith("/") or not path.endswith("/") or path == "/" \
                    or not _FILE_PATH.fullmatch(path) or "/../" in path or "/./" in path:
                raise ValueError(f"file origins must be an absolute directory URL "
                                 f"like file:///srv/docs/: {origin!r}")
            allowed.append("^file://" + re.sub(r"([.+?*()\[\]{}|^$\\])", r"\\\1", path))
            continue
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.path not in ("", "/") \
                or parts.query or parts.fragment or parts.username or parts.password:
            raise ValueError(f"not an origin (scheme://host[:port]): {origin!r}")
        host = parts.hostname
        if _IPV6.fullmatch(host) and ":" in host:
            host = rf"\[{host}\]"
        elif _HOST.fullmatch(host):
            host = host.replace(".", r"\.")
        else:
            raise ValueError(f"invalid host in origin: {origin!r}")
        default_port = {"http": 80, "https": 443}[parts.scheme]
        port = f":{parts.port}" if parts.port and parts.port != default_port else ""
        allowed.append(f"^{parts.scheme}://{host}{port}/")
    rules += [{"trigger": {"url-filter": a}, "action": {"type": "ignore-previous-rules"}}
              for a in allowed]
    return rules


_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*")
_IPV6 = re.compile(r"[0-9a-f:.]+")
_FILE_PATH = re.compile(r"[A-Za-z0-9._~/-]+")


def decode_html(data: bytes, charset: str | None = None) -> str:
    """Decode a document: HTTP charset, then ``<meta charset>``, then UTF-8."""
    if not charset:
        match = re.search(rb"""<meta[^>]+charset\s*=\s*["']?([\w-]+)""", data[:4096], re.I)
        charset = match.group(1).decode() if match else None
    try:
        return data.decode(charset or "utf-8", "replace")
    except LookupError:
        return data.decode("utf-8", "replace")


def _response_charset(response):
    headers = response.get_http_headers() if response else None
    if headers is None:
        return None
    content_type = headers.get_content_type()
    params = content_type[1] if isinstance(content_type, tuple) else None
    return (params or {}).get("charset")


def count_pages(pdf_path: str | os.PathLike) -> int:
    from pypdf import PdfReader

    return len(PdfReader(pdf_path).pages)


def _have_pypdf():
    try:
        import pypdf  # noqa: F401
    except ImportError:
        return False
    return True


def _remaining(deadline):
    return max(0.001, deadline - time.monotonic())
