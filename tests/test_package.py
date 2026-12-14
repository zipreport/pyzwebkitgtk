"""Packaging sanity tests for pyzwebkitgtk."""
import importlib.resources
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

    def test_vendor_asset_is_packaged(self):
        asset = importlib.resources.files("pyzwebkitgtk") / "vendor" / "paged.polyfill.js"
        data = asset.read_bytes()
        self.assertGreater(len(data), 100_000)
        self.assertIn(b"Paged.js", data[:200])
        lic = importlib.resources.files("pyzwebkitgtk") / "vendor" / "LICENSE.pagedjs.txt"
        text = lic.read_text(encoding="utf-8")
        self.assertIn("MIT License", text)
        self.assertIn("Adam Hyde", text)


if __name__ == "__main__":
    unittest.main()
