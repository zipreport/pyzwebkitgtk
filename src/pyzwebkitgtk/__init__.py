"""Python bindings for ZWebKitGTK (WebKitGTK 6.0 with native CSS Paged Media).

Two layers:

* runtime and printing: :func:`load` gives the GI ``Gtk``/``WebKit`` modules
  of the fork, and :func:`print_to_pdf` prints any loaded ``WebKit.WebView``
  with the fork's paged-media features, so you can build your own browser or
  tool on ``gi.repository.WebKit``;
* print engine: :class:`Renderer` loads URLs or HTML strings in a warm,
  locked-down WebView and writes PDFs.

GI is only imported on first use, so pure helpers work without a runtime.
"""

__version__ = "0.4.1"

from .page import PageSetup
from .printing import PrintError, PrintTimeout, print_to_pdf
from .renderer import Policy, Renderer, RenderError, RenderResult
from .runtime import RuntimeUnavailable, load, webkit_version

__all__ = [
    "__version__",
    "load",
    "webkit_version",
    "RuntimeUnavailable",
    "PageSetup",
    "print_to_pdf",
    "PrintError",
    "PrintTimeout",
    "Renderer",
    "Policy",
    "RenderError",
    "RenderResult",
]
