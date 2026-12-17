"""CLI option parsing (no GI needed)."""
import argparse
import contextlib
import io
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

from pyzwebkitgtk import cli
from pyzwebkitgtk.cli import build_parser, length_mm, main, page_size

NO_DISPLAY = {"DISPLAY": "", "WAYLAND_DISPLAY": "", "PYZWEBKITGTK_UNDER_XVFB": ""}


class CliParsingTests(unittest.TestCase):
    def test_lengths(self):
        self.assertEqual(length_mm("15"), 15.0)
        self.assertEqual(length_mm("1.5cm"), 15.0)
        self.assertAlmostEqual(length_mm("1in"), 25.4)
        self.assertAlmostEqual(length_mm("72pt"), 25.4)
        self.assertAlmostEqual(length_mm("96PX"), 25.4)
        for bad in ("", "-1mm", "10em", "abc"):
            with self.assertRaises(argparse.ArgumentTypeError, msg=bad):
                length_mm(bad)

    def test_page_sizes(self):
        self.assertEqual(page_size("letter"), "letter")
        self.assertEqual(page_size("100x150"), (100.0, 150.0))
        self.assertEqual(page_size("10x15cm"), (100.0, 150.0))
        for got, want in zip(page_size("4inx6in"), (101.6, 152.4)):
            self.assertAlmostEqual(got, want)
        for bad in ("A6", "100", "x150"):
            with self.assertRaises(argparse.ArgumentTypeError, msg=bad):
                page_size(bad)

    def test_defaults(self):
        args = build_parser().parse_args(["in.html", "out.pdf"])
        self.assertEqual((args.page_size, args.timeout, args.allow), ("A4", 60, []))
        self.assertFalse(args.enable_javascript or args.ignore_css_page or args.allow_any)

    def test_missing_input_is_usage_error(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(["/nonexistent/in.html", "out.pdf"])
        self.assertEqual(code, 2)
        self.assertIn("input not found", stderr.getvalue())

    def test_issue2_page_size_with_px_units(self):
        for got, want in zip(page_size("800pxx600px"), (800 * 25.4 / 96, 600 * 25.4 / 96)):
            self.assertAlmostEqual(got, want)
        self.assertEqual(page_size("100x150mm"), (100.0, 150.0))
        self.assertEqual(page_size("1inx30mm"), (25.4, 30.0))      # each side its own unit
        with self.assertRaises(argparse.ArgumentTypeError):
            page_size("800pxx")

    def test_issue2_url_origin_drops_userinfo(self):
        self.assertEqual(cli._url_origin("https://user:pw@Host.example:8443/p?q#f"),
                         "https://host.example:8443")
        self.assertEqual(cli._url_origin("http://[::1]:8080/x"), "http://[::1]:8080")
        self.assertEqual(cli._url_origin("https://example.com/a"), "https://example.com")

    def test_issue2_help_documents_every_option(self):
        undocumented = [a.option_strings for a in build_parser()._actions
                        if a.option_strings and not a.help]
        self.assertEqual(undocumented, [])

    def test_issue10_target_counter_option_parses(self):
        args = build_parser().parse_args(["in.html", "out.pdf", "--target-counter"])
        self.assertTrue(args.target_counter)

    def test_issue10_target_counter_option_is_in_help(self):
        help_text = " ".join(build_parser().format_help().split())
        self.assertIn("--target-counter resolve target-counter(attr(href), page) even when", help_text)

    def test_issue10_target_counter_options_are_exclusive(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as cm:
            build_parser().parse_args(["in.html", "out.pdf", "--target-counter",
                                       "--no-target-counter"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("not allowed with argument", stderr.getvalue())


class CliInputTests(unittest.TestCase):
    def test_issue2_dot_prefixed_input_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, ".drafts"))
            for rel in (".draft.html", os.path.join(".drafts", "p.html")):
                open(os.path.join(d, rel), "w").close()
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    code = main(["--root", d, os.path.join(d, rel), os.path.join(d, "o.pdf")])
                self.assertEqual(code, 2, rel)
                self.assertIn("dot-prefixed", stderr.getvalue())


class CliReexecTests(unittest.TestCase):
    def test_issue2_main_never_replaces_the_calling_process(self):
        # A valid input reaches the point where the program re-executes; the
        # invalid --max-pages then stops it before any rendering.
        with tempfile.TemporaryDirectory() as d:
            page = os.path.join(d, "p.html")
            open(page, "w").close()
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, NO_DISPLAY), \
                    mock.patch("shutil.which", return_value="/usr/bin/xvfb-run"), \
                    mock.patch("os.execve") as execve, \
                    contextlib.redirect_stderr(stderr):
                code = main(["--max-pages", "0", page, os.path.join(d, "o.pdf")])
        self.assertFalse(execve.called)     # not assert_not_called: it prints the env
        self.assertEqual(code, 2)

    def test_issue2_program_entry_reexecs_without_display(self):
        with tempfile.TemporaryDirectory() as d:
            page = os.path.join(d, "p.html")
            open(page, "w").close()
            with mock.patch.dict(os.environ, NO_DISPLAY), \
                    mock.patch("shutil.which", return_value="/usr/bin/xvfb-run"), \
                    mock.patch("os.execve", side_effect=SystemExit(99)) as execve:
                with self.assertRaises(SystemExit):
                    cli.run([page, os.path.join(d, "o.pdf")])
            argv = execve.call_args[0][1]
            self.assertEqual(argv[:2], ["/usr/bin/xvfb-run", "-a"])
            self.assertEqual(argv[-2:], [page, os.path.join(d, "o.pdf")])
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, NO_DISPLAY), \
                    mock.patch("shutil.which", return_value="/usr/bin/xvfb-run"), \
                    mock.patch("os.execve", side_effect=AssertionError("execve called")), \
                    contextlib.redirect_stderr(stderr):
                self.assertEqual(cli.run([os.path.join(d, "missing.html"), "o.pdf"]), 2)


class RootServerTests(unittest.TestCase):
    """The CLI's 127.0.0.1 file server, without GI."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        outside = os.path.join(self.tmp.name, "outside")
        os.mkdir(outside)
        self.secret_file = os.path.join(outside, "secret.txt")
        with open(self.secret_file, "w") as f:
            f.write("TOP-SECRET")
        root = self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(os.path.join(root, "sub"))
        os.makedirs(os.path.join(root, "sub2", "index.html"))
        os.makedirs(os.path.join(root, ".git"))
        os.makedirs(os.path.join(root, "assets"))
        for rel, text in (("page.html", "hello"), ("a.b.txt", "dotted"), (".secret", "TOP-SECRET"),
                          (".git/HEAD", "TOP-SECRET"), ("assets/x.css", "css")):
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        os.symlink(self.secret_file, os.path.join(root, "escape.txt"))
        os.symlink(os.path.join(root, ".git"), os.path.join(root, "gitlink"))
        os.symlink(self.secret_file, os.path.join(root, "sub", "index.html"))
        os.symlink(self.secret_file, os.path.join(root, "sub2", "index.htm"))
        self.server = cli._Server(root)

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def fetch(self, path):
        try:
            with urllib.request.urlopen(self.server.origin + path, timeout=10) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode(errors="replace")

    def test_issue2_confinement(self):
        self.assertEqual(self.fetch("/page.html"), (200, "hello"))        # positive control
        self.assertEqual(self.fetch("/assets/x.css"), (200, "css"))
        for path in ("/", "/assets/", "/escape.txt", "/sub/", "/sub2/"):
            status, body = self.fetch(path)
            self.assertEqual(status, 404, path)
            self.assertNotIn("TOP-SECRET", body, path)
            self.assertNotIn("page.html", body, path)

    def test_issue2_dotfiles_refused(self):
        for path in ("/.secret", "/.git/HEAD", "/%2esecret", "/assets/../.secret", "/gitlink/HEAD"):
            status, body = self.fetch(path)
            self.assertEqual(status, 404, path)
            self.assertNotIn("TOP-SECRET", body, path)
        self.assertEqual(self.fetch("/a.b.txt"), (200, "dotted"))         # a dot, not a prefix


if __name__ == "__main__":
    unittest.main()
