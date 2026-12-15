"""Render untrusted documents served by your own HTTP server.

    python examples/untrusted.py [OUT.pdf]

The document and its assets come from a local server (started here for the
example). The policy only allows that origin, so anything else the document
references (trackers, remote fonts, internal hosts) is never requested.
JavaScript stays off, and long or slow documents are cut off.
"""
import functools
import http.server
import pathlib
import sys
import threading

from pyzwebkitgtk import Policy, Renderer, RenderError

ASSETS = pathlib.Path(__file__).resolve().parent / "assets"

handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ASSETS))
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
origin = f"http://127.0.0.1:{server.server_address[1]}"

policy = Policy(
    javascript=False,              # the default
    allowed_origins=(origin,),     # the document's own origin must be listed
    timeout=20,                    # seconds for load + print; the web process is killed after
    max_pages=200,                 # needs pypdf: pip install 'pyzwebkitgtk[pdf]'
)

out = sys.argv[1] if len(sys.argv) > 1 else "untrusted.pdf"
try:
    with Renderer(policy) as renderer:
        result = renderer.render_url(f"{origin}/invoice.html", out)
    print(f"{result.path}: {result.pages} page(s)")
except RenderError as exc:
    sys.exit(f"rejected: {exc}")
finally:
    server.shutdown()
