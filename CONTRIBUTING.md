# Contributing to pyzwebkitgtk

`pyzwebkitgtk` is the Python binding layer for the ZWebKitGTK library fork
(`zipreport/zwebkitgtk`): runtime loading, `print_to_pdf`, the `Renderer`
print engine and the `pyzwebkitgtk` command.

## Licensing of contributions

By contributing, you agree that your contributions are licensed under the
project license, **LGPL-2.1-or-later** (see `LICENSE`). Keep third-party
copyright/license notices intact.

## Development

```sh
python -m unittest discover -s tests -v
ZWEBKITGTK_BUILD=../zwebkitgtk/zwebkitgtk/build scripts/test-container.sh -v
python -m build && python -m twine check dist/*
```

`pyzwebkitgtk` keeps the GI/WebKit engine import lazy so pure helpers and
packaging tests work without GTK/WebKit. The integration tests
(`tests/integration`) skip without a ZWebKitGTK runtime; run them with
`scripts/test-container.sh` against a ZWebKitGTK build. Changes affecting
paged-media behaviour should keep the contract in `zipreport/zwebkitgtk`'s
`PAGED_MEDIA.md` in sync.

CI runs the unit tests on every push and pull request; publishing is opt-in
(`workflow_dispatch`). Use GitHub issues
for bugs with a reproducer and versions; report vulnerabilities via
[SECURITY.md](SECURITY.md).

## Code of conduct

Participation is governed by the [Code of Conduct](CODE_OF_CONDUCT.md).
