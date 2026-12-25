# Changelog

## 0.4.1 — 2026-12-25

Requires ZWebKitGTK 2.54.5-r4 or later; tested with 2.54.5-r6, which also fixes
multi-column text that was cut in half at page breaks or missing from the PDF.

- target-counter: documents with more than 2,000 numbered links print much
  faster (#16). 15,000 links took about 57 s and now take about 6 s. In such a
  document `Renderer` sets each page number on its link, as an inline
  `--zwebkit-tc`, instead of adding one user style rule per link. There, and
  only there:
  - a link that a page script creates or replaces while printing gets no number,
    and neither does a link in a closed shadow root;
  - author CSS that depends on a link's `style` attribute can apply differently
    in the final print and make page numbers wrong.
  Smaller documents print as before.
- New `target_counter.build_number_script` and `MAX_FAST_RULES` for custom
  pipelines; `build_overrides` is unchanged.

## 0.4.0 — 2026-12-22

Requires ZWebKitGTK 2.54.5-r4 or later; tested with 2.54.5-r5. Breaking for
custom target-counter pipelines and for scripts that shorten `--timeout` to `--t`.

- Docs: the setup for an uninstalled ZWebKitGTK build tree now copies the helper
  processes into `/usr/local/libexec/webkitgtk-6.0/` (#13). With only the
  environment variables the first load aborted the Python process, because
  `WEBKIT_EXEC_PATH` is read only by a `-DDEVELOPER_MODE=ON` build.
- CLI: new `--target-counter` option resolves `target-counter(attr(href), page)`
  even when the HTML does not mention it (`target_counter=True`), for
  documents whose rules are only in same-origin linked, `@import`ed or
  script-adopted style sheets (#10). It cannot be combined with
  `--no-target-counter`. `--t` no longer abbreviates `--timeout`; spell it out.
- target-counter: links with an unquoted `href` (`<a href=#s1>`) now get their
  page numbers, and an attribute whose name ends in `href` (`data-href`)
  before the real `href` no longer hides it (#9). Both used to print without
  numbers.
- **Requires ZWebKitGTK 2.54.5-r4 or later** (was r3). Update the fork
  before this release: on r3 a document that has an `@page` rule with margin
  boxes next to a `target-counter` rule aborts the web process.
- `target-counter(attr(href), page)` page numbers now go through the
  document's own rules (#4). Before the measure pass the renderer changes each
  one in the document's parsed style rules to `var(--zwebkit-tc)` through the
  CSSOM, from a script world of its own, and the second pass sets that
  property on each resolved link. No sheet is parsed or fetched again.
  - A more specific or `!important` author rule that sets other `content` on a
    link now keeps it; it used to be replaced by the page number.
  - `@media` conditions and CSS nesting around the rule now apply. An
    `@media screen` rule no longer gets numbers in print.
  - Rules in linked same-origin style sheets, `@import`ed sheets, adopted
    sheets and open shadow roots now get their numbers. When no rule is in the
    HTML itself, pass `target_counter=True` (CLI: `--target-counter`); cross-origin
    sheets are skipped.
  - When no rule uses `target-counter`, the page is printed once, without the
    measure pass (`target_counter=True` on such a page included).
  - The override sheet grows with the links only. 15,000 links in a
    4-selector rule used to fail with `RenderError`.
  - With JavaScript on, a page script that re-parses or replaces a style
    sheet after the load (on `beforeprint` or `afterprint`, for example)
    drops the rewritten rules: those links print without numbers.
  - The custom property `--zwebkit-tc` is reserved.
  - **Breaking, custom pipelines:** `target_counter.build_overrides` now
    returns the property sheet. It numbers only a document that has run the new
    `target_counter.REWRITE_SCRIPT` and was measured with the new
    `target_counter.PLACEHOLDER_SHEET`. `docs/api.md` shows the sequence.

- A document whose script navigates while the document is parsed (setting
  `location`, submitting a form, …) now fails the render with `RenderError`
  ("navigated away before it finished loading"). It used to print silently,
  holding only the content before the script. After each load the renderer
  checks, in a script world of its own, that the document's `load` event ran.
  This runs with the document's JavaScript off too, and adds one script
  evaluation per job (about 12 ms median, measured). Navigations after the
  `load` event are still stopped and the document printed. With a
  `ready_message` the stopped parser never reaches, the render times out
  instead (#3).

## 0.3.0 — 2026-12-15

Breaking redesign as generic bindings; requires ZWebKitGTK 2.54.5-r3 or later
(the `zwebkit-*` print settings).

- New layered API: `load()`/`webkit_version()` (runtime), `print_to_pdf()` and
  `PageSetup` (print any `WebKit.WebView`), and the `Renderer`/`Policy`/
  `RenderResult` print engine with `render_url()` and `render_html()`.
- Documents load over regular URLs or from strings; the `webprint://` scheme,
  `bundle_root`, file confinement and asset size caps are gone.
- `@page` size/margins are resolved by the fork (linked stylesheets and
  `@media print` included) instead of regex parsing in Python.
- target-counter: measure-only pass and page-map path are per-job print
  settings (no environment variables); overrides are scoped to the selectors
  that use `target-counter()` and keep the rest of their `content`.
- `Policy.allowed_origins` enforces an origin allow-list with a WebKit
  content filter; `ready_message` now waits for the message (or times out)
  and requires `javascript=True`.
- `Renderer` is a context manager and refuses use from other threads.
- Navigation lock covers the main frame only (iframes load); downloads are
  refused; HTTP statuses >= 400 fail the render; print timeouts terminate the
  web process (WebKit cannot cancel a print); the file printer is looked up by
  its translated GTK name; page maps work with WebKit's sandbox enabled.
- Warm views are reset to `about:blank` after every job and refuse all
  navigation between jobs, so a finished document's scripts or meta refresh
  cannot load anything later.
- `allowed_origins` validates hosts strictly and accepts local files only as a
  directory (`file:///srv/docs/`), never the whole filesystem.
- `pyzwebkitgtk` command (and `python -m pyzwebkitgtk`): convert an HTML
  file, URL or stdin to PDF, wkhtmltopdf-style (`INPUT OUTPUT`, page size,
  orientation, margins, JavaScript, timeouts). Local files are served from a
  temporary 127.0.0.1 server rooted at their directory, so relative assets
  load and nothing else is reachable unless allowed; URL input is limited to
  its own origin; stdin gets no local files without `--root`; the server
  never lists directories or follows symlinks out of the root.
- Documents without a declared charset are decoded as UTF-8.
- Behaviour and limits (#2):
  - `pyzwebkitgtk.cli.main()` runs in-process; only the `pyzwebkitgtk` program
    (`cli.run()`, `python -m pyzwebkitgtk`) re-executes under `xvfb-run`, after
    validating its input.
  - Target-counter parsing is linear, and its override style sheet (one rule
    per resolved link and selector) is capped at 4 MiB: past it the render
    fails (`RenderError`). Both run within `Policy.timeout`.
    `Renderer(target_counter=False)` also applies to `render_html()`.
  - Cookies, cache and storage are cleared after every job; a failed or
    unconfirmed clear drops the view and the session. The reset allows only
    `about:blank` and drops the view when that load does not commit.
  - The CLI server returns 404 for dot-prefixed paths (`.git/`, `.env`), also
    when reached through a symlink, and an input at such a path is a usage
    error. Stdin honours `<meta charset>`; `WxH` sizes take units on both
    sides; URL origins ignore userinfo.
  - `Policy(timeout=...)` and `print_to_pdf(timeout=...)` must be finite and
    positive, and `Policy(max_pages=...)` at least 1 (`ValueError`); nested
    renders and `close()` during a render raise `RuntimeError`.
  - A main-frame navigation the document starts before it finished loading,
    or a cancelled load of it (`window.stop()`), fails the render ("... before
    it finished loading"): the document's pending loads are gone, so a PDF
    would miss content. One started after
    the document loaded is stopped and the document printed.
  - Each `Renderer` has its own WebKit web context, whose sandbox grant holds
    only that renderer's page maps; `RenderResult.print_s` excludes the
    post-job reset.
- Documentation: `docs/guide.md` and `docs/api.md`; runnable examples in
  `examples/` (quickstart, table of contents, batch worker, untrusted
  documents, minimal browser).
- Removed: `WebKitEngine`, `WebKitSession`, `SecurityPolicy`, `parse_page_css`,
  `parse_page_orientation`, `process_rss_mb`, the multicol height rewrite, the
  `pdfinfo` dependency and `scripts/setup-runtime.sh`. `pypdf` is the optional
  `[pdf]` extra.

## 0.2.0 — 2026-12-15

- Remove the Paged.js compatibility mode and vendored Paged.js asset
  (`paged=True`, `paged_ready`, `--paged`); the bindings target ZWebKitGTK's
  native CSS Paged Media implementation only. Generic `js=True` and
  `ready_message=...` support remain for documents that signal readiness.
- Breaking API change: callers must remove the `paged` argument and the
  `paged_ready` result field; Paged.js is no longer part of this package.

## 0.1.0 — 2026-12-14

- Initial Python bindings for ZWebKitGTK (WebKitGTK 6.0, paged-media fork):
  headless HTML/CSS -> PDF engine, warm `WebKitSession`, `SecurityPolicy`,
  Paged.js compatibility mode (`--paged`), two-pass `target-counter()` helper,
  vendored Paged.js and runtime staging script.
- Targets ZWebKitGTK `2.54.5-r2` (upstream WebKitGTK 2.54.5, 69 patches).
