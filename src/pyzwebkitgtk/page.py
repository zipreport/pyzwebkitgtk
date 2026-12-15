"""Print job page geometry."""
from __future__ import annotations

from dataclasses import dataclass

# CSS/common paper names -> GTK (PWG) paper names.
PAPER_SIZES = {
    "a3": "iso_a3",
    "a4": "iso_a4",
    "a5": "iso_a5",
    "letter": "na_letter",
    "legal": "na_legal",
}
ORIENTATIONS = ("portrait", "landscape")


@dataclass(frozen=True)
class PageSetup:
    """Page size, margins and orientation of a print job.

    ``size`` is a paper name (``A3``, ``A4``, ``A5``, ``Letter``, ``Legal``) or a
    ``(width_mm, height_mm)`` pair. ``margins_mm`` is one number for all sides or
    ``(top, right, bottom, left)``; ``None`` keeps GTK's default margins for the
    paper. With CSS page size enabled (the default), a document's ``@page``
    ``size``/``margin`` override these values where they are not ``auto``.
    """

    size: str | tuple[float, float] = "A4"
    margins_mm: float | tuple[float, float, float, float] | None = None
    orientation: str | None = None

    def __post_init__(self):
        if isinstance(self.size, str):
            if self.size.lower() not in PAPER_SIZES:
                raise ValueError(f"unknown paper size {self.size!r}; use one of "
                                 f"{sorted(PAPER_SIZES)} or (width_mm, height_mm)")
        elif len(self.size) != 2 or min(self.size) <= 0:
            raise ValueError(f"size must be a paper name or (width_mm, height_mm): {self.size!r}")
        if self.margins_mm is not None:
            margins = self.margins()
            if len(margins) != 4 or min(margins) < 0:
                raise ValueError(f"margins_mm must be >= 0, one value or four: {self.margins_mm!r}")
        if self.orientation is not None and self.orientation not in ORIENTATIONS:
            raise ValueError(f"orientation must be one of {ORIENTATIONS}: {self.orientation!r}")

    def margins(self) -> tuple[float, float, float, float] | None:
        """``(top, right, bottom, left)`` in mm, or ``None``."""
        if self.margins_mm is None:
            return None
        if isinstance(self.margins_mm, (int, float)):
            return (float(self.margins_mm),) * 4
        return tuple(float(m) for m in self.margins_mm)

    def to_gtk(self):
        """Build the equivalent ``Gtk.PageSetup``."""
        from .runtime import load

        Gtk = load().Gtk
        if isinstance(self.size, str):
            paper = Gtk.PaperSize.new(PAPER_SIZES[self.size.lower()])
        else:
            width, height = self.size
            paper = Gtk.PaperSize.new_custom("pyzwebkitgtk", "pyzwebkitgtk",
                                             float(width), float(height), Gtk.Unit.MM)
        setup = Gtk.PageSetup()
        if self.orientation == "landscape":
            setup.set_orientation(Gtk.PageOrientation.LANDSCAPE)
        margins = self.margins()
        if margins is None:
            setup.set_paper_size_and_default_margins(paper)
        else:
            setup.set_paper_size(paper)
            top, right, bottom, left = margins
            setup.set_top_margin(top, Gtk.Unit.MM)
            setup.set_right_margin(right, Gtk.Unit.MM)
            setup.set_bottom_margin(bottom, Gtk.Unit.MM)
            setup.set_left_margin(left, Gtk.Unit.MM)
        return setup
