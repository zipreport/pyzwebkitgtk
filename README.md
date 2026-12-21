# pyzwebkitgtk

Python bindings for **ZWebKitGTK**, the WebKitGTK 6.0 library fork with native
CSS Paged Media (`@page` sizes/margins and margin boxes, running content,
`target-counter()`, footnotes, vertical writing). The library itself lives in
[`zipreport/zwebkitgtk`](https://github.com/zipreport/zwebkitgtk); this
package is the Python layer on top of it.

Two layers:

| Layer | API | Use it to |
|---|---|---|
| Runtime + printing | `load()`, `print_to_pdf()`, `PageSetup` | build your own browser/tool on `gi.repository.WebKit` and print any loaded `WebView` with the fork's paged-media features |
| Print engine | `Renderer`, `Policy`, `RenderResult` | turn URLs or HTML strings into PDFs with a warm, locked-down WebView |

## Documentation

- [Guide](docs/guide.md): runtime setup, page geometry, target-counter,
  JavaScript, security model, error handling, deployment
- [API reference](docs/api.md)
- [Examples](examples/README.md): quickstart, table of contents, batch worker,
  untrusted documents, a minimal browser
- [Changelog](CHANGELOG.md)

## Command line

```sh
pyzwebkitgtk invoice.html invoice.pdf                 # local file; relative CSS/images/fonts load
pyzwebkitgtk https://example.com/report report.pdf    # URL
cat page.html | pyzwebkitgtk --root assets/ - - > page.pdf
pyzwebkitgtk -s Letter -O landscape -T 15mm -B 15mm --ignore-css-page in.html out.pdf
```

Local files are served from a temporary HTTP server on 127.0.0.1 rooted at the
file's directory (`--root` widens it); the document can load only from there,
plus `--allow ORIGIN` (or anything with `--allow-any`). URL input is likewise
limited to the URL's own origin plus `--allow`. Run `pyzwebkitgtk -h`
for all options (JavaScript, ready message, timeout, page limit). Without a
display it re-runs itself under `xvfb-run` when available. Exit status: 0 ok,
1 render error, 2 usage error.

## Print engine

```python
from pyzwebkitgtk import Policy, Renderer

policy = Policy(allowed_origins=("http://reports:8080",), timeout=60)
with Renderer(policy) as r:
    res = r.render_url("http://reports:8080/invoice.html", "invoice.pdf")
    print(res.pages, f"{res.total_s * 1000:.0f} ms")
    r.render_html("<h1>Hi</h1>", "hi.pdf", base_uri="http://reports:8080/")
```

- **Page geometry** comes from the document's `@page` `size`/`margin` (including
  linked stylesheets and `@media print`), resolved by the fork. `PageSetup`
  supplies the defaults where CSS says `auto`; pass `css_page_size=False` to
  force the `PageSetup`.
- **`target-counter(attr(href), page)`** is resolved with a measure-only pass
  plus a second print (`target_counter="auto"` detects it in the document HTML;
  `True`/`False` force it). The document's own rules carry the numbers, so
  its cascade applies as written. The rules can be in any same-origin style
  sheet of the document, including linked ones and open shadow roots; when no
  rule is in the HTML itself (linked or `@import`ed sheets, sheets a script
  adopts), pass `target_counter=True`.
- **Security defaults**: JavaScript off, ephemeral network session, the main
  frame cannot navigate away from the requested document (iframes still load),
  the view is reset to `about:blank` and website data cleared between jobs, new windows and downloads
  are refused, HTTP error statuses (>= 400) fail the render, and a timeout
  kills the web process. WebKit's bubblewrap sandbox stays
  on; each renderer's own web context grants it only a directory for that
  renderer's target-counter page maps. `Policy.allowed_origins` blocks every load outside the listed origins
  (plus `data:`/`blob:`/`about:`) with a WebKit content filter; without it,
  network access is unrestricted, so restrict egress at the network level too
  when rendering untrusted documents.
- **JavaScript** is opt-in: `Policy(javascript=True)`, optionally with
  `ready_message="name"`; the page then calls
  `window.webkit.messageHandlers.name.postMessage(...)` when it is ready to print.
- `Policy.max_pages` and `RenderResult.pages` need `pypdf`
  (`pip install 'pyzwebkitgtk[pdf]'`).

A `Renderer` must be used from the thread that created it (GTK is single
threaded); for parallel rendering, run one renderer per process.

## Your own browser or tool

```python
from pyzwebkitgtk import PageSetup, load, print_to_pdf

rt = load()                      # Gtk, WebKit, GLib, Gio from the fork
view = rt.WebKit.WebView()
...                              # embed, load and drive it as usual
print_to_pdf(view, "page.pdf", page_setup=PageSetup(size="A4", margins_mm=15))
```

WebKit cannot cancel a print, so a `print_to_pdf` timeout terminates the view's
web process (reload before reusing the view). For target-counter page maps from
your own views, the map file must be in a directory registered with
`WebContext.add_path_to_sandbox` before the first web process starts.

## Requirements

- A ZWebKitGTK build or install (`libwebkitgtk-6.0`, `WebKit-6.0.typelib`,
  helper processes, injected bundle), 2.54.5-r4 or later: the `zwebkit-*`
  print settings used here need it; stock WebKitGTK ignores them.
- PyGObject with GTK 4 (`python3-gi`, `gir1.2-gtk-4.0`).
- A display (`xvfb-run -a` when headless).

For an uninstalled build tree, copy its helper processes to where WebKit looks
for them and point the runtime at the rest:

```sh
BUILD=/path/to/zwebkitgtk/build254
sudo mkdir -p /usr/local/libexec/webkitgtk-6.0
sudo cp --remove-destination "$BUILD"/bin/WebKit*Process /usr/local/libexec/webkitgtk-6.0/
export GI_TYPELIB_PATH=$BUILD:/usr/lib/x86_64-linux-gnu/girepository-1.0
export LD_LIBRARY_PATH=$BUILD/lib
export WEBKIT_INJECTED_BUNDLE_PATH=$BUILD/lib
```

Copy the helpers, do not link them: WebKit's sandbox does not mount `$BUILD/bin`.
Copy them again after a rebuild or when you switch build trees. The directory is
the build's `LIBEXEC_INSTALL_DIR`; the one here is the default. When a helper is
missing, the first load aborts the Python process with "Unable to spawn a new child
process"; when it is a link, with "bwrap: execvp ... No such file or directory".
`WEBKIT_EXEC_PATH` replaces the directory only in a build configured with
`-DDEVELOPER_MODE=ON`.

## Install / test

```sh
pip install 'pyzwebkitgtk[pdf]'           # or: pip install -e '.[pdf]'
python -m unittest discover -s tests      # unit tests (integration tests skip without a runtime)
ZWEBKITGTK_BUILD=../zwebkitgtk/zwebkitgtk/build scripts/test-container.sh   # full suite in Docker
```

`scripts/test-container.sh` runs with WebKit's sandbox, which needs extra
container privileges; `WEBKIT_SANDBOX=0` runs without it.

## License

LGPL-2.1-or-later; see `LICENSE` and `THIRD_PARTY_NOTICES.md`. ZWebKitGTK is
LGPL-2.1-or-later / BSD-2-Clause; see `zipreport/zwebkitgtk`. For CSS Paged
Media features and gaps see its
[`PAGED_MEDIA.md`](https://github.com/zipreport/zwebkitgtk/blob/master/PAGED_MEDIA.md).
