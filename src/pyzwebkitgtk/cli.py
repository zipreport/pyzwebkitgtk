"""``pyzwebkitgtk`` command: convert an HTML file or URL to PDF.

    pyzwebkitgtk [options] INPUT OUTPUT

INPUT is a local HTML file, an http(s) URL, or ``-`` (HTML on stdin); OUTPUT is
a PDF path or ``-`` (stdout). Local files are served from a temporary HTTP
server on 127.0.0.1 rooted at the file's directory (``--root`` to widen it), so
relative stylesheets, images and fonts load; documents may only load from that
server (plus ``--allow`` origins); URL input may load only from the URL's
origin (plus ``--allow``). ``--allow-any`` lifts the filter. Stdin input gets no local files unless
``--root`` is given. The server never lists directories, follows symlinks
out of the root, or serves dot-prefixed paths (``.git/``, ``.env``); every
other file under the root is readable by the document.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import os
import re
import shutil
import sys
import tempfile
import threading
from urllib.parse import quote, urlsplit

from . import __version__
from .page import PAPER_SIZES, PageSetup
from .renderer import Policy, Renderer, RenderError, decode_html
from .runtime import RuntimeUnavailable

_XVFB_MARKER = "PYZWEBKITGTK_UNDER_XVFB"
DEFAULT_MARGIN_MM = 10.0
_LENGTH = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(mm|cm|in|pt|px)?\s*", re.I)
_TO_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "px": 25.4 / 96}
_PAGE_WXH = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(mm|cm|in|pt|px)?\s*x"
                       r"\s*(\d+(?:\.\d+)?)\s*(mm|cm|in|pt|px)?\s*", re.I)


def length_mm(text: str) -> float:
    """``"15"``, ``"15mm"``, ``"1.5cm"``, ``"0.5in"``, ``"36pt"``, ``"96px"`` -> mm."""
    match = _LENGTH.fullmatch(text)
    if not match:
        raise argparse.ArgumentTypeError(f"invalid length: {text!r}")
    return float(match.group(1)) * _TO_MM[(match.group(2) or "mm").lower()]


def page_size(text: str):
    """A paper name (``A4``, ``Letter``...) or ``WIDTHxHEIGHT`` (mm by default)."""
    if text.lower() in PAPER_SIZES:
        return text
    match = _PAGE_WXH.fullmatch(text)
    if not match:
        raise argparse.ArgumentTypeError(
            f"invalid page size {text!r}: use {', '.join(sorted(PAPER_SIZES))} or WxH, e.g. 100x150mm")
    width, width_unit, height, height_unit = match.groups()
    height_unit = (height_unit or "mm").lower()
    width_unit = (width_unit or height_unit).lower()
    return (float(width) * _TO_MM[width_unit], float(height) * _TO_MM[height_unit])


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pyzwebkitgtk",
        description="Convert HTML to PDF with ZWebKitGTK (native CSS Paged Media).",
        epilog="Page size and margins from the document's @page rules win unless "
               "--ignore-css-page is given; the options below are the defaults for "
               "what CSS leaves on auto.")
    p.add_argument("input", help="HTML file, http(s) URL, or - for stdin")
    p.add_argument("output", help="PDF file, or - for stdout")
    page = p.add_argument_group("page")
    page.add_argument("-s", "--page-size", type=page_size, default="A4", metavar="SIZE",
                      help="A3, A4, A5, Letter, Legal or WxH, e.g. 100x150mm (default A4)")
    page.add_argument("-O", "--orientation", choices=("portrait", "landscape"),
                      type=str.lower, help="paper orientation (default portrait)")
    for flag, name in (("-T", "top"), ("-R", "right"), ("-B", "bottom"), ("-L", "left")):
        page.add_argument(flag, f"--margin-{name}", type=length_mm, metavar="LEN",
                          help=f"{name} margin, e.g. 15mm, 1cm, 0.5in (default: GTK's paper "
                           f"default; 10mm once any margin is given)")
    page.add_argument("--ignore-css-page", action="store_true",
                      help="use these page options even if the document's @page sets size/margins")
    doc = p.add_argument_group("document")
    doc.add_argument("--root", metavar="DIR",
                     help="directory served for a local INPUT (default: its directory; "
                          "for stdin: none)")
    doc.add_argument("--allow", action="append", default=[], metavar="ORIGIN",
                     help="also allow loads from this origin (repeatable), "
                          "e.g. https://fonts.gstatic.com")
    doc.add_argument("--allow-any", action="store_true",
                     help="allow loads from anywhere (no origin filter)")
    doc.add_argument("--enable-javascript", action="store_true", help="run page scripts")
    doc.add_argument("--ready-message", metavar="NAME",
                     help="wait until the page calls window.webkit.messageHandlers.NAME"
                          ".postMessage() (implies --enable-javascript)")
    target = doc.add_mutually_exclusive_group()
    target.add_argument("--target-counter", action="store_true",
                        help="resolve target-counter(attr(href), page) even when the HTML "
                             "does not mention it (rules only in same-origin linked, "
                             "@import-ed or script-adopted style sheets)")
    target.add_argument("--no-target-counter", action="store_true",
                        help="do not resolve target-counter(attr(href), page)")
    doc.add_argument("--user-agent", metavar="UA", help="User-Agent sent with every request")
    doc.add_argument("--dpi", type=int,
                     help="print resolution for rasterised content (default: GTK's)")
    limits = p.add_argument_group("limits")
    limits.add_argument("--timeout", type=float, default=60, metavar="SECONDS",
                        help="load + print time limit (default 60)")
    limits.add_argument("--max-pages", type=int, metavar="N",
                        help="fail if the PDF has more pages (needs pypdf)")
    p.add_argument("-q", "--quiet", action="store_true", help="no summary on stderr")
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    return p


class _Server:
    """Serves a directory on 127.0.0.1 on an ephemeral port."""

    def __init__(self, root):
        handler = functools.partial(_RootHandler, directory=root)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.origin = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, relpath):
        return f"{self.origin}/{quote(relpath.replace(os.sep, '/'))}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class _RootHandler(http.server.SimpleHTTPRequestHandler):
    """Serves files under ``directory`` only: no listings, no symlink escapes."""

    def log_message(self, *args):
        pass

    def list_directory(self, path):
        self.send_error(404)
        return None

    def send_head(self):
        root = os.path.realpath(self.directory)
        path = self.translate_path(self.path)
        if _dot_prefixed(os.path.relpath(path, self.directory)):
            self.send_error(404)      # dotfiles and dot-directories (.git, .env)
            return None
        candidates = [path]
        if os.path.isdir(path):   # every index file the base class might serve, not just the dir
            names = getattr(self, "index_pages", ("index.html", "index.htm"))
            candidates += [os.path.join(path, name) for name in names]
        for candidate in candidates:
            real = os.path.realpath(candidate)
            # Outside the root, or reached through a symlink into a dot path.
            if os.path.commonpath([root, real]) != root or _dot_prefixed(os.path.relpath(real, root)):
                self.send_error(404)
                return None
        return super().send_head()


def _dot_prefixed(relpath):
    return any(s.startswith(".") for s in relpath.split(os.sep) if s not in ("", "."))


def _maybe_reexec_under_xvfb(argv):
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get(_XVFB_MARKER):
        return
    xvfb = shutil.which("xvfb-run")
    if xvfb:
        env = dict(os.environ, **{_XVFB_MARKER: "1"})
        os.execve(xvfb, [xvfb, "-a", sys.executable, "-m", "pyzwebkitgtk", *argv], env)


def _url_origin(url):
    """``scheme://host[:port]`` of ``url``, without userinfo."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port is not None else ""
    return f"{parts.scheme.lower()}://{host}{port}"


def run(argv=None) -> int:
    """Program entry point: like :func:`main`, but re-executes itself under
    ``xvfb-run`` when there is no display."""
    return main(argv, reexec=True)


def main(argv=None, *, reexec: bool = False) -> int:
    """Run the command in this process and return its exit status. With
    ``reexec`` (the program entry point), replace the process with one under
    ``xvfb-run`` when there is no display, once the input is validated."""
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(argv)

    is_url = re.match(r"^https?://", args.input, re.I) is not None
    margins = (args.margin_top, args.margin_right, args.margin_bottom, args.margin_left)
    if all(m is None for m in margins):
        margins = None
    else:
        margins = tuple(DEFAULT_MARGIN_MM if m is None else m for m in margins)
    try:
        setup = PageSetup(size=args.page_size, orientation=args.orientation, margins_mm=margins)
    except ValueError as exc:
        return _fail(f"invalid page options: {exc}", 2)

    if not is_url and args.input != "-":
        path = os.path.realpath(args.input)
        if not os.path.isfile(path):
            return _fail(f"input not found: {args.input}", 2)
        root = os.path.realpath(args.root or os.path.dirname(path))
        if os.path.commonpath([root, path]) != root:
            return _fail(f"input {args.input} is outside --root {root}", 2)
        if _dot_prefixed(os.path.relpath(path, root)):
            return _fail(f"input {args.input} is a dot-prefixed path, which is never served", 2)
    if reexec:
        _maybe_reexec_under_xvfb(argv)   # before stdin is read: the new process reads it

    server = None
    tmp = None
    try:
        if is_url:
            origins = None if args.allow_any else (_url_origin(args.input), *args.allow)
        else:
            if args.input == "-":
                html = decode_html(sys.stdin.buffer.read())
                if args.root:
                    root = os.path.realpath(args.root)
                else:   # untrusted stdin HTML gets no local files by default
                    tmp = tempfile.mkdtemp(prefix="pyzwebkitgtk-cli-")
                    root = os.path.join(tmp, "root")
                    os.mkdir(root)
            server = _Server(root)
            origins = None if args.allow_any else (server.origin, *args.allow)

        policy = Policy(javascript=args.enable_javascript or bool(args.ready_message),
                        allowed_origins=origins, timeout=args.timeout,
                        max_pages=args.max_pages)
        out = args.output
        if out == "-":
            tmp = tmp or tempfile.mkdtemp(prefix="pyzwebkitgtk-cli-")
            out = os.path.join(tmp, "out.pdf")
        with Renderer(policy, page_setup=setup, css_page_size=not args.ignore_css_page,
                      target_counter=(False if args.no_target_counter
                                      else True if args.target_counter else "auto"),
                      dpi=args.dpi, user_agent=args.user_agent,
                      ready_message=args.ready_message) as renderer:
            if is_url:
                result = renderer.render_url(args.input, out)
            elif args.input == "-":
                result = renderer.render_html(html, out, base_uri=server.url(""))
            else:
                result = renderer.render_url(server.url(os.path.relpath(path, root)), out)
        if args.output == "-":
            with open(out, "rb") as f:
                shutil.copyfileobj(f, sys.stdout.buffer)
            sys.stdout.buffer.flush()
        if not args.quiet:
            pages = f"{result.pages} page(s), " if result.pages is not None else ""
            where = "stdout" if args.output == "-" else result.path
            print(f"{where}: {pages}{result.total_s * 1000:.0f} ms", file=sys.stderr)
        return 0
    except (RenderError, RuntimeUnavailable) as exc:
        return _fail(str(exc), 1)
    except ValueError as exc:
        return _fail(str(exc), 2)
    finally:
        if server is not None:
            server.close()
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)


def _fail(message, code):
    print(f"pyzwebkitgtk: error: {message}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(run())
