"""Packaging sanity tests for pyzwebkitgtk."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import pyzwebkitgtk  # noqa: E402


class PackageTests(unittest.TestCase):
    def test_version(self):
        self.assertRegex(pyzwebkitgtk.__version__, r"^\d+\.\d+\.\d+")

    def test_public_exports_exist(self):
        for name in ("WebKitEngine", "WebKitSession", "SecurityPolicy", "RenderError",
                     "RenderResult", "parse_page_css", "parse_page_orientation"):
            self.assertIn(name, pyzwebkitgtk.__all__)

    def test_target_counter_available(self):
        self.assertTrue(callable(pyzwebkitgtk.target_counter.uses_target_counter))



if __name__ == "__main__":
    unittest.main()
