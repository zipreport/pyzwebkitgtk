"""Render many documents with one warm renderer, as a worker process would.

    python examples/batch.py OUT_DIR URL [URL ...]

One Renderer keeps its WebView (and web process) warm between jobs. A failed
job raises RenderError and does not stop the batch: after a timeout or crash
the renderer builds a fresh view on the next job. Recycling the renderer every
N jobs bounds memory growth in long-running workers. For parallelism, run one
such worker per CPU core (separate processes; GTK is single threaded).
"""
import os
import sys
import time

from pyzwebkitgtk import PageSetup, Policy, Renderer, RenderError

RECYCLE_EVERY = 500


def new_renderer():
    return Renderer(Policy(timeout=30), page_setup=PageSetup(size="A4", margins_mm=15))


def main(out_dir, urls):
    os.makedirs(out_dir, exist_ok=True)
    renderer = new_renderer()
    started, failures = time.perf_counter(), 0
    try:
        for n, url in enumerate(urls, 1):
            out = os.path.join(out_dir, f"{n:05d}.pdf")
            try:
                result = renderer.render_url(url, out)
                print(f"ok   {url} -> {out} ({result.pages} pages, {result.total_s:.2f}s)")
            except RenderError as exc:
                failures += 1
                print(f"fail {url}: {exc}", file=sys.stderr)
            if n % RECYCLE_EVERY == 0:
                renderer.close()
                renderer = new_renderer()
    finally:
        renderer.close()
    elapsed = time.perf_counter() - started
    print(f"{len(urls)} jobs, {failures} failed, {elapsed:.1f}s")
    return 1 if failures else 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2:]))
