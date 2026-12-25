# API reference

Everything below is importable from `pyzwebkitgtk`. See [`guide.md`](guide.md)
for concepts and [`../examples`](../examples) for complete programs.

- Runtime: [`load`](#load), [`webkit_version`](#webkit_version), [`RuntimeUnavailable`](#runtimeunavailable)
- Printing: [`print_to_pdf`](#print_to_pdf), [`PageSetup`](#pagesetup), [`PrintError`, `PrintTimeout`](#printerror-printtimeout)
- Print engine: [`Renderer`](#renderer), [`Policy`](#policy), [`RenderResult`](#renderresult), [`RenderError`](#rendererror)
- Helpers: [`pyzwebkitgtk.target_counter`](#pyzwebkitgtktarget_counter)

## Runtime

### `load`

```python
load() -> types.SimpleNamespace
```

Loads the GI namespaces of the ZWebKitGTK runtime (GTK 4, WebKit 6.0) and
returns them as attributes `Gtk`, `WebKit`, `GLib` and `Gio`. Cached after the
first call. Raises `RuntimeUnavailable` when PyGObject, GTK 4 or the WebKit
6.0 typelib cannot be loaded.

```python
rt = pyzwebkitgtk.load()
view = rt.WebKit.WebView()
```

### `webkit_version`

```python
webkit_version() -> tuple[int, int, int]
```

The upstream WebKitGTK version of the runtime, e.g. `(2, 54, 5)`.

### `RuntimeUnavailable`

Subclass of `ImportError`, raised by `load()` (and anything that needs the
runtime) when it is missing. The message names the missing piece.

## Printing

### `print_to_pdf`

```python
print_to_pdf(web_view, path, *, page_setup=None, css_page_size=True, dpi=None,
             timeout=None, measure_only=False, target_pages_file=None) -> None
```

Prints the page loaded in `web_view` (a `WebKit.WebView`) to the PDF file
`path` and blocks until it is written, running a nested GLib main loop. Call
it from the GTK thread, after the view has finished loading.

| Argument | Meaning |
|---|---|
| `page_setup` | `PageSetup` for the job; `None` uses GTK's default paper |
| `css_page_size` | apply the document's `@page` size/margins over `page_setup` (fork setting `zwebkit-css-page-size`) |
| `dpi` | print resolution for rasterised content |
| `timeout` | seconds (`None`, or a finite number > 0, else `ValueError`); on expiry the view's web process is terminated and `PrintTimeout` is raised |
| `measure_only` | paginate without painting (target-counter measure pass) |
| `target_pages_file` | file the fork writes the `element-id page` map to |

Raises `PrintError` on failure. An existing file at `path` is removed first,
and no file is left behind on failure.

### `PageSetup`

```python
PageSetup(size="A4", margins_mm=None, orientation=None)
```

Frozen dataclass describing a print job's paper.

| Field | Values |
|---|---|
| `size` | `"A3"`, `"A4"`, `"A5"`, `"Letter"`, `"Legal"` (case-insensitive) or `(width_mm, height_mm)` |
| `margins_mm` | `None` (GTK's default margins for the paper), one number for all sides, or `(top, right, bottom, left)` |
| `orientation` | `None`, `"portrait"` or `"landscape"` |

Invalid values raise `ValueError` at construction. Methods:

- `margins() -> tuple[float, float, float, float] | None`: margins as
  `(top, right, bottom, left)` in mm;
- `to_gtk() -> Gtk.PageSetup`: the equivalent GTK object (loads the runtime).

### `PrintError`, `PrintTimeout`

`PrintError(RuntimeError)`: the print operation failed or produced no PDF.
`PrintTimeout(PrintError)`: it did not finish within `timeout`.

## Print engine

### `Renderer`

```python
Renderer(policy=None, *, page_setup=None, css_page_size=True, target_counter="auto",
         dpi=None, user_agent=None, ready_message=None)
```

A warm, locked-down WebView that renders documents to PDF. Use it as a
context manager, from the thread that created it.

| Argument | Meaning |
|---|---|
| `policy` | `Policy`; default `Policy()` |
| `page_setup` | default `PageSetup` for every job; default `PageSetup()` (A4) |
| `css_page_size` | let the document's `@page` size/margins override `page_setup` |
| `target_counter` | `"auto"`, `True` or `False`: resolve `target-counter(attr(href), page)` with two prints. `"auto"` looks for it in the document's HTML; `True` looks in the style sheets even when the HTML does not mention it. A page with no such rule prints once |
| `dpi` | print resolution for rasterised content |
| `user_agent` | User-Agent string for document requests |
| `ready_message` | name of a script message handler the page posts to when ready; requires `Policy(javascript=True)` |

Constructing a renderer does not load the runtime; the view is created on the
first render. Invalid combinations raise `ValueError` (`ready_message` without
JavaScript, `max_pages` without `pypdf`, malformed `allowed_origins`, an
unknown `target_counter` value). One renderer runs one job at a time: a render
method called while a job runs (from a GLib callback) raises `RuntimeError`.

Methods:

```python
render_url(url, out, *, page_setup=None) -> RenderResult
render_html(html, out, *, base_uri=None, page_setup=None) -> RenderResult
close() -> None
```

- `render_url` loads `url` and writes the PDF to `out`.
- `render_html` renders the string `html`; relative URLs resolve against
  `base_uri`.
- `page_setup` overrides the renderer's default for one job.
- `close` destroys the view and removes the renderer's temp files; later
  calls raise `RuntimeError`, and so does `close` during a render.

Both render methods raise `RenderError` for anything that goes wrong with the
document, and `RuntimeError` when called after `close()` or from another
thread.

### `Policy`

```python
Policy(javascript=False, allowed_origins=None, timeout=60.0, max_pages=None)
```

Frozen dataclass of per-renderer limits.

| Field | Meaning |
|---|---|
| `javascript` | run page scripts |
| `allowed_origins` | `None` (no filter) or a tuple of `scheme://host[:port]` / `file:///dir/` entries; every other load is blocked except `data:`, `blob:`, `about:` |
| `timeout` | seconds for load + print of one document; a finite number > 0 |
| `max_pages` | `None` or an int >= 1: reject PDFs with more pages (requires `pypdf`) |

Invalid values raise `ValueError`.

### `RenderResult`

Dataclass returned by the render methods.

| Field | Meaning |
|---|---|
| `path` | absolute path of the PDF |
| `pages` | page count, or `None` without `pypdf` (reading it costs ~0.04 s per 1000 pages) |
| `load_s` | seconds from start to the document being ready |
| `print_s` | seconds spent printing (both passes for target-counter), not counting the reset after the job |
| `total_s` | total seconds |

### `RenderError`

`RuntimeError` subclass raised by `Renderer` for load failures, HTTP statuses
>= 400, timeouts, web process crashes, the page limit, target-counter
failures (including target-counter page numbers over 4 MiB), and a document that
navigates away or has its loads cancelled before it finished loading.

## `pyzwebkitgtk.target_counter`

Pure-Python helpers behind the two-pass target-counter. They are public so a
custom pipeline (e.g. your own WebView with `print_to_pdf`) can reuse them.

| Function | Returns |
|---|---|
| `uses_target_counter(text)` | whether `text` contains `target-counter(attr(href), page)` |
| `find_rules(html)` | `(base_selector, pseudo, content)` for each `<style>` selector that uses it |
| `href_targets(html)` | unique `(href, element_id)` pairs of `<a href="#...">` links, quoted or not |
| `read_page_map(path)` | `{element_id: page}` from the fork's dump; `{}` if missing |
| `build_overrides(html, page_map)` | user style sheet text for the final print: `PLACEHOLDER_SHEET`, then `--zwebkit-tc` set to the page number on each element linking to a resolved id (one rule per link, slow past `MAX_FAST_RULES` links); `ValueError` past `MAX_OVERRIDE_BYTES` (4 MiB) |
| `build_number_script(html, page_map)` | for documents with more than `MAX_FAST_RULES` links: JavaScript that sets `--zwebkit-tc` inline on each element linking to a resolved id, and returns how many it set. Instead of adding the `build_overrides` sheet, evaluate it in a script world of your own before the final print, with `PLACEHOLDER_SHEET` still added. It misses links created later and links in closed shadow roots, and gives the links a `style` attribute; `ValueError` past `MAX_OVERRIDE_BYTES` |
| `css_string(text)` | `text` quoted as a CSS string (control characters hex-escaped) |

| Constant | Value |
|---|---|
| `MAX_FAST_RULES` | 2000: past this many numbered links `Renderer` uses `build_number_script` instead of `build_overrides` |
| `PAGE_PROPERTY` | `"--zwebkit-tc"`, the custom property the rewritten rules read the page number from |
| `REWRITE_SCRIPT` | JavaScript that rewrites each `target-counter(attr(href), page)` in the document's parsed style rules (same-origin sheets, `@import`, grouping and nested rules, adopted sheets, open shadow roots) to `var(--zwebkit-tc)` through the CSSOM, and returns how many declarations it changed; evaluate it in a script world of your own before the measure pass (needs ZWebKitGTK 2.54.5-r4 or later) |
| `PLACEHOLDER_SHEET` | user style sheet text giving every element the one-space placeholder the fork draws for an unresolved `target-counter`; add it for the measure pass |

Example with your own view:

```python
from pyzwebkitgtk import print_to_pdf, target_counter as tc

def user_sheet(css):
    return WebKit.UserStyleSheet.new(css, WebKit.UserContentInjectedFrames.TOP_FRAME,
                                     WebKit.UserStyleLevel.USER, None, None)

ucm = view.get_user_content_manager()
# after the load; wait for the result before printing
view.evaluate_javascript(tc.REWRITE_SCRIPT, -1, "my-world", None, None, on_done)
placeholders = user_sheet(tc.PLACEHOLDER_SHEET)
ucm.add_style_sheet(placeholders)
print_to_pdf(view, "/tmp/measure.pdf", measure_only=True, target_pages_file=map_file)
ucm.remove_style_sheet(placeholders)
ucm.add_style_sheet(user_sheet(tc.build_overrides(html, tc.read_page_map(map_file))))
print_to_pdf(view, "out.pdf")
```

## Fork print settings

`print_to_pdf` sets these GtkPrintSettings keys; set them yourself when you
drive `WebKit.PrintOperation` directly. They are constants in
`pyzwebkitgtk.printing`.

| Constant | Key | Type |
|---|---|---|
| `SETTING_CSS_PAGE_SIZE` | `zwebkit-css-page-size` | bool |
| `SETTING_TARGET_PAGES_ONLY` | `zwebkit-target-pages-only` | bool |
| `SETTING_TARGET_PAGES_FILE` | `zwebkit-target-pages-file` | path |
