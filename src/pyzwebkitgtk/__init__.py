"""Python bindings for ZWebKitGTK.

``pyzwebkitgtk`` wraps the ZWebKitGTK library fork (patched WebKitGTK 6.0)
with a headless HTML/CSS -> PDF print engine, warm sessions, a security
policy for untrusted documents, optional JS/ready-message support and a
two-pass ``target-counter()`` helper.

The WebKitGTK code itself lives in the separate ``zipreport/zwebkitgtk``
repository; this project only provides the Python binding layer.
"""

__version__ = "0.2.0"

from . import target_counter  # noqa: E402

_ENGINE_EXPORTS = (
    "WebKitEngine",
    "WebKitSession",
    "SecurityPolicy",
    "RenderError",
    "RenderResult",
    "parse_page_css",
    "parse_page_orientation",
)


def __getattr__(name):
    # Import the GI/WebKit-dependent engine lazily so the package and its
    # pure helpers can be imported without a WebKitGTK runtime.
    if name in _ENGINE_EXPORTS:
        from . import engine

        value = getattr(engine, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["__version__", "target_counter", *_ENGINE_EXPORTS]
