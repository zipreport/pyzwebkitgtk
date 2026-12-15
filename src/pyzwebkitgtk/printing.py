"""Print any loaded ``WebKit.WebView`` to PDF with ZWebKitGTK's paged-media path.

Works with views created by :class:`pyzwebkitgtk.Renderer` or by your own
application (e.g. a browser built directly on ``gi.repository.WebKit``).
"""
from __future__ import annotations

import math
import os
import pathlib
from typing import TYPE_CHECKING

from .runtime import load

if TYPE_CHECKING:
    from .page import PageSetup

# ZWebKitGTK print settings (forwarded to the web process per print job).
SETTING_CSS_PAGE_SIZE = "zwebkit-css-page-size"
SETTING_TARGET_PAGES_ONLY = "zwebkit-target-pages-only"
SETTING_TARGET_PAGES_FILE = "zwebkit-target-pages-file"


class PrintError(RuntimeError):
    """The print operation failed."""


class PrintTimeout(PrintError):
    """The print operation did not finish in time (it was cancelled)."""


def print_to_pdf(web_view, path: str | os.PathLike, *, page_setup: PageSetup | None = None,
                 css_page_size: bool = True, dpi: int | None = None,
                 timeout: float | None = None, measure_only: bool = False,
                 target_pages_file: str | os.PathLike | None = None) -> None:
    """Print the page loaded in ``web_view`` to the PDF file ``path``.

    Blocks until the PDF is written, running a nested GLib main loop; call it
    from the GTK (main) thread.

    ``page_setup``: a :class:`~pyzwebkitgtk.PageSetup` (default: GTK's default
    paper). ``css_page_size``: let the document's ``@page`` size/margins override
    it. ``timeout``: seconds before :class:`PrintTimeout` is raised; WebKit has no
    way to cancel a print, so the view's web process is terminated (reload the
    view before reusing it). ``measure_only`` and ``target_pages_file`` drive the
    target-counter measure pass: paginate without painting and write the
    ``element-id page`` map to ``target_pages_file`` (a path the web process can
    write; with the WebKit sandbox, register it with
    ``WebContext.add_path_to_sandbox`` before the first web process starts).
    """
    if timeout is not None and not (isinstance(timeout, (int, float))
                                    and math.isfinite(timeout) and timeout > 0):
        raise ValueError(f"timeout must be None or a finite number > 0: {timeout!r}")
    rt = load()
    path = os.path.abspath(os.fspath(path))
    settings = rt.Gtk.PrintSettings()
    # GTK names its file printer with a translated string.
    settings.set(rt.Gtk.PRINT_SETTINGS_PRINTER, rt.GLib.dgettext("gtk40", "Print to File"))
    settings.set(rt.Gtk.PRINT_SETTINGS_OUTPUT_URI, pathlib.Path(path).as_uri())
    settings.set(rt.Gtk.PRINT_SETTINGS_OUTPUT_FILE_FORMAT, "pdf")
    if dpi:
        settings.set_resolution(int(dpi))
    settings.set_bool(SETTING_CSS_PAGE_SIZE, css_page_size)
    settings.set_bool(SETTING_TARGET_PAGES_ONLY, measure_only)
    if target_pages_file:
        settings.set(SETTING_TARGET_PAGES_FILE, os.fspath(target_pages_file))

    op = rt.WebKit.PrintOperation.new(web_view)
    op.set_print_settings(settings)
    if page_setup is not None:
        op.set_page_setup(page_setup.to_gtk())

    loop = rt.GLib.MainLoop()
    state = {"done": False, "error": None, "timed_out": False}

    def on_failed(_op, error):
        state["error"] = error.message

    def on_finished(_op):
        state["done"] = True
        loop.quit()

    def on_timeout():
        state["timed_out"] = True
        web_view.terminate_web_process()
        loop.quit()
        return False

    _remove(path)  # never report a previous file as this job's output
    handlers = [op.connect("failed", on_failed), op.connect("finished", on_finished)]
    timer = rt.GLib.timeout_add(max(1, int(timeout * 1000)), on_timeout) if timeout else None
    try:
        op.print_()  # may iterate the main loop (printer enumeration)
        if not state["done"] and not state["timed_out"]:
            loop.run()
    finally:
        if timer is not None and not state["timed_out"]:
            rt.GLib.source_remove(timer)
        for handler in handlers:
            op.disconnect(handler)

    if state["timed_out"]:
        _remove(path)
        raise PrintTimeout(f"print did not finish within {timeout}s")
    if state["error"]:
        _remove(path)
        raise PrintError(state["error"])
    if not os.path.exists(path) or not os.path.getsize(path):
        _remove(path)
        raise PrintError("no PDF produced (did the web process crash?)")


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass
