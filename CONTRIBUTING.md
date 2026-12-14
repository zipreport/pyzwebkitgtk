# Contributing to pyzwebkitgtk

`pyzwebkitgtk` is the Python binding layer for the ZWebKitGTK library fork
(`zipreport/zwebkitgtk`). The application using these bindings is
`zipreport/webprint`.

## Licensing of contributions

By contributing, you agree that your contributions are licensed under the
project license, **LGPL-2.1-or-later** (see `LICENSE`). Keep third-party
copyright/license notices intact.

## Development

```sh
python -m unittest discover -s tests -v
python -m build && python -m twine check dist/*
```

`pyzwebkitgtk` keeps the GI/WebKit engine import lazy so pure helpers and
packaging tests work without GTK/WebKit; engine integration tests live in the
consumer repository (`zipreport/webprint`). Changes affecting paged-media
behaviour should keep the contract in `zipreport/zwebkitgtk`'s `PAGED_MEDIA.md`
in sync.

CI and publishing workflows are opt-in (`workflow_dispatch`). Use GitHub issues
for bugs with a reproducer and versions; report vulnerabilities via
[SECURITY.md](SECURITY.md).

## Code of conduct

Participation is governed by the [Code of Conduct](CODE_OF_CONDUCT.md).
