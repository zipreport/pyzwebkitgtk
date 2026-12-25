"""Integration tests against a ZWebKitGTK runtime (skipped without one).

Run inside the fork's container under a display, e.g. scripts/test-container.sh.
"""
import base64
import functools
import gc
import hashlib
import http.server
import io
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from pyzwebkitgtk import (PageSetup, Policy, PrintError, PrintTimeout, Renderer, RenderError,
                          RuntimeUnavailable, load, print_to_pdf, target_counter)
from pyzwebkitgtk import renderer as renderer_mod

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
MM = 72 / 25.4
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"

try:
    load()
    from pypdf import PdfReader
except (RuntimeUnavailable, ImportError) as exc:
    raise unittest.SkipTest(f"ZWebKitGTK runtime or pypdf unavailable: {exc}")


class _Server:
    def __init__(self, directory):
        self.requests = []
        self.headers = []           # (path, request headers)
        server = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                server.requests.append(self.path)
                server.headers.append((self.path, dict(self.headers)))

            def do_GET(self):
                if self.path.startswith("/stream"):
                    # A document still arriving when its own script navigates.
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<!doctype html><p>top of document</p><script>"
                                     b"location.href='/page_size.html?hijack-stream'</script>"
                                     + b"<!-- " + b"x" * 8192 + b" -->")
                    self.wfile.flush()
                    time.sleep(1.5)
                    self.wfile.write(b"<p>bottom of document</p>")
                    return
                if "slow" in self.path:
                    time.sleep(1.0)
                if self.path.endswith(".ttf"):
                    with open(FONT, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "font/ttf")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                super().do_GET()

            def end_headers(self):
                if "attachment" in self.path:
                    self.send_header("Content-Disposition", 'attachment; filename="x.html"')
                if "setcookie" in self.path:
                    self.send_header("Set-Cookie", "tenant=A; Path=/")
                if "nocache" in self.path:
                    self.send_header("Cache-Control", "no-cache")
                super().end_headers()

        self.httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Handler, directory=directory))
        self.origin = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def setUpModule():
    global SERVER, OTHER
    SERVER = _Server(FIXTURES)
    OTHER = _Server(FIXTURES)


def tearDownModule():
    SERVER.close()
    OTHER.close()


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "out.pdf")

    def tearDown(self):
        self.tmp.cleanup()
        # Collect the test's leftover cycles (GObject wrappers among them) here,
        # on the GTK thread: collected on an HTTP server thread, they abort.
        gc.collect()

    def render(self, name, renderer=None, policy=None, **kwargs):
        with renderer or Renderer(policy, **kwargs) as r:
            return r.render_url(f"{SERVER.origin}/{name}", self.out)

    def sizes_mm(self):
        return [(round(float(p.mediabox.width) / MM), round(float(p.mediabox.height) / MM))
                for p in PdfReader(self.out).pages]

    def texts(self):
        return [p.extract_text() for p in PdfReader(self.out).pages]

    def test_css_page_size(self):
        res = self.render("page_size.html")
        self.assertEqual(res.pages, 1)
        self.assertEqual(self.sizes_mm(), [(100, 150)])
        self.assertIn("custom size", self.texts()[0])

    def test_css_orientation_and_named_size(self):
        self.render("landscape.html")
        self.assertEqual(self.sizes_mm(), [(210, 148)])

    def test_page_rule_inside_media_print(self):
        self.render("print_media.html")
        self.assertEqual(self.sizes_mm(), [(297, 420)])

    def test_page_rule_from_linked_stylesheet(self):
        self.render("linked.html")
        self.assertEqual(self.sizes_mm(), [(120, 120)])

    def test_explicit_page_setup_without_css(self):
        with Renderer(page_setup=PageSetup(size="A5"), css_page_size=False) as r:
            r.render_url(f"{SERVER.origin}/page_size.html", self.out)
        self.assertEqual(self.sizes_mm(), [(148, 210)])

    def test_target_counter_scoped_to_toc(self):
        res = self.render("toc.html")
        self.assertEqual(res.pages, 3)
        toc, first, _ = self.texts()
        self.assertIn("One p2", toc)
        self.assertIn("Two p3", toc)
        self.assertIn("crossref", first)
        self.assertNotIn("p3", first)

    def test_render_html_with_base_uri(self):
        html = '<link rel="stylesheet" href="linked.css"><p>inline doc</p>'
        with Renderer() as r:
            r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
        self.assertEqual(self.sizes_mm(), [(120, 120)])
        self.assertIn("inline doc", self.texts()[0])

    def test_navigation_away_is_blocked(self):
        self.render("refresh.html")
        self.assertIn("original document", self.texts()[0])
        # The refresh fires while the measure pass prints; the lock keeps the
        # document for the second print.
        self.render("refresh_tc.html")
        self.assertIn("original document", self.texts()[0])
        self.assertEqual(self.sizes_mm(), [(210, 297)])

    def test_script_navigation_is_blocked(self):
        # Its inline script navigates while the document is parsed: the parser
        # stops there, so the render fails rather than print what it got.
        with self.assertRaisesRegex(RenderError, "navigated away before it finished loading"):
            self.render("nav_script.html", policy=Policy(javascript=True, timeout=10),
                        ready_message="ready")

    def test_issue3_navigation_during_parsing_fails(self):
        # WebKit reports the document loaded before the navigation starts;
        # everything after the script (text, stylesheet) never loads.
        with Renderer(Policy(javascript=True, timeout=15)) as r:
            with self.assertRaisesRegex(RenderError, "navigated away before it finished loading"):
                r.render_url(f"{SERVER.origin}/nav_truncate.html", self.out)
            r.render_url(f"{SERVER.origin}/linked.html", self.out)      # still usable
        self.assertEqual(self.sizes_mm(), [(120, 120)])

    def test_issue3_navigation_after_the_load_event_prints(self):
        for name in ("timer_nav.html", "onload_nav.html"):
            with self.subTest(name):
                try:
                    self.render(name, policy=Policy(javascript=True, timeout=15))
                except RenderError as exc:
                    self.fail(f"{name} did not print: {exc}")
                self.assertIn("after script", self.texts()[0])
                self.assertEqual(self.sizes_mm(), [(210, 297)])

    def test_finished_document_cannot_navigate_between_jobs(self):
        # The finished document (and its timers) is gone once the job returns.
        with Renderer(Policy(javascript=True), ready_message="ready") as r:
            r.render_url(f"{SERVER.origin}/late_nav.html", self.out)
            self.assertEqual(r._view.get_uri(), "about:blank")
        with Renderer() as r:
            r.render_url(f"{SERVER.origin}/late_refresh.html", self.out)
            self.assertEqual(r._view.get_uri(), "about:blank")
            r.render_url(f"{SERVER.origin}/landscape.html", self.out)
        self.assertEqual([p for p in SERVER.requests if "hijack" in p], [])

    def test_local_files_not_readable_from_http_or_html_documents(self):
        with open("/etc/hostname", encoding="utf-8") as f:
            secret = f.read().strip()
        with Renderer() as r:
            r.render_url(f"{SERVER.origin}/local_file.html", self.out)
            self.assertNotIn(secret, " ".join(self.texts()))
            html = open(os.path.join(FIXTURES, "local_file.html"), encoding="utf-8").read()
            r.render_html(html, self.out)
            self.assertNotIn(secret, " ".join(self.texts()))
            r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
            self.assertNotIn(secret, " ".join(self.texts()))

    def test_iframes_render(self):
        self.render("iframe.html")
        self.assertIn("inside frame", self.texts()[0])

    def test_http_error_status(self):
        with self.assertRaisesRegex(RenderError, "HTTP 404"):
            self.render("missing.html")

    def test_attachment_is_not_downloaded(self):
        started = []
        with Renderer() as r:
            r.render_url(f"{SERVER.origin}/page_size.html", self.out)   # creates the session
            r._network_session.connect("download-started", lambda *a: started.append(a))
            with self.assertRaisesRegex(RenderError, "load failed"):
                r.render_url(f"{SERVER.origin}/page_size.html?attachment", self.out)
            rt = load()
            loop = rt.GLib.MainLoop()
            rt.GLib.timeout_add(500, loop.quit)
            loop.run()                      # let a (wrongly) started download surface
        self.assertEqual(started, [])

    def test_print_timeout_on_own_view(self):
        rt = load()
        view = rt.WebKit.WebView()
        window = rt.Gtk.Window()
        window.set_child(view)
        window.present()
        loop = rt.GLib.MainLoop()
        view.connect("load-changed", lambda v, e: e == rt.WebKit.LoadEvent.FINISHED and loop.quit())
        view.load_html("<style>p{break-after:page}</style>" + "<p>page</p>" * 3000, None)
        loop.run()
        with self.assertRaises(PrintTimeout):
            print_to_pdf(view, self.out, timeout=0.05)
        self.assertFalse(os.path.exists(self.out))
        window.destroy()

    def test_print_to_pdf_on_own_view(self):
        rt = load()
        view = rt.WebKit.WebView()
        window = rt.Gtk.Window()
        window.set_child(view)
        window.present()
        loop = rt.GLib.MainLoop()
        view.connect("load-changed", lambda v, e: e == rt.WebKit.LoadEvent.FINISHED and loop.quit())
        view.load_uri(f"{SERVER.origin}/page_size.html")
        loop.run()
        print_to_pdf(view, self.out, page_setup=PageSetup(size="A5"), css_page_size=False)
        self.assertEqual(self.sizes_mm(), [(148, 210)])
        print_to_pdf(view, self.out)
        self.assertEqual(self.sizes_mm(), [(100, 150)])
        window.destroy()

    def test_allowed_origins_blocks_other_hosts(self):
        html = f'<img src="{OTHER.origin}/linked.css?filtered"><p>x</p>'
        policy = Policy(allowed_origins=(SERVER.origin,))
        with Renderer(policy) as r:
            r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
            r.render_url(f"{SERVER.origin}/page_size.html", self.out)
            with self.assertRaisesRegex(RenderError, "load failed"):
                r.render_url(f"{OTHER.origin}/page_size.html", self.out)
        self.assertEqual([p for p in OTHER.requests if "filtered" in p or "page_size" in p], [])
        with Renderer() as r:
            r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
        self.assertTrue(any("filtered" in p for p in OTHER.requests))

    def test_ready_message(self):
        with Renderer(Policy(javascript=True), ready_message="ready") as r:
            r.render_url(f"{SERVER.origin}/ready.html", self.out)
        self.assertIn("ready now", self.texts()[0])

    def test_timeout_kills_view_and_renderer_recovers(self):
        with Renderer(Policy(javascript=True, timeout=3)) as r:
            with self.assertRaisesRegex(RenderError, "timeout"):
                r.render_url(f"{SERVER.origin}/hang.html", self.out)
            r.render_url(f"{SERVER.origin}/page_size.html", self.out)
        self.assertEqual(self.sizes_mm(), [(100, 150)])

    def test_warm_renderer_reuses_view(self):
        with Renderer() as r:
            for name, size in (("page_size.html", (100, 150)), ("landscape.html", (210, 148)),
                               ("toc.html", (148, 210)), ("page_size.html", (100, 150))):
                r.render_url(f"{SERVER.origin}/{name}", self.out)
                self.assertEqual(self.sizes_mm()[0], size, name)

    def test_max_pages(self):
        with Renderer(Policy(max_pages=2)) as r, self.assertRaisesRegex(RenderError, "page limit"):
            r.render_url(f"{SERVER.origin}/toc.html", self.out)
        self.assertFalse(os.path.exists(self.out))

    # -- issue #2 --------------------------------------------------------
    def toc_html(self):
        with open(os.path.join(FIXTURES, "toc.html"), encoding="utf-8") as f:
            return f.read()

    def test_issue2_target_counter_respects_deadline(self):
        real_read = target_counter.read_page_map

        def slow_read(path):
            time.sleep(6.5)
            return real_read(path)

        with mock.patch.object(target_counter, "read_page_map", slow_read), \
                mock.patch.object(target_counter, "build_overrides",
                                  wraps=target_counter.build_overrides) as build:
            with Renderer(Policy(timeout=6)) as r, self.assertRaisesRegex(RenderError, "timeout"):
                r.render_url(f"{SERVER.origin}/toc.html", self.out)
        build.assert_not_called()

    def test_issue2_target_counter_false_and_true(self):
        base = f"{SERVER.origin}/"
        with mock.patch.object(target_counter, "build_overrides",
                               wraps=target_counter.build_overrides) as build:
            with Renderer(target_counter=False) as r:
                r.render_html(self.toc_html(), self.out, base_uri=base)
            build.assert_not_called()
            self.assertNotIn("One p2", self.texts()[0])
            with Renderer() as r:                                   # auto: resolved
                r.render_html(self.toc_html(), self.out, base_uri=base)
            self.assertEqual(build.call_count, 1)
            self.assertIn("One p2", self.texts()[0])
            with Renderer() as r:                                   # auto, not used: one pass
                r.render_html("<p>plain</p>", self.out, base_uri=base)
            self.assertEqual(build.call_count, 1)
            with Renderer(target_counter=True) as r:                # forced, no rule: one pass
                r.render_html("<p>plain</p>", self.out, base_uri=base)
            self.assertEqual(build.call_count, 1)

    def test_issue2_unresolved_links_keep_their_content(self):
        html = ('<style>a::after { content: " [p" target-counter(attr(href), page) "]"; }'
                'section { break-before: page; }</style><p><a href="#s1">one</a> '
                '<a href="#missing">gone</a></p><section id="s1">S1</section>')
        with Renderer() as r:
            r.render_html(html, self.out)
        text = self.texts()[0]
        self.assertIn("one [p2]", text)
        self.assertIn("gone [p", text)

    # -- issue #4 --------------------------------------------------------
    PROBE = ('<style>.toc a::after{content:" p" target-counter(attr(href), page)}'
             '.toc a.ext::after{content:" (ext)"}h1{break-before:page}</style>'
             '<div class=toc><a class=ext href="#s1">One</a> <a href="#s2">Two</a></div>'
             '<h1 id=s1>S1</h1><h1 id=s2>S2</h1>')

    def flat_text(self):
        return " ".join(" ".join(t.split()) for t in self.texts())

    def test_issue4_more_specific_author_rule_keeps_its_content(self):
        important = (self.PROBE.replace('.toc a.ext::after{content:" (ext)"}',
                                        '#x.ext::after{content:" (ext)" !important}')
                     .replace("class=ext href", "id=x class=ext href"))
        for name, html in (("specificity", self.PROBE), ("author !important", important)):
            with self.subTest(name), Renderer() as r:
                r.render_html(html, self.out)
                self.assertIn("One (ext) Two p3", self.flat_text())

    def test_issue4_more_specific_author_rule_keeps_its_content_by_url(self):
        self.render("tc_specific.html")
        self.assertIn("One (ext) Two p3", self.flat_text())

    def test_issue16_many_links_print_well_within_the_limit(self):
        # One [href=...] rule per link took 45 s or more here.
        n = 15_000
        html = ("<style>" + ",".join(f".table-of-contents-{j} a::after" for j in range(4))
                + '{content:" p" target-counter(attr(href), page)}#end{break-before:page}</style>'
                + "<div class='" + " ".join(f"table-of-contents-{j}" for j in range(4)) + "'>" + "".join(f'<a href="#s{i}">x</a> ' for i in range(n))
                + "</div><div id=end>" + "".join(f"<span id=s{i}>.</span>" for i in range(n))
                + "</div>")
        with Renderer(Policy(timeout=30)) as r:
            try:
                r.render_html(html, self.out)
            except RenderError as exc:
                self.fail(f"render failed: {exc}")
        self.assertRegex(" ".join(self.texts()[0].split()), r"x p([2-9]|\d\d+)")   # targets follow a break

    def test_issue16_links_of_every_kind_get_their_numbers(self):
        html = ('<style>a::after,form::after,mi::after{content:" p" target-counter(attr(href), page)}'
                'h1{break-before:page}</style>'
                '<p><a href="#t" style="color:#123;letter-spacing:0">Styled</a></p>'
                '<form href="#t"><input name=style type=hidden>'
                '<input name=getAttribute type=hidden>Form</form>'
                '<p><a href="#nowhere">Broken</a></p>'
                '<svg xmlns="http://www.w3.org/2000/svg" width=9 height=9><a href="#t"/></svg>'
                '<math><mi href="#t">m</mi></math><h1 id=t>TARGET</h1>')
        for limit in (target_counter.MAX_FAST_RULES, 0):      # by rules, by script
            with self.subTest(limit=limit), \
                    mock.patch.object(target_counter, "MAX_FAST_RULES", limit), \
                    mock.patch.object(target_counter, "build_number_script",
                                      wraps=target_counter.build_number_script) as script:
                with Renderer() as r:
                    r.render_html(html, self.out)
                self.assertEqual(script.called, limit == 0)
                text = " ".join(self.texts()[0].split())
                for link in ("Styled", "Form", "m"):
                    self.assertRegex(text, rf"\b{link} p ?2")
                self.assertNotRegex(text, r"Broken p ?\d")

    def test_issue16_links_a_script_builds_while_printing_get_their_numbers(self):
        html = ('<style>a::after{content:" p" target-counter(attr(href), page)}'
                'h1{break-before:page}</style><nav id=n></nav><script>'
                "addEventListener('beforeprint',()=>{document.getElementById('n').innerHTML="
                "'<p><a href=\"#t\">L</a></p>'})</script><h1 id=t>TARGET</h1>")
        with Renderer(Policy(javascript=True)) as r:
            r.render_html(html, self.out)
        self.assertRegex(" ".join(self.texts()[0].split()), r"L p ?2")

    def test_issue16_style_dependent_css_keeps_the_numbers_right(self):
        html = ('<style>a::after{content:" p" target-counter(attr(href), page)}'
                'a:not([style]){display:block;height:3000px}h1{break-before:page}</style>'
                '<p><a href="#t">L</a></p><h1 id=t>TARGET</h1>')
        with Renderer() as r:
            r.render_html(html, self.out)
        texts = self.texts()
        page = next(i for i, t in enumerate(texts, 1) if "TARGET" in t)
        self.assertRegex(" ".join(texts[0].split()), rf"L p ?{page}\b")

    def test_issue4_descendant_without_href_gets_no_page_number(self):
        html = self.PROBE.replace(".toc a::after", ".toc a::after,.toc a span::after").replace(
            ">Two<", ">Two<span>i</span><")
        with Renderer() as r:
            r.render_html(html, self.out)
        self.assertIn("Twoi p p3", self.flat_text())

    def test_issue4_measure_pass_lays_out_the_generated_content(self):
        # The ::after box is 250mm tall only while its content is valid: the
        # measure pass must lay it out, or the target moves up a page.
        html = ('<style>@page{size:A5;margin:10mm}.toc a::after{display:block;height:250mm;'
                'content:" p" target-counter(attr(href), page)}</style>'
                '<p class=toc><a href="#t">Go</a></p><h1 id=t>TARGET</h1>')
        with Renderer() as r:
            r.render_html(html, self.out)
        texts = self.texts()
        page = next(i for i, t in enumerate(texts, 1) if "TARGET" in t)
        self.assertGreater(page, 1)
        self.assertIn(f"p{page}", " ".join(texts[0].split()))

    def test_issue4_media_conditions_and_nesting_apply(self):
        rule = '.toc a::after{content:" p" target-counter(attr(href), page)}'
        for name, css, expected in (("@media print", "@media print{%s}" % rule, "Two p3"),
                                    ("@media screen", "@media screen{%s}" % rule, "Two S1"),
                                    ("nesting", ".toc{& " + rule[5:] + "}", "Two p3")):
            with self.subTest(name), Renderer() as r:
                r.render_html(f"<style>{css} h1{{break-before:page}}</style><div class=toc>"
                              '<a href="#s2">Two</a></div><h1 id=s1>S1</h1><h1 id=s2>S2</h1>',
                              self.out)
                self.assertIn(expected, self.flat_text())

    def test_issue4_xhtml_with_style_in_a_comment_prints_its_numbers(self):
        self.render("tc_xhtml.xhtml")
        self.assertIn("One p2 Chapter", self.flat_text())

    def test_issue4_srcdoc_iframe_style_keeps_its_other_text(self):
        html = ('<style>h1{break-before:page}.toc a::after{content:" p" '
                'target-counter(attr(href), page)}</style>'
                '<div class=toc><a href="#s1">One</a></div>'
                '<iframe width=400 height=200 srcdoc="<style>a::after{content:\' inner\' '
                'target-counter(attr(href), page)}</style><a href=#z>In</a><p id=z>Z</p>">'
                '</iframe><h1 id=s1>S1</h1>')
        with Renderer() as r:
            r.render_html(html, self.out)
        text = self.flat_text()
        self.assertIn("One p2", text)
        self.assertIn("In inner", text)

    def test_issue4_page_scripts_run_once(self):
        ran = lambda: sum("tc-script-ran" in p for p in SERVER.requests)  # noqa: E731
        before = ran()
        self.render("tc_script.html", policy=Policy(javascript=True, timeout=15))
        self.assertIn("One p2", self.flat_text())
        self.assertEqual(ran() - before, 1)

    def fetched(self, name):
        return sum(p.split("?")[0] == f"/{name}" for p in SERVER.requests)

    def test_issue4_nocache_import_and_font_are_fetched_once(self):
        base = f"{SERVER.origin}/"
        with self.subTest("@import"), Renderer() as r:
            before = self.fetched("tc_break_nocache_slow.css")
            r.render_html('<style>@import url(tc_break_nocache_slow.css);.toc a::after{content:'
                          '" p" target-counter(attr(href), page)}</style><div class=toc>'
                          '<a href="#s1">One</a> <a href="#s2">Two</a></div>'
                          '<h1 id=s1>S1</h1><h1 id=s2>S2</h1>', self.out, base_uri=base)
            self.assertIn("One p2 Two p3", self.flat_text())
            self.assertEqual(self.fetched("tc_break_nocache_slow.css") - before, 1)
        if not os.path.exists(FONT):
            self.skipTest(f"{FONT} missing")
        with self.subTest("@font-face"), Renderer() as r:
            before = self.fetched("tc_nocache_slow.ttf")
            r.render_html('<style>@page{size:A5;margin:10mm}@font-face{font-family:Probe;'
                          'src:url(tc_nocache_slow.ttf);size-adjust:400%;font-display:block}'
                          '.big{font-family:Probe,serif}.toc a::after{content:" p" '
                          'target-counter(attr(href), page)}</style><div class=toc>'
                          '<a href="#t">Go</a></div><p class=big>' + " ".join(["wordy"] * 400)
                          + '</p><h1 id=t>TARGET</h1>', self.out, base_uri=base)
            texts = self.texts()
            page = next(i for i, t in enumerate(texts, 1) if "TARGET" in t)
            self.assertGreater(page, 10)            # the font applied
            self.assertIn(f"Go p{page}", " ".join(texts[0].split()))
            self.assertEqual(self.fetched("tc_nocache_slow.ttf") - before, 1)

    def test_issue4_hash_csp_keeps_the_sheet(self):
        style = self.PROBE[len("<style>"):self.PROBE.index("</style>")]
        digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
        html = (f'<meta http-equiv="Content-Security-Policy" content="style-src '
                f"'sha256-{digest}'\">" + self.PROBE)
        with Renderer() as r:
            r.render_html(html, self.out)
        self.assertEqual(len(self.texts()), 3)      # the sheet applied
        self.assertIn("Two p3", self.flat_text())

    def test_issue4_replace_state_keeps_relative_urls(self):
        html = ('<style>@import url(tc_break.css);.toc a::after{content:" p" '
                'target-counter(attr(href), page)}</style><div class=toc><a href="#s1">One</a> '
                '<a href="#s2">Two</a></div><h1 id=s1>S1</h1><h1 id=s2>S2</h1>'
                '<script>history.replaceState(null, "", "/sub/dir/moved.html")</script>')
        with Renderer(Policy(javascript=True)) as r:
            r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
        self.assertIn("One p2 Two p3", self.flat_text())

    def test_issue4_page_script_cssom_edits_survive(self):
        html = ('<style id=st>.toc a::after{content:" p" target-counter(attr(href), page)}'
                '.y::after{content:" plain"}h1{break-before:page}</style>'
                '<div class=toc><a href="#s1">One</a></div><p class=x>X</p><p class=y>Y</p>'
                '<h1 id=s1>S1</h1><script>const s = document.getElementById("st").sheet;'
                's.cssRules[1].style.content = "\\" EDITED\\"";'
                's.insertRule(".x::after{content:\\" INSERTED\\"}", 0)</script>')
        with Renderer(Policy(javascript=True)) as r:
            r.render_html(html, self.out)
        text = self.flat_text()
        self.assertIn("One p2", text)
        self.assertIn("X INSERTED", text)
        self.assertIn("Y EDITED", text)

    def test_issue4_shadow_root_style_gets_its_number(self):
        html = ('<div class=toc><template shadowrootmode=open><style>a::after{content:" p" '
                'target-counter(attr(href), page)}</style><a href="#s1">One</a></template></div>'
                '<h1 id=s1 style="break-before:page">S1</h1>')
        with Renderer() as r:
            r.render_html(html, self.out)
        self.assertIn("One p2", self.flat_text())

    def test_issue4_target_counter_in_a_css_string_stays_text(self):
        html = ('<style>h1{break-before:page}.toc a::after{content:" p" '
                'target-counter(attr(href), page)}.n::before{content:"use '
                'target-counter(attr(href), page) here"}</style><div class=toc>'
                '<a href="#s1">One</a></div><p class=n></p><h1 id=s1>S1</h1>')
        with Renderer() as r:
            r.render_html(html, self.out)
        text = self.flat_text()
        self.assertIn("One p2", text)
        self.assertIn("use target-counter(attr(href), page) here", text)

    def test_issue4_page_margin_box_beside_target_counter_renders(self):
        html = ('<style>@page{@bottom-center{content:"margin"}}h1{break-before:page}'
                '.toc a::after{content:" p" target-counter(attr(href), page)}</style>'
                '<div class=toc><a href="#s1">One</a></div><h1 id=s1>S1</h1>')
        with Renderer() as r:
            r.render_html(html, self.out)
        self.assertIn("One p2", self.flat_text())

    def test_issue4_case_and_whitespace_variants_are_rewritten(self):
        html = self.PROBE.replace("target-counter(attr(href), page)",
                                  "TARGET-Counter( attr( href ) ,  page )")
        with Renderer() as r:
            r.render_html(html, self.out)
        self.assertIn("One (ext) Two p3", self.flat_text())

    def test_issue4_style_attribute_only_prints_once(self):
        html = ('<p style="content: target-counter(attr(href), page)">plain</p>')
        with mock.patch.object(renderer_mod, "print_to_pdf",
                               wraps=renderer_mod.print_to_pdf) as printed:
            with Renderer() as r:
                r.render_html(html, self.out)
        self.assertEqual(printed.call_count, 1)
        self.assertIn("plain", self.flat_text())

    def test_issue4_linked_sheet_gets_its_numbers_when_forced(self):
        html = ('<link rel=stylesheet href="tc_linked.css"><div class=toc><a href="#s1">One</a> '
                '<a href="#s2">Two</a></div><h1 id=s1>S1</h1><h1 id=s2>S2</h1>')
        with Renderer(target_counter=True) as r:
            r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
        self.assertIn("One p2 Two p3", self.flat_text())

    def test_issue4_imported_and_adopted_sheets_get_their_numbers_when_forced(self):
        body = ('<div class=toc><a href="#s1">One</a> <a href="#s2">Two</a></div>'
                '<h1 id=s1>S1</h1><h1 id=s2>S2</h1>')
        adopt = ('<script>const s = new CSSStyleSheet(); s.replaceSync(".toc a::after{content:'
                 '\\" p\\" target-counter(attr(href), page)} h1{break-before:page}");'
                 'document.adoptedStyleSheets = [s]</script>')
        for name, html, policy in (
                ("@import", "<style>@import url(tc_linked.css);</style>" + body, None),
                ("adopted", body + adopt, Policy(javascript=True))):
            with self.subTest(name), Renderer(policy, target_counter=True) as r:
                r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
                self.assertIn("One p2 Two p3", self.flat_text())

    def test_issue4_cross_origin_sheet_is_skipped(self):
        html = (f'<link rel=stylesheet href="{OTHER.origin}/tc_linked.css"><style>.toc a::after'
                '{content:" q" target-counter(attr(href), page)}</style><div class=toc>'
                '<a href="#s1">One</a> <a href="#s2">Two</a></div><h1 id=s1>S1</h1><h1 id=s2>S2</h1>')
        with Renderer() as r:
            try:
                r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
            except RenderError as exc:
                self.fail(f"render failed: {exc}")
        self.assertIn("One q2 Two q3", self.flat_text())

    def test_issue4_named_elements_do_not_hide_the_style_sheets(self):
        for extra in ("<form name=styleSheets></form>", "<img name=querySelectorAll>",
                      "<form><input name=shadowRoot></form>", "<img name=adoptedStyleSheets>"):
            with self.subTest(extra), Renderer() as r:
                try:
                    r.render_html(self.PROBE.replace("<div class=toc>", extra + "<div class=toc>"),
                                  self.out)
                except RenderError as exc:
                    self.fail(f"render failed: {exc}")
                self.assertIn("Two p3", self.flat_text())

    def test_issue9_unquoted_href_gets_its_page_number(self):
        html = ('<style>a::after{content:" p" target-counter(attr(href), page)}'
                'h1{break-before:page}</style><a href=#s1>One</a><h1 id=s1>S1</h1>')
        with Renderer() as r:
            r.render_html(html, self.out)
        self.assertIn("One p2", self.flat_text())

    def test_issue2_cookies_do_not_survive_jobs(self):
        with Renderer() as r:
            r.render_url(f"{SERVER.origin}/linked.html?setcookie", self.out)
            r.render_url(f"{SERVER.origin}/landscape.html?cookiecheck", self.out)
        within = [h.get("Cookie") for p, h in SERVER.headers if p.startswith("/linked.css")]
        self.assertIn("tenant=A", within)          # positive control: cookies work in a job
        later = [h.get("Cookie") for p, h in SERVER.headers if "cookiecheck" in p]
        self.assertEqual(later, [None])

    def test_issue2_user_agent_and_dpi(self):
        with Renderer(user_agent="pzw-test-agent/1", dpi=150) as r:
            r.render_url(f"{SERVER.origin}/page_size.html?ua-check", self.out)
        agents = [h.get("User-Agent") for p, h in SERVER.headers if "ua-check" in p]
        self.assertEqual(agents, ["pzw-test-agent/1"])
        self.assertEqual(self.sizes_mm(), [(100, 150)])

    def test_issue2_per_call_and_custom_page_setup(self):
        with Renderer(css_page_size=False) as r:
            r.render_url(f"{SERVER.origin}/landscape.html", self.out, page_setup=PageSetup("A5"))
            self.assertEqual(self.sizes_mm(), [(148, 210)])
            r.render_url(f"{SERVER.origin}/landscape.html", self.out,
                         page_setup=PageSetup(size=(100, 150)))
            self.assertEqual(self.sizes_mm(), [(100, 150)])
            r.render_url(f"{SERVER.origin}/landscape.html", self.out)
            self.assertEqual(self.sizes_mm(), [(210, 297)])

    def test_issue2_missing_page_map_is_an_error(self):
        real = renderer_mod.print_to_pdf

        def without_map(view, path, **kwargs):
            kwargs.pop("target_pages_file", None)
            return real(view, path, **kwargs)

        with mock.patch.object(renderer_mod, "print_to_pdf", without_map):
            with Renderer() as r, self.assertRaisesRegex(RenderError, "no page map"):
                r.render_url(f"{SERVER.origin}/toc.html", self.out)

    def test_issue2_reset_cannot_be_hijacked(self):
        with Renderer(Policy(javascript=True, timeout=10), ready_message="ready") as r:
            for _ in range(5):
                r.render_url(f"{SERVER.origin}/reset_race.html", self.out)
                # The reset commits about:blank or, when the page keeps cancelling
                # that load, the view is dropped: the document never survives.
                self.assertTrue(r._view is None or r._view.get_uri() == "about:blank")
            # The finished document must not run on: its beacons stop while the
            # next (slow) job loads.
            beacons = lambda: sum("beacon=" in p for p in SERVER.requests)  # noqa: E731
            before = beacons()
            r.render_url(f"{SERVER.origin}/ready.html?slow", self.out)
            self.assertLessEqual(beacons() - before, 3)
        self.assertIn("ready now", self.texts()[0])

    def test_issue2_close_during_render_is_refused(self):
        rt = load()
        errors = []
        with Renderer(Policy(timeout=10)) as r:
            def close():
                try:
                    r.close()
                except RuntimeError as exc:
                    errors.append(str(exc))
                return False

            rt.GLib.idle_add(close)
            try:
                r.render_url(f"{SERVER.origin}/page_size.html", self.out)
            except Exception as exc:  # noqa: BLE001
                self.fail(f"close() during the render broke it: {exc!r}")
        self.assertEqual(errors, ["Renderer: close() during a render"])

    def test_issue2_nested_render_is_refused(self):
        rt = load()
        errors = []
        other = os.path.join(self.tmp.name, "other.pdf")
        with Renderer(Policy(timeout=10)) as r:
            def nested():
                try:
                    r.render_url(f"{SERVER.origin}/landscape.html", other)
                except Exception as exc:  # noqa: BLE001
                    # Not the exception: its traceback would keep the view in a
                    # cycle that GC may then collect on the HTTP server thread.
                    errors.append((type(exc), str(exc)))
                return False

            rt.GLib.idle_add(nested)
            try:
                r.render_url(f"{SERVER.origin}/page_size.html", self.out)
            except RenderError as exc:
                errors.append((type(exc), str(exc)))
        self.assertEqual([e[0] for e in errors], [RuntimeError])
        self.assertIn("in progress", errors[0][1])
        self.assertEqual(self.sizes_mm(), [(100, 150)])

    def test_issue2_inline_navigation_while_loading(self):
        # Its slow image is cancelled by the navigation: an explicit error, not
        # "Load request cancelled" and not a PDF missing the image.
        with Renderer(Policy(javascript=True, timeout=15)) as r:
            with self.assertRaisesRegex(RenderError, "before it finished loading"):
                r.render_url(f"{SERVER.origin}/nav_loading.html", self.out)
            r.render_url(f"{SERVER.origin}/page_size.html", self.out)    # still usable

    def test_issue2_navigation_cutting_the_document_fails(self):
        with Renderer(Policy(javascript=True, timeout=15)) as r:
            with self.assertRaisesRegex(RenderError, "before it finished loading"):
                r.render_url(f"{SERVER.origin}/stream", self.out)

    def test_issue2_selector_webkit_rejects_drops_only_itself(self):
        html = ('<style>@page{size:A5;margin:10mm} .toc a::after, .x\\ ::after, ::part(x)::after'
                '{content:" p" target-counter(attr(href), page)} section{break-before:page}</style>'
                '<ul class="toc"><li><a href="#s1">One</a></li></ul><section id="s1">S1</section>')
        with Renderer() as r:
            r.render_html(html, self.out)
        self.assertIn("One p2", self.texts()[0])

    def test_issue2_failed_website_data_clear_drops_the_session(self):
        rt = load()

        def failing_clear(_manager, _task):
            raise rt.GLib.Error("clear failed")

        with Renderer() as r:
            r.render_url(f"{SERVER.origin}/page_size.html", self.out)
            session = r._network_session
            with mock.patch.object(rt.WebKit.WebsiteDataManager, "clear_finish", failing_clear):
                r.render_url(f"{SERVER.origin}/page_size.html", self.out)
            self.assertIsNone(r._view)
            self.assertIsNone(r._network_session)
            r.render_url(f"{SERVER.origin}/page_size.html", self.out)   # a fresh session
            self.assertIsNot(r._network_session, session)

    def test_issue2_fired_reset_timers_are_not_removed_again(self):
        rt = load()
        results = []
        real = rt.GLib.source_remove

        def recording_remove(source_id):
            results.append(real(source_id))
            return results[-1]

        with Renderer() as r, mock.patch.object(renderer_mod, "RESET_TIMEOUT_S", 0.0001), \
                mock.patch.object(rt.GLib, "source_remove", recording_remove):
            r.render_url(f"{SERVER.origin}/page_size.html", self.out)
        self.assertNotIn(False, results)      # False: the source was already gone

    def test_issue2_sandbox_grant_holds_only_page_maps(self):
        rt = load()
        grants = []
        real = rt.WebKit.WebContext.add_path_to_sandbox

        def recording_grant(context, path, read_only):
            grants.append((context, path, read_only))
            return real(context, path, read_only)

        with mock.patch.object(rt.WebKit.WebContext, "add_path_to_sandbox", recording_grant), \
                Renderer(Policy(allowed_origins=(SERVER.origin,))) as r, Renderer() as other:
            r.render_url(f"{SERVER.origin}/toc.html", self.out)
            self.assertIn("One p2", self.texts()[0])
            other.render_url(f"{SERVER.origin}/toc.html", self.out)
            # Each renderer's own context is granted only its own map directory,
            # which holds no other file of the renderer (filters, PDFs).
            self.assertEqual(grants, [(r._web_context, r._map_dir, False),
                                      (other._web_context, other._map_dir, False)])
            self.assertIsNot(other._web_context, r._web_context)
            self.assertNotEqual(os.path.commonpath([r._map_dir, r._tmpdir]), r._map_dir)

    def test_issue2_print_seconds_exclude_reset(self):
        with Renderer() as r:
            real = r._blank

            def slow_blank():
                real()
                time.sleep(0.8)

            r._blank = slow_blank
            res = r.render_url(f"{SERVER.origin}/page_size.html", self.out)
        self.assertGreater(res.total_s - res.load_s - res.print_s, 0.7)


class PagedMediaTests(unittest.TestCase):
    """zipreport/zwebkitgtk#2: CSS page geometry applied by the fork (patch 0070)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "out.pdf")

    def tearDown(self):
        self.tmp.cleanup()
        # Collect the test's leftover cycles (GObject wrappers among them) here,
        # on the GTK thread: collected on an HTTP server thread, they abort.
        gc.collect()

    def render(self, html, policy=None):
        with Renderer(policy) as r:
            r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
        return PdfReader(self.out).pages[0]

    @staticmethod
    def positions(page):
        found = {}

        def visit(text, cm, tm, _font, _size):
            if text.strip() and text.strip() not in found:
                found[text.strip()] = cm[4] + tm[4] * cm[0]
        page.extract_text(visitor_text=visit)
        return found

    def test_zwk2_named_page_sets_the_paper(self):
        page = self.render("<style>@page{size:A5} @page cover{size:200mm 200mm} "
                           "body{page:cover}</style><p>x</p>")
        self.assertAlmostEqual(float(page.mediabox.width), 200 * MM, delta=0.6)
        self.assertAlmostEqual(float(page.mediabox.height), 200 * MM, delta=0.6)

    def test_zwk2_named_page_margins_match_the_layout(self):
        body = "body{margin:0} p{margin:0}</style><p>L</p><p style='margin-left:100mm'>M</p>"
        named = self.positions(self.render(
            "<style>@page{margin:20mm} @page cover{size:A4; margin:0} body{page:cover} " + body))
        unnamed = self.positions(self.render("<style>@page{size:A4; margin:0} " + body))
        self.assertAlmostEqual(named["L"], 0, delta=0.5)
        self.assertAlmostEqual(named["M"], unnamed["M"], delta=0.5)   # same layout scale

    def test_zwk2_root_page_name_wins_over_body(self):
        page = self.render("<style>@page a{size:150mm 150mm} @page b{size:120mm 120mm} "
                           "html{page:a} body{page:b}</style><p>x</p>")
        self.assertAlmostEqual(float(page.mediabox.width), 150 * MM, delta=0.6)

    def test_zwk2_keyword_and_percentage_geometry(self):
        page = self.render("<style>@page{size:landscape}</style><p>x</p>")
        self.assertEqual((round(float(page.mediabox.width)), round(float(page.mediabox.height))),
                         (842, 595))
        page = self.render("<style>@page{size:A4; margin:10%} body{margin:0} p{margin:0}"
                           "</style><p>L</p>")
        self.assertAlmostEqual(self.positions(page)["L"], 0.1 * 210 * MM, delta=0.5)

    def test_zwk2_negative_margin_discards_the_css_geometry(self):
        body = "body{margin:0} p{margin:0}</style><p>L</p><p style='margin-left:100mm'>M</p>"
        page = self.render("<style>@page{size:A5; margin:-5mm} " + body)
        self.assertAlmostEqual(float(page.mediabox.width), 210 * MM, delta=1)
        job = self.positions(self.render("<style>" + body))
        self.assertEqual(self.positions(page), job)     # laid out on the job's margins too

    def test_zwk2_unchanged_paper_is_not_rebuilt(self):
        body = "body{margin:0} p{margin:0}</style><p>L</p><p style='text-align:right'>R</p>"
        same = self.positions(self.render("<style>@page{size:A4; margin:10mm} " + body))["R"]
        job = self.positions(self.render("<style>@page{margin:10mm} " + body))["R"]
        self.assertAlmostEqual(same, job, delta=0.05)

    def test_zwk2_metric_margins_are_exact(self):
        page = self.render("<style>@page{size:A4; margin:10mm 20mm} body{margin:0} p{margin:0}"
                           "</style><p>L</p>")
        self.assertAlmostEqual(self.positions(page)["L"], 20 * MM, delta=0.1)

    def test_zwk2_beforeprint_rules_apply_to_the_paper(self):
        page = self.render("<script>addEventListener('beforeprint', function () {"
                           "var s = document.createElement('style'); s.textContent = '@page{size:A5}';"
                           "document.head.appendChild(s); });</script><p>x</p>",
                           Policy(javascript=True))
        self.assertAlmostEqual(float(page.mediabox.width), 148 * MM, delta=1)

    def test_zwk2_out_of_range_lengths_keep_the_job_paper(self):
        for css in ("@page{size:1e30px 1e30px}", "@page{size:calc(1e38px * 10) 100mm}",
                    "@page{margin:1e30px}"):
            page = self.render(f"<style>{css}</style><p>x</p>")
            self.assertAlmostEqual(float(page.mediabox.width), 210 * MM, delta=1, msg=css)

    def test_zwk2_failed_page_map_write_fails_the_print(self):
        rt = load()
        # The positive control's map must be writable by the sandboxed web
        # process: a fresh context, granted the directory before its first one.
        map_dir = tempfile.mkdtemp()
        context = rt.WebKit.WebContext()
        context.add_path_to_sandbox(map_dir, False)
        view = rt.WebKit.WebView(web_context=context)
        window = rt.Gtk.Window()
        window.set_child(view)
        window.present()
        loop = rt.GLib.MainLoop()
        view.connect("load-changed", lambda v, e: e == rt.WebKit.LoadEvent.FINISHED and loop.quit())
        view.load_uri(f"{SERVER.origin}/toc.html")
        loop.run()
        try:
            with self.assertRaises(PrintError):
                print_to_pdf(view, self.out, measure_only=True,
                             target_pages_file="/nonexistent-dir/pages.txt")
            # Opens, then the write fails (ENOSPC); a path that is not a regular
            # file is not removed (a symlink: /dev/full itself cannot be unlinked).
            full = os.path.join(map_dir, "full")
            os.symlink("/dev/full", full)
            with self.assertRaises(PrintError):
                print_to_pdf(view, self.out, measure_only=True, target_pages_file=full)
            self.assertTrue(os.path.lexists(full))
            ok_map = os.path.join(map_dir, "pages.txt")
            print_to_pdf(view, self.out, measure_only=True, target_pages_file=ok_map)
            self.assertTrue(os.path.getsize(ok_map))
        finally:
            window.destroy()
            shutil.rmtree(map_dir, ignore_errors=True)

    # zipreport/zwebkitgtk#4: a sheet with an @page rule, mutated through the
    # CSSOM once the rule's wrapper exists (the copy-on-write path reattaches it).
    ZWK4_STYLE = '<style>@page{size:A5;@top-center{content:"HEAD"}}p::after{content:" before"}</style>'

    def scripted_text(self, html):
        try:
            with Renderer(Policy(javascript=True)) as r:
                r.render_html(html, self.out, base_uri=f"{SERVER.origin}/")
        except RenderError as exc:
            self.fail(f"render failed: {exc}")
        return " ".join(" ".join(p.extract_text().split()) for p in PdfReader(self.out).pages)

    def zwk4(self, script, head=None):
        return self.scripted_text(f"{head or self.ZWK4_STYLE}<p>X</p>"
                                  f"<script>const s = document.styleSheets[0]; {script}</script>")

    def test_zwk4_set_property_after_reading_the_page_rule(self):
        text = self.zwk4("s.cssRules[0]; s.cssRules[1].style.setProperty('content', '\" after\"')")
        self.assertIn("X after", text)

    def test_zwk4_insert_rule_after_reading_the_page_rule(self):
        text = self.zwk4("s.cssRules[0]; s.insertRule('p::before{content:\"ins \"}', 2)")
        self.assertIn("ins X before", text)

    def test_zwk4_margin_rule_style_is_editable(self):
        text = self.zwk4("s.cssRules[0].cssRules[0].style.setProperty('content', '\"MARGIN\"')")
        self.assertIn("MARGIN", text)
        self.assertNotIn("HEAD", text)

    def test_zwk4_linked_sheet_after_reading_the_page_rule(self):
        head = '<link rel=stylesheet href="/zwk4.css">'
        text = self.zwk4("s.cssRules[0]; s.cssRules[1].style.setProperty('content', '\" after\"')",
                         head)
        self.assertIn("X after", text)

    def test_zwk4_page_rule_is_not_accepted_inside_a_style_rule(self):
        text = self.zwk4("let r; try { s.cssRules[1].insertRule('@page{}', 0); r = 'inserted'; } "
                         "catch (e) { r = e.name; } document.body.append(r)")
        self.assertIn("HierarchyRequestError", text)

    def test_zwk4_mutation_without_reading_the_page_rule(self):
        text = self.zwk4("s.cssRules[1].style.setProperty('content', '\" after\"')")
        self.assertIn("X after", text)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "out.pdf")

    def tearDown(self):
        self.tmp.cleanup()
        # Collect the test's leftover cycles (GObject wrappers among them) here,
        # on the GTK thread: collected on an HTTP server thread, they abort.
        gc.collect()

    def run_cli(self, *argv, stdin=None, cwd=None):
        import subprocess
        import sys

        return subprocess.run([sys.executable, "-m", "pyzwebkitgtk", *argv], input=stdin,
                              capture_output=True, timeout=120, cwd=cwd)

    def size_mm(self, data=None):
        reader = PdfReader(io.BytesIO(data) if data is not None else self.out)
        box = reader.pages[0].mediabox
        return round(float(box.width) / MM), round(float(box.height) / MM)

    def text(self):
        return PdfReader(self.out).pages[0].extract_text()

    def test_local_file_with_linked_stylesheet(self):
        res = self.run_cli(os.path.join(FIXTURES, "linked.html"), self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.size_mm(), (120, 120))
        self.assertIn(b"1 page(s)", res.stderr)

    def test_page_options_and_ignore_css(self):
        res = self.run_cli("-s", "A5", "-O", "landscape", "-T", "1cm", "--ignore-css-page",
                           os.path.join(FIXTURES, "page_size.html"), self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.size_mm(), (210, 148))

    def test_stdin_to_stdout_with_root(self):
        html = b'<link rel="stylesheet" href="linked.css"><p>from stdin</p>'
        res = self.run_cli("--root", FIXTURES, "-q", "-", "-", stdin=html)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.startswith(b"%PDF"))
        self.assertEqual(self.size_mm(res.stdout), (120, 120))
        self.assertNotIn(b"page(s)", res.stderr)

    def test_url_input(self):
        res = self.run_cli(f"{SERVER.origin}/landscape.html", self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.size_mm(), (210, 148))

    def test_url_input_limited_to_its_origin(self):
        with open(os.path.join(self.tmp.name, "cross.html"), "w", encoding="utf-8") as f:
            f.write(f'<img src="{OTHER.origin}/linked.css?cli-url-blocked"><p>x</p>')
        server = _Server(self.tmp.name)
        try:
            res = self.run_cli(f"{server.origin}/cross.html", self.out)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(any("cli-url-blocked" in p for p in OTHER.requests))
            res = self.run_cli("--allow-any", f"{server.origin}/cross.html", self.out)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(any("cli-url-blocked" in p for p in OTHER.requests))
        finally:
            server.close()

    def test_utf8_without_meta_charset(self):
        res = self.run_cli(os.path.join(FIXTURES, "utf8_nometa.html"), self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Olá, ação — ünïcode", self.text())

    def test_errors(self):
        res = self.run_cli("--root", os.path.join(FIXTURES, "nope"),
                           os.path.join(FIXTURES, "linked.html"), self.out)
        self.assertEqual(res.returncode, 2)
        self.assertIn(b"outside --root", res.stderr)
        res = self.run_cli(f"{SERVER.origin}/missing.html", self.out)
        self.assertEqual(res.returncode, 1)
        self.assertIn(b"HTTP 404", res.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_stdin_without_root_gets_no_local_files(self):
        html = b'<iframe src="linked.css" width="600" height="100"></iframe>'
        res = self.run_cli("-", self.out, stdin=html, cwd=FIXTURES)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("120mm", self.text())
        res = self.run_cli("--root", FIXTURES, "-", self.out, stdin=html)   # positive control
        self.assertIn("120mm", self.text())

    def test_server_refuses_listings_and_symlink_escapes(self):
        root = os.path.join(self.tmp.name, "root")
        os.mkdir(root)
        os.symlink("/etc/hostname", os.path.join(root, "escape.txt"))
        os.mkdir(os.path.join(root, "sub"))
        os.symlink("/etc/hostname", os.path.join(root, "sub", "index.html"))
        os.makedirs(os.path.join(root, "sub2", "index.html"))     # not a file: skipped by isfile()
        os.symlink("/etc/hostname", os.path.join(root, "sub2", "index.htm"))
        with open("/etc/hostname", encoding="utf-8") as f:
            secret = f.read().strip()
        page = os.path.join(root, "page.html")
        with open(page, "w", encoding="utf-8") as f:
            f.write('<iframe src="escape.txt"></iframe><iframe src="./"></iframe>'
                    '<iframe src="sub/"></iframe><iframe src="sub2/"></iframe><p>x</p>')
        res = self.run_cli(page, self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        text = self.text()
        self.assertNotIn(secret, text)
        self.assertNotIn("page.html", text)       # no directory listing

    def test_issue2_cli_allow_and_user_agent_and_dpi(self):
        with open(os.path.join(self.tmp.name, "cross.html"), "w", encoding="utf-8") as f:
            f.write(f'<img src="{OTHER.origin}/linked.css?cli-allow"><p>x</p>')
        page = os.path.join(self.tmp.name, "cross.html")
        res = self.run_cli("--allow", OTHER.origin, "--user-agent", "pzw-cli-agent/1",
                           "--dpi", "150", page, self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        agents = [h.get("User-Agent") for p, h in OTHER.headers if "cli-allow" in p]
        self.assertEqual(agents, ["pzw-cli-agent/1"])

    def test_issue2_cli_javascript_and_ready_message(self):
        html = (b"<p id=m>static</p><script>document.getElementById('m').textContent="
                b"'scripted'</script>")
        self.run_cli("-", self.out, stdin=html)
        self.assertIn("static", self.text())
        res = self.run_cli("--enable-javascript", "-", self.out, stdin=html)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("scripted", self.text())
        res = self.run_cli("--ready-message", "ready", f"{SERVER.origin}/ready.html", self.out)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("ready now", self.text())

    def test_issue2_cli_max_pages(self):
        res = self.run_cli("--max-pages", "1", f"{SERVER.origin}/toc.html", self.out)
        self.assertEqual(res.returncode, 1)
        self.assertIn(b"page limit", res.stderr)

    def test_issue2_cli_no_target_counter_on_stdin(self):
        with open(os.path.join(FIXTURES, "toc.html"), "rb") as f:
            html = f.read()
        res = self.run_cli("--root", FIXTURES, "-", self.out, stdin=html)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("One p2", self.text())
        res = self.run_cli("--no-target-counter", "--root", FIXTURES, "-", self.out, stdin=html)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("One p2", self.text())

    LINKED_ONLY = ('<link rel=stylesheet href="tc_linked.css"><div class=toc><a href="#s1">One</a> '
                   '<a href="#s2">Two</a></div><h1 id=s1>S1</h1><h1 id=s2>S2</h1>').encode()

    def test_issue10_cli_target_counter_resolves_a_linked_sheet(self):
        res = self.run_cli("--target-counter", "--root", FIXTURES, "-", self.out,
                           stdin=self.LINKED_ONLY)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("One p2 Two p3", " ".join(self.text().split()))

    def test_issue10_cli_default_stays_auto(self):
        res = self.run_cli("--root", FIXTURES, "-", self.out, stdin=self.LINKED_ONLY)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("One p Two p", " ".join(self.text().split()))

    def test_issue2_cli_stdin_honours_meta_charset(self):
        html = '<meta charset="iso-8859-1"><p>café crème</p>'.encode("latin-1")
        res = self.run_cli("-", self.out, stdin=html)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("café crème", self.text())

    def test_only_served_root_is_reachable(self):
        html = f'<img src="{OTHER.origin}/linked.css?cli-blocked"><p>x</p>'.encode()
        res = self.run_cli("--root", FIXTURES, "-", self.out, stdin=html)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(any("cli-blocked" in p for p in OTHER.requests))


if __name__ == "__main__":
    unittest.main()
