"""Integration tests against a ZWebKitGTK runtime (skipped without one).

Run inside the fork's container under a display, e.g. scripts/test-container.sh.
"""
import functools
import http.server
import io
import os
import tempfile
import threading
import unittest

from pyzwebkitgtk import (PageSetup, Policy, PrintTimeout, Renderer, RenderError,
                          RuntimeUnavailable, load, print_to_pdf)

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
MM = 72 / 25.4

try:
    load()
    from pypdf import PdfReader
except (RuntimeUnavailable, ImportError) as exc:
    raise unittest.SkipTest(f"ZWebKitGTK runtime or pypdf unavailable: {exc}")


class _Server:
    def __init__(self, directory):
        self.requests = []
        server = self

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                server.requests.append(self.path)

            def end_headers(self):
                if "attachment" in self.path:
                    self.send_header("Content-Disposition", 'attachment; filename="x.html"')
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

    def test_script_navigation_is_blocked(self):
        # Prints only after the page's 1s ready message, i.e. well after the
        # script's navigation would have committed without the lock.
        self.render("nav_script.html", policy=Policy(javascript=True, timeout=10),
                    ready_message="ready")
        self.assertIn("original document", self.texts()[0])
        self.assertEqual(self.sizes_mm(), [(210, 297)])

    def _spin(self, ms):
        rt = load()
        loop = rt.GLib.MainLoop()
        rt.GLib.timeout_add(ms, loop.quit)
        loop.run()

    def test_finished_document_cannot_navigate_between_jobs(self):
        with Renderer(Policy(javascript=True), ready_message="ready") as r:
            r.render_url(f"{SERVER.origin}/late_nav.html", self.out)
            self._spin(1500)
        with Renderer() as r:
            r.render_url(f"{SERVER.origin}/late_refresh.html", self.out)
            self._spin(2000)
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
            with self.assertRaises(RenderError):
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
            with self.assertRaises(RenderError):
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
            with self.assertRaises(RenderError):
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
        with Renderer(Policy(max_pages=2)) as r, self.assertRaises(RenderError):
            r.render_url(f"{SERVER.origin}/toc.html", self.out)
        self.assertFalse(os.path.exists(self.out))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "out.pdf")

    def tearDown(self):
        self.tmp.cleanup()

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

    def test_only_served_root_is_reachable(self):
        html = f'<img src="{OTHER.origin}/linked.css?cli-blocked"><p>x</p>'.encode()
        res = self.run_cli("--root", FIXTURES, "-", self.out, stdin=html)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(any("cli-blocked" in p for p in OTHER.requests))


if __name__ == "__main__":
    unittest.main()
