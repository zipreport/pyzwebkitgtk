# pyzwebkitgtk guide

This guide explains how the bindings work and how to use them in a print
service or in your own GTK application. The function-level reference is in
[`api.md`](api.md); runnable programs are in [`../examples`](../examples).

## Contents

1. [Concepts](#1-concepts)
2. [Runtime setup](#2-runtime-setup)
3. [Rendering documents](#3-rendering-documents)
4. [Page geometry](#4-page-geometry)
5. [Cross-references: `target-counter()`](#5-cross-references-target-counter)
6. [JavaScript and the ready message](#6-javascript-and-the-ready-message)
7. [Security model](#7-security-model)
8. [Errors, timeouts and recovery](#8-errors-timeouts-and-recovery)
9. [Threads, processes and throughput](#9-threads-processes-and-throughput)
10. [Using your own WebView](#10-using-your-own-webview)
11. [Testing](#11-testing)
12. [Command line](#12-command-line)

## 1. Concepts

**ZWebKitGTK** is a fork of WebKitGTK 6.0 whose print path implements CSS
Paged Media natively: `@page` rules with margin boxes, running content,
`counter(page)`/`counter(pages)`, footnotes and vertical writing. It also
exposes a few print settings (`zwebkit-*`) that embedders use to drive
fork-only features.

**pyzwebkitgtk** sits on top in two layers:

| Layer | Module | What it gives you |
|---|---|---|
| Runtime + printing | `runtime`, `printing`, `page` | the fork's GI namespaces (`load()`), `print_to_pdf()` for any `WebKit.WebView`, `PageSetup` |
| Print engine | `renderer` | `Renderer`: a warm, locked-down WebView that turns URLs or HTML strings into PDFs, with `Policy` limits |

Importing `pyzwebkitgtk` does not import GI. The runtime is loaded on first
use, so pure helpers and tests run on machines without WebKitGTK.

## 2. Runtime setup

You need:

- a ZWebKitGTK build or install that includes the `zwebkit-*` print settings
  (ZWebKitGTK 2.54.5-r4 or later). Stock WebKitGTK ignores them: PDFs still render,
  but CSS page sizes are not applied and target-counter fails with "the web
  process wrote no page map";
- PyGObject with GTK 4 (`python3-gi`, `gir1.2-gtk-4.0`);
- a display. On servers use `xvfb-run -a python3 app.py`;
- optionally `pypdf` (`pip install 'pyzwebkitgtk[pdf]'`) for page counts and
  `Policy.max_pages`.

An installed ZWebKitGTK is found like any typelib. For an uninstalled build
tree, copy its helper processes to where WebKit looks for them and point GI, the
loader and WebKit at the rest:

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

Check that the library and typelib are found (this does not start the helper
processes; a first render does):

```python
import pyzwebkitgtk
print(pyzwebkitgtk.webkit_version())   # e.g. (2, 54, 5); raises RuntimeUnavailable if missing
```

In containers, WebKit's bubblewrap sandbox needs user and network namespaces
(for Docker: `--security-opt seccomp=unconfined --security-opt
apparmor=unconfined --cap-add SYS_ADMIN --cap-add NET_ADMIN`). If you cannot
grant them, `WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1` turns the sandbox off;
the container then has to provide the isolation.

## 3. Rendering documents

```python
from pyzwebkitgtk import Renderer

with Renderer() as r:
    r.render_url("http://reports:8080/invoice/42", "invoice.pdf")
    r.render_html("<h1>Hello</h1>", "hello.pdf")
    r.render_html(html, "report.pdf", base_uri="http://reports:8080/assets/")
```

- `render_url()` loads any URL WebKit can load. The usual setup is an HTTP
  server you control that serves the document and its assets.
- `render_html()` renders a string. Relative URLs (stylesheets, images, fonts)
  resolve against `base_uri`; without one the document is `about:blank` and
  can only use absolute or `data:` URLs.
- Both return a `RenderResult` with the output path, page count (with `pypdf`)
  and `load_s` / `print_s` / `total_s` timings.

A `Renderer` keeps one WebView and its web process warm across calls; the
first render pays for process startup, later ones do not. After every job the
view is reset to `about:blank` (or dropped, when the document keeps that load
from committing) and the session's cookies, cache and storage are cleared, so
nothing from one document survives into the next. A renderer runs one job at a
time: a render started from inside another (e.g. from a GLib callback) raises
`RuntimeError`. Close the renderer (or use `with`) to release the view and its
temp files.

## 4. Page geometry

The page size and margins of a PDF come from two places:

1. the **job page setup**: `Renderer(page_setup=PageSetup(...))`, or per call
   `render_url(..., page_setup=...)`. The default is `PageSetup()`: A4 with
   GTK's default margins;
2. the **document's CSS**: the fork reads the first page's `@page` rules,
   resolved for print media (linked stylesheets and `@media print` included),
   and overrides the job values that CSS sets. `size: auto` and `margin: auto`
   keep the job values.

```css
@page { size: A5 landscape; margin: 12mm 15mm; }
@page cover { size: 200mm 200mm; }
body { page: cover; }            /* named page for the whole document */
```

Pass `css_page_size=False` to ignore the CSS and always use the `PageSetup`:

```python
from pyzwebkitgtk import PageSetup, Renderer

letter = PageSetup(size="Letter", margins_mm=(20, 15, 20, 15))   # top, right, bottom, left
with Renderer(page_setup=letter, css_page_size=False) as r:
    r.render_url(url, "letter.pdf")
```

`PageSetup.size` accepts `A3`, `A4`, `A5`, `Letter`, `Legal` or
`(width_mm, height_mm)`. In CSS, WebKit also knows `B4`, `B5`, `JIS-B4`,
`JIS-B5` and `Ledger` (not `A6`).

Limits, all from the fork:

- geometry is one value per job: the first page decides. Named pages on
  elements change margin boxes, not paper size;
- page or content-box dimensions outside 1in–200in are ignored (the job
  setup is used);
- CSS geometry is applied in the web process. PDFs get it; a physical printer
  job through the print dialog keeps the paper chosen in the dialog.

See ZWebKitGTK's
[`PAGED_MEDIA.md`](https://github.com/zipreport/zwebkitgtk/blob/master/PAGED_MEDIA.md)
for margin boxes, running content, footnotes and their gaps.

## 5. Cross-references: `target-counter()`

WebKit does not resolve `target-counter(attr(href), page)` during layout. The
renderer resolves the common table-of-contents pattern in two prints:

1. in a script world of its own (it runs with the document's JavaScript off
   too), the renderer changes each `target-counter(attr(href), page)` in the
   document's parsed style rules to `var(--zwebkit-tc)`, a custom property.
   It edits the rules through the CSSOM, so no sheet is parsed or fetched
   again. When no rule uses it, the page is printed once;
2. a **measure pass**, with a user style sheet that sets that property to one
   space everywhere (what the fork draws for an unresolved `target-counter`),
   paginates without painting and has the fork write an `element-id page` map
   to a temp file;
3. the renderer sets `--zwebkit-tc` to the page number on each element that
   links to a resolved id, then prints the loaded page again.

The document's own rules carry the numbers, so its cascade applies as written:
a more specific rule, or an `!important` one, that sets other `content` on the
same link keeps it, and `@media` conditions and CSS nesting around the rule
apply. Changes a page script made to the style sheets are kept, and text inside
a CSS string stays as written. With JavaScript on, a script that re-parses or
replaces a style sheet once the page has loaded (on `beforeprint` or
`afterprint`, for example) drops the rewritten rules, and the links it styles
print without numbers. With more than 2,000 numbered links the numbers are set
on the link elements themselves, for speed: links that a script creates while
printing and links in closed shadow roots then get no number, and CSS that
depends on a link's `style` attribute can make page numbers wrong. The property
name `--zwebkit-tc` is reserved for this. On ZWebKitGTK before 2.54.5-r4,
editing a style sheet that holds an `@page` rule with margin boxes aborts the
web process.

```css
.toc a::after { content: " p. " target-counter(attr(href), page); }
```

```html
<ul class="toc"><li><a href="#costs">Costs</a></li></ul>
...
<section id="costs">...</section>
```

`Renderer(target_counter=...)` controls it: `"auto"` (default) runs the two
passes when the document's HTML contains `target-counter(attr(href), page)`;
`True` always looks for the rules in the style sheets, and runs the two
passes when it finds one; `False` never does. `"auto"` reads only the HTML:
when no rule is in the HTML itself (linked or `@import`ed sheets, sheets a
script adopts), pass `True`. On the command line, `--target-counter` passes
`True` and `--no-target-counter` passes `False`.

Supported: rules in the document's style sheets (`<style>` elements, linked
same-origin sheets, `@import`, `@media`, `@supports` and `@layer` blocks, CSS
nesting, adopted sheets and open shadow roots), on `<a>` links whose
`href="#id"` (quoted or not) is in the document's HTML, through `::after` / `::before`.
Other text in the same `content` value is kept; a link whose target is not
found keeps the document's own `content`, with a one-space placeholder where
the number would be.

Not supported: rules in cross-origin style sheets (their rules cannot be
read), in closed shadow roots or inside frames, `leader()` (WebKit rejects the
whole `content` declaration),
`target-text()` / `target-counters()`, and targets inside margin boxes. The
numbers come from the measure pass; if inserting them changes pagination (a
TOC line wraps), they can be off by the shift.

## 6. JavaScript and the ready message

JavaScript is off by default. Turn it on for documents that build or
paginate their content with scripts:

```python
from pyzwebkitgtk import Policy, Renderer

with Renderer(Policy(javascript=True), ready_message="ready") as r:
    r.render_url(url, "chart.pdf")
```

With `ready_message`, the renderer waits after the load until the page posts
to that message handler, and fails with a timeout if it never does:

```js
drawCharts().then(() => window.webkit.messageHandlers.ready.postMessage(true));
```

Without `ready_message`, printing starts when the load finishes. Messages
from a previous document never count for the next one.

## 7. Security model

Defaults for every `Renderer`:

| Control | Effect |
|---|---|
| JavaScript off | `Policy(javascript=False)`; WebGL, WebAudio, media, local storage and databases are always off |
| Ephemeral network session | no cookies, cache or site data persisted or shared with other renderers; all of it is cleared after every job |
| Navigation lock | once the requested document commits, new main-frame loads (links, scripts, meta refresh) are stopped; iframes load normally. A navigation started before the document finished loading fails the render rather than print it with content missing: one that cancelled the document's pending loads, or a script navigation while the document was parsed (the parser stops at the script; the document's `load` event never runs; with a `ready_message` posted after that script, the render times out waiting for it) |
| Between jobs | the view is reset to `about:blank` (the only navigation allowed); if that load does not commit, the view and its web process are dropped |
| New windows, downloads | refused, including `Content-Disposition: attachment` responses |
| HTTP errors | a main document with status >= 400 fails the render |
| Timeouts | `Policy.timeout` covers load + print; on expiry the web process is killed |
| WebKit sandbox | stays on; each renderer has its own web context, granted only a directory for its own page maps. Settings made on the default context (URI schemes, languages) do not reach a `Renderer` |

Network access is **not** restricted by default. For untrusted documents set
an origin allow-list:

```python
policy = Policy(allowed_origins=("http://reports:8080", "https://fonts.example.com"))
```

It compiles to a WebKit content filter that blocks every load except those
origins and `data:`, `blob:` and `about:` URLs. The document's own origin must
be listed. Entries are `scheme://host[:port]`, or a local directory as
`file:///srv/docs/` (never the whole filesystem). Even with a filter, restrict
egress at the network level for untrusted input: a filter is
defence in depth, not a firewall.

Local files: documents loaded over HTTP or from a string without a base URI
cannot read `file:` URLs (WebKit blocks it). Passing a `file:` URL or base URI
is an explicit opt-in that gives the document read access to local files
(unless an allow-list confines it to a directory).

Resource limits: the bindings do not cap document or asset sizes. Your HTTP
server decides what it serves; use `Policy.timeout` and `Policy.max_pages`
for the rendering side.

## 8. Errors, timeouts and recovery

Everything that goes wrong with a document raises `RenderError`: load
failures, HTTP errors, timeouts, web process crashes, page limit, missing
page map, target-counter page numbers over 4 MiB, a document that navigates
away or has its loads cancelled before it finished loading. The message says
which. No partial PDF is left behind.

The renderer recovers by itself: after a timeout or crash it drops the view
and builds a fresh one (and web process) on the next call. A long-running
worker only needs to catch `RenderError` per job:

```python
for job in jobs:
    try:
        renderer.render_url(job.url, job.out)
    except RenderError as exc:
        report_failure(job, exc)
```

Programming errors stay distinct: `ValueError` for invalid options,
`RuntimeError` when a renderer is used after `close()`, from another thread,
re-entered or closed during a render, `RuntimeUnavailable` when the runtime is
missing.

## 9. Threads, processes and throughput

GTK and WebKit's UI side are single threaded. A `Renderer` must be used from
the thread that created it; calls from other threads raise `RuntimeError`.
Close it (or use `with`) on that thread too: a renderer left in a reference
cycle may otherwise be collected by Python's garbage collector on another
thread, which GTK does not support.
Rendering runs nested GLib main loops, so do not call it from inside another
GLib callback unless you know the loop re-entry is safe for your application.

For parallelism, run several worker processes, each with its own renderer
(one per CPU core is a good start). Recycle a renderer every few hundred jobs
in long-running workers to bound memory growth;
[`examples/batch.py`](../examples/batch.py) shows the pattern.

## 10. Using your own WebView

Skip the `Renderer` when you need your own UI or control flow (a browser or a
preview tool). `load()` returns the fork's modules and
`print_to_pdf()` prints any loaded view with the fork's paged-media features:

```python
from pyzwebkitgtk import PageSetup, load, print_to_pdf

rt = load()
view = rt.WebKit.WebView()
window = rt.Gtk.Window()
window.set_child(view)
window.present()
# ... load something, wait for WebKit.LoadEvent.FINISHED ...
print_to_pdf(view, "page.pdf", page_setup=PageSetup(size="A4", margins_mm=15))
```

`print_to_pdf()` blocks until the PDF is written (running a nested main loop)
and raises `PrintError` / `PrintTimeout`. WebKit cannot cancel a print, so on
timeout it terminates the view's web process; reload before reusing the view.

You configure security yourself in this mode (settings, network session,
policies). For target-counter page maps (`measure_only=True,
target_pages_file=...`), the file must be in a directory registered with
`rt.WebKit.WebContext.get_default().add_path_to_sandbox(path, False)` before
the first web process starts. [`examples/browser.py`](../examples/browser.py)
is a complete small browser with a "Save as PDF" button.

## 11. Testing

```sh
python -m unittest discover -s tests                # unit tests; integration tests skip without a runtime
ZWEBKITGTK_BUILD=../zwebkitgtk/zwebkitgtk/build scripts/test-container.sh       # everything, in Docker
WEBKIT_SANDBOX=0 scripts/test-container.sh -k toc   # without the sandbox, one test
```

The integration tests start local HTTP servers, render the fixtures in
`tests/integration/fixtures` and inspect the PDFs with `pypdf` (page sizes,
text, page counts).

## 12. Command line

The `pyzwebkitgtk` command (also `python -m pyzwebkitgtk`) converts one HTML
document to PDF, in the spirit of wkhtmltopdf:

```sh
pyzwebkitgtk [options] INPUT OUTPUT
```

| INPUT | How it is loaded |
|---|---|
| `page.html` | served from a temporary HTTP server on 127.0.0.1 rooted at the file's directory, so relative stylesheets, images, fonts and `url()` references work |
| `http(s)://...` | loaded directly |
| `-` | HTML read from stdin; relative URLs resolve against `--root`; without `--root` no local files are served |

OUTPUT is a PDF path or `-` for stdout.

| Option | Meaning |
|---|---|
| `-s, --page-size` | `A3`, `A4` (default), `A5`, `Letter`, `Legal` or `WxH`, e.g. `100x150mm`, `4x6in` |
| `-O, --orientation` | `portrait` or `landscape` |
| `-T/-R/-B/-L` | top/right/bottom/left margin (`15`, `15mm`, `1cm`, `0.5in`, `36pt`, `96px`); unset sides become 10mm once any is given |
| `--ignore-css-page` | use these page options even where the document's `@page` sets size/margins |
| `--root DIR` | directory served for a local or stdin INPUT; files outside it (`../shared.css`) need a wider root |
| `--allow ORIGIN` | also allow loads from this origin (repeatable), e.g. `https://fonts.gstatic.com` |
| `--allow-any` | no origin filter at all (needed for pages that pull assets from other hosts, unless each is listed with `--allow`) |
| `--enable-javascript` | run page scripts |
| `--ready-message NAME` | wait for `window.webkit.messageHandlers.NAME.postMessage()` (implies JavaScript) |
| `--target-counter` | resolve `target-counter(attr(href), page)` even when the HTML does not mention it (rules only in same-origin linked, `@import`ed or script-adopted style sheets; cross-origin sheets are skipped) |
| `--no-target-counter` | do not resolve `target-counter(attr(href), page)` |
| `--timeout SECONDS` | load + print limit (default 60) |
| `--max-pages N` | fail above N pages (needs `pypdf`) |
| `--user-agent`, `--dpi` | passed to the renderer |
| `-q, --quiet` | no summary line on stderr |

For local and stdin input, the document may load only from the served root
(plus `--allow` origins), so a template cannot pull in remote trackers or reach
internal hosts by accident. URL input likewise may load only from the URL's
own origin plus `--allow` origins. The server never lists directories and returns 404
for symlinks that resolve outside the root and for dot-prefixed paths (`.git/`,
`.env`), also when a symlink leads there; every other file under the root is
readable by the document. An input
file at a dot-prefixed path under the root is a usage error. It listens on 127.0.0.1 only for
the duration of the run; on a shared multi-user host, other local users could
request files under the root during that window, so keep the root to the
document's own assets. 
Documents, stdin included, are decoded by their declared charset, else as
UTF-8. Without `DISPLAY` or `WAYLAND_DISPLAY`, the command re-runs itself under
`xvfb-run -a` when it is installed (`pyzwebkitgtk.cli.main()` called from
Python never does; `pyzwebkitgtk.cli.run()` is the program entry point). Exit status: 0 success, 1 render error (load failure, HTTP error,
timeout, page limit), 2 usage error.

Each run starts a fresh WebKit web process (roughly 0.3–1 s). For many
documents, use a `Renderer` in one process instead
([`examples/batch.py`](../examples/batch.py)).
