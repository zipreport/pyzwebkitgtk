# pyzwebkitgtk

Python bindings for **ZWebKitGTK**, the patched WebKitGTK 6.0 library fork with
native CSS Paged Media (margin boxes, running content, `target-counter()` page
map, footnotes, vertical writing).

> **ZWebKitGTK is just a library fork.** The WebKitGTK source, patches, build
> and release artifacts live in [`zipreport/zwebkitgtk`](https://github.com/zipreport/zwebkitgtk).
> This repository is the separate Python project that binds that library and
> provides the headless HTML/CSS → PDF print engine.

## What's here

| Path | Contents |
|---|---|
| `src/pyzwebkitgtk/engine.py` | headless WebKitGTK print engine, warm sessions, security policy, Paged.js compatibility mode, target-counter two-pass |
| `src/pyzwebkitgtk/target_counter.py` | two-pass `target-counter(attr(href), page)` page-map helpers |
| `src/pyzwebkitgtk/vendor/paged.polyfill.js` | pinned Paged.js asset for `--paged` compatibility mode |
| `scripts/setup-runtime.sh` | stages ZWebKitGTK helper processes/injected bundle and runtime packages inside a build container |
| `tests/` | binding/unit tests |

## Requirements

- A ZWebKitGTK build (`libwebkitgtk-6.0`, `WebKit-6.0.typelib`, helper
  processes and injected bundle). Consumers pin a release such as
  `zwebkitgtk-2.54.5-r2` (see `zwebkitgtk/PIN`/tags).
- PyGObject with GTK 4 (`python3-gi`, `gir1.2-gtk-4.0`) and WebKitGTK's
  typelib/library on `GI_TYPELIB_PATH` / `LD_LIBRARY_PATH` / `WEBKIT_EXEC_PATH`
  (or an installed ZWebKitGTK).
- A display; headless runs use `xvfb-run -a`.

## Usage

```python
from pyzwebkitgtk import SecurityPolicy, WebKitEngine

engine = WebKitEngine(js=False, timeout=60)
result = engine.render("document.html", "out.pdf")
print(result.pages, f"{result.total_s * 1000:.0f} ms")
```

For batch workloads, reuse one `WebKitSession` (the warm-worker building block)
or use `WebKitEngine` repeatedly; sessions are thread-safe via the engine's
render lock. `WebKitEngine(paged=True)` enables the vendored Paged.js
compatibility mode.

## Runtime setup in a container

Inside a build container whose ZWebKitGTK build tree is mounted at `/build`:

```sh
BUILD_DIR=/build/build254 bash scripts/setup-runtime.sh
```

Then point the GI/library environment at that build (`GI_TYPELIB_PATH`,
`LD_LIBRARY_PATH`, `WEBKIT_EXEC_PATH`). Consumers such as `zipreport/webprint`
mount this repository at `/pyzwebkitgtk` and set `PYZWEBKITGTK_SRC`.

## Install / test

The package is published as a standard sdist/wheel on GitHub releases and is
prepared for PyPI publishing via `.github/workflows/publish.yml` (package name
**`pyzwebkitgtk`**):

```sh
# from a release wheel
pip install pyzwebkitgtk-0.1.0-py3-none-any.whl
# or editable from a checkout
pip install -e .
python -m unittest discover -s tests -v
# build distributions locally
python -m build && python -m twine check dist/*
```

PyPI package name: **`pyzwebkitgtk`**. System-level dependencies (PyGObject with
GTK 4, and the ZWebKitGTK 6.0 library/typelib/helpers) still need to be present
on the machine/container; they are not pulled in as pip wheels.

`pyzwebkitgtk` keeps the engine import lazy, so pure helpers (`target_counter`)
and packaging tests work without a GTK/WebKit runtime.

## License

LGPL-2.1-or-later (same as the WebPrint engine); see `LICENSE`. The vendored
Paged.js asset is MIT-licensed, Copyright (c) 2018 Adam Hyde; the full notice is
in `src/pyzwebkitgtk/vendor/LICENSE.pagedjs.txt` and shipped in the wheel, and
summarized in `THIRD_PARTY_NOTICES.md`. ZWebKitGTK itself is LGPL-2.1-or-later /
BSD-2-Clause; see `zipreport/zwebkitgtk` for the library notices and
corresponding source.

For CSS Paged Media features/gaps see `zipreport/zwebkitgtk`'s
[`PAGED_MEDIA.md`](https://github.com/zipreport/zwebkitgtk/blob/master/PAGED_MEDIA.md).
