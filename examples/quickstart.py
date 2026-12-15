"""Render a URL (or the bundled invoice) to PDF.

    python examples/quickstart.py [URL] [OUT.pdf]

Page size, margins and the header/footer margin boxes come from the
document's CSS (`examples/assets/invoice.css`).
"""
import pathlib
import sys

from pyzwebkitgtk import Renderer

HERE = pathlib.Path(__file__).resolve().parent
url = sys.argv[1] if len(sys.argv) > 1 else (HERE / "assets" / "invoice.html").as_uri()
out = sys.argv[2] if len(sys.argv) > 2 else "invoice.pdf"

with Renderer() as renderer:
    result = renderer.render_url(url, out)

print(f"{result.path}: {result.pages} page(s) in {result.total_s * 1000:.0f} ms "
      f"(load {result.load_s * 1000:.0f} ms, print {result.print_s * 1000:.0f} ms)")
