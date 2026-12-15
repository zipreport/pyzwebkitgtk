"""Two-pass ``target-counter(attr(href), page)`` helpers (pure Python).

WebKit does not resolve ``target-counter()`` during layout. The renderer prints
once in measure-only mode, reads the ``element-id page`` map the fork writes,
then prints again with a user style sheet that replaces each
``target-counter(attr(href), page)`` with the resolved page number, scoped to
the selectors that used it.
"""
import html
import re
from urllib.parse import unquote

_TARGET = re.compile(r"target-counter\(\s*attr\(\s*href\s*\)\s*,\s*page\s*\)", re.I)
_STYLE = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.I | re.S)
_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_PSEUDO = re.compile(r"(::?(?:after|before))\s*$", re.I)
_HREF = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*(["'])(#[^"']*)\1""", re.I)


def uses_target_counter(text: str) -> bool:
    return bool(_TARGET.search(text))


def find_rules(html_text: str) -> list[tuple[str, str, str]]:
    """``(base_selector, pseudo, content_value)`` for each selector whose rule's
    ``content`` uses target-counter, from the document's ``<style>`` blocks."""
    rules = []
    for style in _STYLE.findall(html_text):
        style = re.sub(r"/\*.*?\*/", "", style, flags=re.S)
        for match in _RULE.finditer(style):
            content = _content_value(match.group(2))
            if content is None or not _TARGET.search(content):
                continue
            prelude = match.group(1).rsplit(";", 1)[-1]   # drop `@import ...;` etc.
            for selector in _split_selectors(prelude):
                pseudo = _PSEUDO.search(selector)
                if not pseudo or selector.startswith("@"):
                    continue
                base = selector[:pseudo.start()].rstrip() or "*"
                rules.append((base, "::" + pseudo.group(1).lstrip(":").lower(), content))
    return rules


def _split_selectors(prelude):
    """Split a selector list on top-level commas (not inside ``:is(a, b)``)."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(prelude):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(prelude[start:i])
            start = i + 1
    parts.append(prelude[start:])
    return [p.strip() for p in parts if p.strip()]


def _content_value(body):
    value = None
    for decl in body.split(";"):
        name, sep, val = decl.partition(":")
        if sep and name.strip().lower() == "content":
            value = val.strip()
    return value


def href_targets(html_text: str) -> list[tuple[str, str]]:
    """Unique ``(href_value, element_id)`` pairs of in-document anchor links."""
    seen = {}
    for match in _HREF.finditer(html_text):
        href = html.unescape(match.group(2))
        if href not in seen and len(href) > 1:
            seen[href] = unquote(href[1:])
    return list(seen.items())


def read_page_map(path: str) -> dict[str, int]:
    """Parse the fork's ``element-id page`` dump; missing file -> ``{}``."""
    pages = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.rsplit(None, 1)
                if len(parts) == 2 and parts[1].isdigit():
                    pages[parts[0]] = int(parts[1])
    except OSError:
        pass
    return pages


def build_overrides(html_text: str, page_map: dict[str, int]) -> str:
    """User style sheet text resolving target-counter for every linked id."""
    rules = find_rules(html_text)
    out = []
    for href, element_id in href_targets(html_text):
        page = page_map.get(element_id)
        if page is None:
            continue
        number = css_string(str(page))
        for base, pseudo, content in rules:
            value = _TARGET.sub(lambda _m: number, content)
            value = re.sub(r"\s*!\s*important\s*$", "", value, flags=re.I)
            out.append(f"{base}[href={css_string(href)}]{pseudo}"
                       f"{{content:{value} !important}}")
    return "\n".join(out)


def css_string(text: str) -> str:
    """Quote ``text`` as a CSS string literal."""
    escaped = (text.replace("\\", "\\\\").replace('"', '\\"')
               .replace("\n", "\\a ").replace("\r", "\\d "))
    return f'"{escaped}"'
