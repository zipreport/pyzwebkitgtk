# Changelog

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
