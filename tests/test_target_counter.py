"""Unit tests for pyzwebkitgtk.target_counter (pure Python, no GI needed)."""
import os
import tempfile
import unittest

from pyzwebkitgtk import target_counter as T

TOC = """<style>
/* .ignored a::after { content: target-counter(attr(href), page) } */
.toc a::after, .toc a:before { content: leader('.') target-counter(attr(href), page) !important; }
p a::after { content: "x"; }
</style>
<ul class="toc"><li><a href="#one">1</a></li><li><a href='#two&amp;b'>2</a></li></ul>
<p><a href="#one">again</a> <a href="http://example.com/#three">ext</a> <a href="#">top</a>
<a href="#a%20b">enc</a></p>"""


class TargetCounterTests(unittest.TestCase):
    def test_detection(self):
        self.assertTrue(T.uses_target_counter("a::after{content: target-counter( attr(href) , page)}"))
        self.assertFalse(T.uses_target_counter("a::after{content: target-counter('#x', page)}"))

    def test_find_rules_scopes_selectors_and_keeps_content(self):
        self.assertEqual(T.find_rules(TOC), [
            (".toc a", "::after", "leader('.') target-counter(attr(href), page) !important"),
            (".toc a", "::before", "leader('.') target-counter(attr(href), page) !important"),
        ])
        self.assertEqual(T.find_rules("<p>x</p>"), [])

    def test_find_rules_selector_lists_and_at_rules(self):
        html = ('<style>@import url(x.css);\n:is(.a, .b) a::after, nav a::before '
                '{ content: target-counter(attr(href), page) }</style>')
        self.assertEqual([r[:2] for r in T.find_rules(html)],
                         [(":is(.a, .b) a", "::after"), ("nav a", "::before")])

    def test_href_targets(self):
        self.assertEqual(T.href_targets(TOC),
                         [("#one", "one"), ("#two&b", "two&b"), ("#a%20b", "a b")])

    def test_overrides_only_for_rule_selectors(self):
        css = T.build_overrides(TOC, {"one": 4, "a b": 7})
        self.assertEqual(css.splitlines(), [
            '.toc a[href="#one"]::after{content:leader(\'.\') "4" !important}',
            '.toc a[href="#one"]::before{content:leader(\'.\') "4" !important}',
            '.toc a[href="#a%20b"]::after{content:leader(\'.\') "7" !important}',
            '.toc a[href="#a%20b"]::before{content:leader(\'.\') "7" !important}',
        ])
        self.assertEqual(T.build_overrides(TOC, {}), "")

    def test_css_string_escapes(self):
        self.assertEqual(T.css_string('a"b\\c\nd'), '"a\\"b\\\\c\\a d"')

    def test_page_map(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "pages.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write("alpha 1\nbeta 2\n\nthree words 3\nbad x\n")
            self.assertEqual(T.read_page_map(path), {"alpha": 1, "beta": 2, "three words": 3})
            self.assertEqual(T.read_page_map(os.path.join(d, "missing.txt")), {})


if __name__ == "__main__":
    unittest.main()
