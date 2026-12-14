# Security policy

`pyzwebkitgtk` binds the ZWebKitGTK library fork. Its default `SecurityPolicy`
disables JavaScript, plugins, media, storage and persistence for untrusted
documents, and confines document/assets to a bundle root with size/page/byte
limits.

## Supported versions

The current release (0.1.x) targeting ZWebKitGTK `2.54.5-r2` (or later `rN` on
that line). Older binding/library versions are unsupported.

## Reporting a vulnerability

Do not open a public issue for an unpatched vulnerability. Use GitHub's
private vulnerability reporting for `zipreport/pyzwebkitgtk` (or the affected
sibling repository) or contact the maintainers privately. Include version,
reproducer, impact and whether it reproduces with upstream WebKitGTK. Upstream
WebKit issues should also be reported through the upstream WebKit process.

## Hardening

- Keep JavaScript disabled for untrusted input; use `paged=True` only for
  trusted documents.
- Render untrusted input under a network-isolated sandbox (e.g. bubblewrap
  `--unshare-net`); WebKitGTK cannot block network itself.
- Pin the ZWebKitGTK release/digest and stage matching helper processes and
  injected bundle from the same build.
- Treat PDF post-processing/external tools as separate attack surface.
See `zipreport/zwebkitgtk` `SECURITY.md` for library-specific notes.
