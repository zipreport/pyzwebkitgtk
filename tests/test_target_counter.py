"""Unit tests for pyzwebkitgtk.target_counter (pure Python, no GI needed)."""
import json
import os
import tempfile
import time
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

    def test_overrides_set_the_page_property_per_resolved_link(self):
        css = T.build_overrides(TOC, {"one": 4, "a b": 7})
        self.assertEqual(css.splitlines(), [
            '*{--zwebkit-tc:" "}',
            '[href="#one"]{--zwebkit-tc:"4"}',
            '[href="#a%20b"]{--zwebkit-tc:"7"}',
        ])
        self.assertEqual(T.build_overrides(TOC, {}), '*{--zwebkit-tc:" "}')

    def test_issue4_overrides_do_not_grow_with_links_times_selectors(self):
        n = 15_000
        html = ("<style>" + ",".join(f".c{j} a::after" for j in range(4))
                + "{content:leader('.') target-counter(attr(href), page)}</style>"
                + "".join(f'<a href="#s{i}">x</a>' for i in range(n)))
        css = T.build_overrides(html, {f"s{i}": i for i in range(n)})
        self.assertEqual(len(css.splitlines()), n + 1)
        self.assertLess(len(css), 40 * n)

    def pages_in(self, script):
        args = script[script.index("JSON.parse(") + len("JSON.parse("):]
        return json.loads(json.JSONDecoder().raw_decode(args)[0])

    def test_issue16_number_script_holds_the_page_per_resolved_link(self):
        script = T.build_number_script(TOC, {"one": 4, "a b": 7})
        self.assertEqual(self.pages_in(script), {"#one": 4, "#a%20b": 7})
        self.assertEqual(self.pages_in(T.build_number_script(TOC, {})), {})

    def test_issue16_number_script_quotes_hostile_links(self):
        href = '#`${x}\u2028\\'
        script = T.build_number_script(f"<a href='{href}'>x</a>", {href[1:]: 3})
        self.assertEqual(self.pages_in(script), {href: 3})
        self.assertTrue(script.isascii())

    def test_issue16_number_script_size_is_bounded(self):
        k, long = 1000, "y" * 5000
        html = "".join(f'<a href="#s{i}{long}">x</a>' for i in range(k))
        with self.assertRaisesRegex(ValueError, "exceed"):
            T.build_number_script(html, {f"s{i}{long}": i for i in range(k)})
        wide = "".join(f'<a href="#{"漢" * 25}{i}">x</a>' for i in range(30_000))
        T.build_number_script(wide, {f"{'漢' * 25}{i}": i for i in range(30_000)})   # 1 per character
        self.assertEqual(self.pages_in(T.build_number_script(html, {f"s0{long}": 1})),
                         {f"#s0{long}": 1})

    def test_issue4_rewrite_script_uses_the_target_pattern(self):
        script = T.REWRITE_SCRIPT
        args = script[script.index("new RegExp(") + len("new RegExp("):]
        source, end = json.JSONDecoder().raw_decode(args)
        flags, _ = json.JSONDecoder().raw_decode(args[end:].lstrip(", "))
        self.assertEqual(source, T._TARGET.pattern)
        self.assertEqual(sorted(flags), ["g", "i"])

    def test_issue9_unquoted_href_is_a_target(self):
        self.assertEqual(T.href_targets('<a href=#s1>x</a><a href="#s2">y</a>'),
                         [("#s1", "s1"), ("#s2", "s2")])

    def test_issue9_quoted_mixed_case_and_newline_still_found(self):
        self.assertEqual(T.href_targets('<A\nHREF="#a">x</A><a class=x href=\'#b\'>y</a>'),
                         [("#a", "a"), ("#b", "b")])

    def test_issue9_unquoted_non_fragment_href_is_not_a_target(self):
        self.assertEqual(T.href_targets('<a href=http://x/#y>x</a><a href="#z">z</a>'),
                         [("#z", "z")])

    def test_issue9_unclosed_quoted_href_is_not_a_target(self):
        self.assertEqual(T.href_targets('<a href="#s1>One</a>'), [])

    def test_issue9_attribute_name_starting_with_equals_does_not_stop_the_scan(self):
        self.assertEqual(T.href_targets("<a =x href=#s1>x</a>"), [("#s1", "s1")])

    def test_issue9_href_after_a_lookalike_attribute_is_found(self):
        for html_text in ('<a data-href="#x" href="#y">L</a>', '<a @href="#x" href="#y">L</a>'):
            with self.subTest(html_text):
                self.assertEqual(T.href_targets(html_text), [("#y", "y")])

    def test_issue9_unquoted_text_in_another_value_does_not_override_a_quoted_href(self):
        for html_text in ('<a title="use href=#x to jump" href="#y">L</a>',
                          '<a data-next=/p?href=#x href="#y">L</a>', '<a @href=#x href="#y">L</a>'):
            with self.subTest(html_text):
                self.assertEqual(T.href_targets(html_text), [("#y", "y")])

    def test_issue9_unquoted_value_ends_at_whitespace(self):
        self.assertEqual(T.href_targets("<a href=#s1 class=c>x</a>"), [("#s1", "s1")])

    def test_issue9_unquoted_uppercase_href_is_a_target(self):
        self.assertEqual(T.href_targets("<A HREF=#s1>x</A>"), [("#s1", "s1")])

    def test_issue9_html_whitespace_around_equals(self):
        self.assertEqual(T.href_targets('<a href = #s1>x</a><a href\n=\n"#s2">y</a>'),
                         [("#s1", "s1"), ("#s2", "s2")])

    def test_issue9_quotes_in_comments_and_raw_text_do_not_hide_links(self):
        for junk in ('<!-- <a href="#old> -->', '<textarea><a title="></textarea>',
                     '<script>var s = \'<a title="\';</script>', '<style>/* <a x=" */</style>'):
            with self.subTest(junk):
                self.assertEqual(T.href_targets(junk + '<a href="#s1">One</a> <p class="c">'),
                                 [("#s1", "s1")])

    def test_issue9_only_html_whitespace_ends_an_unquoted_value(self):
        self.assertEqual(T.href_targets("<a href=#s1\xa0x>One</a>"), [("#s1\xa0x", "s1\xa0x")])

    def test_css_string_escapes(self):
        self.assertEqual(T.css_string('a"b\\c\nd'), '"a\\"b\\\\c\\a d"')

    def test_issue2_parsing_is_linear(self):
        n = 60_000
        head = "<style>a::after{content:target-counter(attr(href), page)}</style><a href='#x'>x</a>"
        cases = {"brace-free style run": "<style>" + "a" * n + "</style>",
                 "unclosed <a": "<a " * (n // 3),
                 "unclosed <style": "<style " * (n // 7),
                 "unclosed comments": "<style>" + "/* " * (n // 3) + "</style>",
                 "spaces in content": ("<style>a::after{content:target-counter(attr(href), page)"
                                       + " " * n + "x}</style>")}
        for name, body in cases.items():
            with self.subTest(name):
                started = time.perf_counter()
                T.build_overrides(head + body, {"x": 1})
                self.assertLess(time.perf_counter() - started, 1.0, name)

    def test_issue2_override_size_is_bounded(self):
        k, long = 1000, "y" * 5000
        html = ("<style>a::after{content:target-counter(attr(href), page)}</style>"
                + "".join(f'<a href="#s{i}{long}">x</a>' for i in range(k)))
        started = time.perf_counter()
        with self.assertRaisesRegex(ValueError, "exceed"):
            T.build_overrides(html, {f"s{i}{long}": i for i in range(k)})
        self.assertLess(time.perf_counter() - started, 2.0)
        css = T.build_overrides(html, {f"s0{long}": 1})       # one resolved link: fine
        self.assertEqual(css.splitlines()[1], f'[href="#s0{long}"]{{--zwebkit-tc:"1"}}')

    def test_issue2_non_ascii_text_before_style(self):
        html = ("<title>İçindekiler İİİ</title><style>.toc a::after"
                "{content: target-counter(attr(href), page)}</style>")
        self.assertEqual([r[0] for r in T.find_rules(html)], [".toc a"])

    def test_issue2_escaped_trailing_space_stays_in_the_selector(self):
        html = "<style>.x\\ ::after{content: target-counter(attr(href), page)}</style>"
        self.assertEqual([r[0] for r in T.find_rules(html)], [".x\\ "])

    def test_issue2_css_string_escapes_control_characters(self):
        self.assertEqual(T.css_string("a\x0cb\x00"), '"a\\c b\\0 "')
        quoted = T.css_string("x\x0c}\x00\x1f\x7fy")
        self.assertFalse([c for c in quoted if ord(c) < 0x20 or ord(c) == 0x7f], quoted)
        self.assertTrue(quoted.startswith('"') and quoted.endswith('"'))
        self.assertEqual(T.css_string("a b#é"), '"a b#é"')

    def test_page_map(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "pages.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write("alpha 1\nbeta 2\n\nthree words 3\nbad x\n")
            self.assertEqual(T.read_page_map(path), {"alpha": 1, "beta": 2, "three words": 3})
            self.assertEqual(T.read_page_map(os.path.join(d, "missing.txt")), {})


if __name__ == "__main__":
    unittest.main()
