# Security policy

`pyzwebkitgtk` binds the ZWebKitGTK library fork (`zipreport/zwebkitgtk`). Its
`Renderer` prints documents with JavaScript off, an ephemeral network session
cleared after every job, a main-frame navigation lock, no new windows or
downloads, and an optional origin allow-list (`Policy.allowed_origins`). See
`docs/guide.md` ("Security model") for what each control does and does not cover.

## Supported versions

The current release (0.4.x) with ZWebKitGTK `2.54.5-r4` or later on that line.
Older binding/library versions are unsupported.

## Reporting a vulnerability

Do not open a public issue for an unpatched vulnerability. Use GitHub's
private vulnerability reporting for `zipreport/pyzwebkitgtk` (or the affected
sibling repository) or contact the maintainers privately. Include version,
reproducer, impact and whether it reproduces with upstream WebKitGTK. Upstream
WebKit issues should also be reported through the upstream WebKit process.

## Hardening

- Keep `Policy(javascript=False)` for untrusted input.
- Set `Policy.allowed_origins` for untrusted documents; network access is not
  restricted by default. For stronger isolation run the renderer in a network
  namespace or container without network access.
- With the `pyzwebkitgtk` command, keep `--root` to the document's own assets:
  every non-dot file under it is readable by the document, and the 127.0.0.1
  server is reachable by other local users while it runs.
- Keep WebKit's bubblewrap sandbox on (the default).
- Pin the ZWebKitGTK release and stage the helper processes and injected
  bundle from the same build.
- Treat PDF post-processing tools as separate attack surface.

See `zipreport/zwebkitgtk` `SECURITY.md` for library-specific notes.
