"""Render an HTML string with a table of contents that uses target-counter().

    python examples/report_toc.py [OUT.pdf]

The renderer detects `target-counter(attr(href), page)` and resolves it with a
measure pass plus a second print; only the TOC links get page numbers (the
"see also" link in the body does not). `leader()` is not supported, so the
numbers are right-aligned with flexbox instead.
"""
import sys

from pyzwebkitgtk import Renderer

CHAPTERS = ["Summary", "Revenue", "Costs", "Outlook"]

toc = "".join(f'<li><a href="#ch{i}">{title}</a></li>' for i, title in enumerate(CHAPTERS))
body = "".join(
    f'<section id="ch{i}"><h1>{title}</h1>'
    + "<p>Lorem ipsum dolor sit amet, consectetur adipiscing elit.</p>" * 40
    + ("<p>See also <a href=\"#ch0\">the summary</a>.</p>" if i else "")
    + "</section>"
    for i, title in enumerate(CHAPTERS))

html = f"""<!doctype html><html><head><style>
@page {{ size: A5; margin: 15mm; @bottom-center {{ content: counter(page); }} }}
body {{ font: 10pt/1.4 serif; }}
section {{ break-before: page; }}
.toc a {{ display: flex; text-decoration: none; color: inherit; }}
.toc a::after {{ content: target-counter(attr(href), page); margin-left: auto; }}
</style></head><body>
<h1>Annual report</h1>
<ul class="toc">{toc}</ul>
{body}
</body></html>"""

out = sys.argv[1] if len(sys.argv) > 1 else "report.pdf"
with Renderer() as renderer:
    result = renderer.render_html(html, out)
print(f"{result.path}: {result.pages} page(s)")
