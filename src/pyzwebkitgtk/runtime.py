"""Load the ZWebKitGTK GObject-introspection namespaces (GTK 4, WebKit 6.0).

Importing :mod:`pyzwebkitgtk` never touches GI; the runtime is loaded on first
use so pure helpers work on machines without WebKitGTK.
"""
import types

_runtime = None


class RuntimeUnavailable(ImportError):
    """PyGObject, GTK 4 or the ZWebKitGTK (WebKit 6.0) typelib is missing."""


def load() -> types.SimpleNamespace:
    """Return a namespace with the ``Gtk``, ``WebKit``, ``GLib`` and ``Gio`` modules."""
    global _runtime
    if _runtime is not None:
        return _runtime
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("WebKit", "6.0")
        from gi.repository import Gio, GLib, Gtk, WebKit
    except (ImportError, ValueError) as exc:
        raise RuntimeUnavailable(
            "ZWebKitGTK runtime not found: install PyGObject with GTK 4 and put the "
            "ZWebKitGTK WebKit-6.0 typelib/library on GI_TYPELIB_PATH/LD_LIBRARY_PATH "
            f"({exc})") from exc
    _runtime = types.SimpleNamespace(Gtk=Gtk, WebKit=WebKit, GLib=GLib, Gio=Gio)
    return _runtime


def webkit_version() -> tuple[int, int, int]:
    """The WebKitGTK version the runtime was built from, e.g. ``(2, 54, 5)``."""
    wk = load().WebKit
    return wk.get_major_version(), wk.get_minor_version(), wk.get_micro_version()
