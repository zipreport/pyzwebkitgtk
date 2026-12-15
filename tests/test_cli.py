"""CLI option parsing (no GI needed)."""
import argparse
import contextlib
import io
import unittest

from pyzwebkitgtk.cli import build_parser, length_mm, main, page_size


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


if __name__ == "__main__":
    unittest.main()
