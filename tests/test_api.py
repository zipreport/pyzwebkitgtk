"""Pure-Python API tests (no GI needed)."""
import json
import math
import subprocess
import sys
import unittest

from pyzwebkitgtk import PageSetup, Policy, Renderer, print_to_pdf
from pyzwebkitgtk.renderer import decode_html, origin_filter_rules


class PackageTests(unittest.TestCase):
    def test_import_and_construction_do_not_load_gi(self):
        code = ("import sys, pyzwebkitgtk as p; "
                "p.Renderer(p.Policy(javascript=True), ready_message='r').close(); "
                "p.PageSetup(size=(10, 10)); "
                "assert 'gi' not in sys.modules, 'gi imported'")
        subprocess.run([sys.executable, "-c", code], check=True)


class PageSetupTests(unittest.TestCase):
    def test_margins(self):
        self.assertIsNone(PageSetup().margins())
        self.assertEqual(PageSetup(margins_mm=5).margins(), (5.0, 5.0, 5.0, 5.0))
        self.assertEqual(PageSetup(margins_mm=(1, 2, 3, 4)).margins(), (1.0, 2.0, 3.0, 4.0))

    def test_validation(self):
        PageSetup(size="letter", orientation="landscape")
        PageSetup(size=(100, 150))
        for kwargs in ({"size": "B5"}, {"size": (100,)}, {"size": (0, 10)},
                       {"margins_mm": (1, 2, 3)}, {"margins_mm": -1},
                       {"orientation": "sideways"}):
            with self.assertRaises(ValueError, msg=kwargs):
                PageSetup(**kwargs)


class RendererOptionTests(unittest.TestCase):
    def test_ready_message_requires_javascript(self):
        with self.assertRaises(ValueError):
            Renderer(ready_message="ready")

    def test_target_counter_values(self):
        with self.assertRaises(ValueError):
            Renderer(target_counter="yes")


class PolicyValidationTests(unittest.TestCase):
    def test_issue2_policy_timeout_must_be_finite_and_positive(self):
        for bad in (0, -1, math.inf, math.nan):
            with self.assertRaises(ValueError, msg=bad):
                Policy(timeout=bad)
        Policy(timeout=0.5)
        Policy(timeout=60)

    def test_issue2_print_timeout_must_be_finite_and_positive(self):
        for bad in (0, -1, math.inf, math.nan):
            try:
                print_to_pdf(object(), "/nonexistent/out.pdf", timeout=bad)
            except ValueError as exc:
                self.assertIn("timeout", str(exc), bad)
            except Exception as exc:  # noqa: BLE001 - e.g. the runtime was loaded
                self.fail(f"timeout={bad!r} not rejected first: {exc!r}")
            else:
                self.fail(f"timeout={bad!r} accepted")

    def test_issue2_max_pages_must_be_positive(self):
        for bad in (0, -1):
            with self.assertRaises(ValueError, msg=bad):
                Policy(max_pages=bad)
        Policy(max_pages=1)
        Policy(max_pages=None)


class FilterRuleTests(unittest.TestCase):
    def test_rules(self):
        rules = origin_filter_rules(["http://Reports.local:8080", "https://cdn.example:443/",
                                     "file:///srv/my.docs/"])
        self.assertEqual(rules[0], {"trigger": {"url-filter": ".*"}, "action": {"type": "block"}})
        allowed = [r["trigger"]["url-filter"] for r in rules[1:]]
        self.assertEqual(allowed, ["^data:", "^blob:", "^about:", r"^http://reports\.local:8080/",
                                   r"^https://cdn\.example/", r"^file:///srv/my\.docs/"])
        self.assertTrue(all(r["action"]["type"] == "ignore-previous-rules" for r in rules[1:]))
        json.dumps(rules)

    def test_ipv6_origin(self):
        self.assertEqual(origin_filter_rules(["http://[::1]:8080"])[-1]["trigger"]["url-filter"],
                         r"^http://\[::1\]:8080/")

    def test_rejects_non_origins(self):
        for bad in ("ftp://x", "http://x/path", "reports:8080", "http://a*b", "http://x?q",
                    "http://u@x", "file://", "file:///", "file:///etc", "file:///a/../b/"):
            with self.assertRaises(ValueError, msg=bad):
                origin_filter_rules([bad])


class DecodeTests(unittest.TestCase):
    def test_charset(self):
        self.assertEqual(decode_html('<meta charset="latin-1">é'.encode("latin-1"))[-1], "é")
        self.assertEqual(decode_html("é".encode()), "é")
        self.assertEqual(decode_html(b'<meta charset="nope">x'), '<meta charset="nope">x')
        self.assertEqual(decode_html("é".encode("latin-1"), "iso-8859-1"), "é")


if __name__ == "__main__":
    unittest.main()
