"""Engine-level target-counter (two-pass).

WebKit does not resolve `target-counter(attr(href), page)` in content. We render
once, read the element id -> page map (dumped by the fork), then append
per-anchor overrides (`a[href="#id"]::after { content: "<page>" }`) and render
again. This targets the common table-of-contents pattern and avoids a second
layout pass inside WebKit.
"""
import os
import re

_TARGET = re.compile(
    r"target-counter\(\s*attr\(\s*href\s*\)\s*,\s*page\s*\)", re.I)


def uses_target_counter(html_text):
    return bool(_TARGET.search(html_text))


def find_pseudo(html_text):
    """Return the pseudo-element ('::after'/'::before') whose rule uses
    target-counter, or None."""
    for style in re.findall(r"<style\b[^>]*>(.*?)</style>", html_text, re.S | re.I):
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", style):
            if not _TARGET.search(m.group(2)):
                continue
            selector = m.group(1).lower()
            if "::after" in selector or ":after" in selector:
                return "::after"
            if "::before" in selector or ":before" in selector:
                return "::before"
    return None


def read_page_map(path):
    pages = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2:
                    try:
                        pages[parts[0]] = int(parts[1])
                    except ValueError:
                        pass
    except OSError:
        pass
    return pages


def href_targets(html_text):
    """Unique fragment ids referenced by anchors."""
    seen = []
    for m in re.finditer(r"""<a\b[^>]*href\s*=\s*["']#([^"']+)["']""",
                         html_text, re.I):
        tid = m.group(1)
        if tid not in seen:
            seen.append(tid)
    return seen


def build_overrides(html_text, page_map, pseudo):
    """Per-anchor content overrides with the resolved page numbers."""
    rules = []
    for tid in href_targets(html_text):
        page = page_map.get(tid)
        if page is None:
            continue
        rules.append(
            f'a[href="#{tid}"]{pseudo}{{content:"{page}" !important;}}')
    return "".join(rules)
