# Third-party notices

`pyzwebkitgtk` is licensed under **LGPL-2.1-or-later** (see `LICENSE`).

## Bundled

| Component | Where | License | License text |
|---|---|---|---|
| Paged.js v0.4.3 | `src/pyzwebkitgtk/vendor/paged.polyfill.js` | MIT, Copyright (c) 2018 Adam Hyde | `src/pyzwebkitgtk/vendor/LICENSE.pagedjs.txt` (also included in wheels) |

## System dependencies (not bundled)

`pyzwebkitgtk` loads these from the host/container; they are not included in the
wheel or sdist:

- **ZWebKitGTK** (WebKitGTK 6.0 library fork): LGPL-2.1-or-later (WebCore,
  JavaScriptCore), BSD-2-Clause (WebKit/GTK API layer, parts of WTF) — see
  `zipreport/zwebkitgtk` (`LICENSE`, `LICENSE-BSD-2-Clause`, `NOTICE.md`).
- **PyGObject / GTK 4 / GLib**: LGPL-2.1-or-later / LGPL-2.1-or-later — system
  packages; see their distribution notices.
- `scripts/setup-runtime.sh` installs runtime/test tools via apt (including
  Ghostscript, poppler, Java/veraPDF) as separate programs; they are not part of
  the Python package. If distributing a container image, include their license
  texts and source pointers.
