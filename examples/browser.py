"""A minimal browser on the ZWebKitGTK runtime with a "Save as PDF" button.

    python examples/browser.py [URL]
    python examples/browser.py URL --print-to OUT.pdf   # print once loaded, then quit

Shows the lower layer: build your own GTK 4 / WebKit 6.0 UI with
pyzwebkitgtk.load() and print any loaded WebView with print_to_pdf(), which
uses the fork's paged media (CSS @page size, margin boxes, ...).
"""
import argparse

from pyzwebkitgtk import PrintError, load, print_to_pdf

rt = load()
Gtk, WebKit, GLib = rt.Gtk, rt.WebKit, rt.GLib

parser = argparse.ArgumentParser()
parser.add_argument("url", nargs="?", default="https://example.com/")
parser.add_argument("--print-to", metavar="PDF")
args = parser.parse_args()

loop = GLib.MainLoop()
window = Gtk.Window(title="pyzwebkitgtk browser")
window.set_default_size(1024, 768)
window.connect("close-request", lambda *_: loop.quit() or False)

view = WebKit.WebView(vexpand=True)
address = Gtk.Entry(text=args.url, hexpand=True)
save = Gtk.Button(label="Save as PDF")
status = Gtk.Label(xalign=0)


def save_pdf(*_):
    target = args.print_to or "page.pdf"
    try:
        print_to_pdf(view, target, timeout=60)
        status.set_text(f"saved {target}")
    except PrintError as exc:
        status.set_text(f"print failed: {exc}")
    if args.print_to:
        loop.quit()


def on_load_changed(_view, event):
    if event == WebKit.LoadEvent.FINISHED:
        address.set_text(view.get_uri() or "")
        if args.print_to:
            GLib.idle_add(save_pdf)


address.connect("activate", lambda entry: view.load_uri(entry.get_text()))
save.connect("clicked", save_pdf)
view.connect("load-changed", on_load_changed)

toolbar = Gtk.Box(spacing=6)
toolbar.append(address)
toolbar.append(save)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
box.append(toolbar)
box.append(view)
box.append(status)
window.set_child(box)
window.present()

view.load_uri(args.url)
loop.run()
print(status.get_text())
