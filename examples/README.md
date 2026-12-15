# Examples

Each script runs on a ZWebKitGTK runtime (see the guide's
[runtime setup](../docs/guide.md#2-runtime-setup)); headless, prefix with
`xvfb-run -a`.

| Script | Shows |
|---|---|
| [`quickstart.py`](quickstart.py) | render a URL (default: the bundled invoice) with page geometry and margin boxes from CSS |
| [`report_toc.py`](report_toc.py) | `render_html()` with a table of contents resolved by `target-counter()` |
| [`batch.py`](batch.py) | a warm worker: many jobs, per-job errors, renderer recycling |
| [`untrusted.py`](untrusted.py) | a locked-down `Policy`: origin allow-list, timeout, page limit, served from a local HTTP server |
| [`browser.py`](browser.py) | the lower layer: your own GTK window and WebView, printed with `print_to_pdf()` |

`assets/invoice.html` and `assets/invoice.css` are the sample document:
`@page` size and margins, `@top-right` / `@bottom-center` margin boxes,
`string-set` running content and `counter(page)` / `counter(pages)`.

```sh
xvfb-run -a python examples/quickstart.py                      # -> invoice.pdf
xvfb-run -a python examples/report_toc.py                      # -> report.pdf
xvfb-run -a python examples/batch.py out/ https://example.com/ file://$PWD/examples/assets/invoice.html
xvfb-run -a python examples/untrusted.py                       # needs pypdf for max_pages
python examples/browser.py https://example.com/                # interactive
xvfb-run -a python examples/browser.py file://$PWD/examples/assets/invoice.html --print-to page.pdf
```
