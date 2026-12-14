"""Unit tests for pyzwebkitgtk.target_counter (pure Python, no GI needed)."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))

from pyzwebkitgtk import target_counter as T  # noqa: E402


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class TargetCounterTests(unittest.TestCase):
    def test_detection(self):
        self.assertTrue(T.uses_target_counter(
            "<style>a::after{content: target-counter(attr(href), page)}</style>"))
        self.assertFalse(T.uses_target_counter(
            "<style>a::after{content: target-counter('#x', page)}</style>"))
        self.assertFalse(T.uses_target_counter("<style>a::after{content: 'x'}</style>"))

    def test_find_pseudo(self):
        self.assertEqual(T.find_pseudo(
            "<style>a::after{content: target-counter(attr(href), page)}</style>"), "::after")
        self.assertEqual(T.find_pseudo(
            "<style>a:before{content: target-counter(attr(href), page)}</style>"), "::before")
        self.assertIsNone(T.find_pseudo("<style>a::after{content: 'plain'}</style>"))
        self.assertIsNone(T.find_pseudo("<p>x</p>"))

    def test_page_map(self):
        with tempfile.TemporaryDirectory() as d:
            good = write(os.path.join(d, "pages.txt"), "alpha 1\nbeta 2\n")
            self.assertEqual(T.read_page_map(good), {"alpha": 1, "beta": 2})
            partly = write(os.path.join(d, "partial.txt"),
                           "alpha 3\n\nthree words here\nbeta notanumber\n")
            self.assertEqual(T.read_page_map(partly), {"alpha": 3})
            self.assertEqual(T.read_page_map(os.path.join(d, "nope.txt")), {})

    def test_hrefs_and_overrides(self):
        html = ('<p><a href="#one">1</a> <a href="#two">2</a> <a href="#one">again</a>'
                ' <a href="http://example.com/#three">external</a></p>')
        self.assertEqual(T.href_targets(html), ["one", "two"])
        ov = T.build_overrides(html, {"one": 4}, "::after")
        self.assertEqual(ov, 'a[href="#one"]::after{content:"4" !important;}')
        self.assertNotIn("two", T.build_overrides(html, {}, "::after"))


if __name__ == "__main__":
    unittest.main()
