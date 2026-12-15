"""Two-pass ``target-counter(attr(href), page)`` helpers (pure Python).

WebKit does not resolve ``target-counter()`` during layout. The renderer prints
once in measure-only mode, reads the ``element-id page`` map the fork writes,
then prints again with a user style sheet that replaces each
``target-counter(attr(href), page)`` with the resolved page number, scoped to
the selectors that used it.

The scanners are linear in the document size: documents are untrusted.
"""
import html
import re
from urllib.parse import unquote

_TARGET = re.compile(r"target-counter\(\s*attr\(\s*href\s*\)\s*,\s*page\s*\)", re.I)
_PSEUDO = re.compile(r"(::?(?:after|before))\s*$", re.I)
_A_OPEN = re.compile(r"<a\b", re.I)
_STYLE_OPEN = re.compile(r"<style(?!\w)", re.I)
_STYLE_CLOSE = re.compile(r"</style", re.I)
_HREF_ATTR = re.compile(r"""\bhref\s*=\s*(["'])(#[^"']*)\1""", re.I)
# Upper bound for the override style sheet build_overrides() returns.
MAX_OVERRIDE_BYTES = 4 * 1024 * 1024


def uses_target_counter(text: str) -> bool:
    return bool(_TARGET.search(text))


def find_rules(html_text: str) -> list[tuple[str, str, str]]:
    """``(base_selector, pseudo, content_value)`` for each selector whose rule's
    ``content`` uses target-counter, from the document's ``<style>`` blocks."""
    rules = []
    for style in _style_blocks(html_text):
        for prelude, body in _flat_rules(_strip_comments(style)):
            content = _content_value(body)
            if content is None or not _TARGET.search(content):
                continue
            prelude = prelude.rsplit(";", 1)[-1]   # drop `@import ...;` etc.
            for selector in _split_selectors(prelude):
                pseudo = _PSEUDO.search(selector)
                if not pseudo or selector.startswith("@"):
                    continue
                base = selector[:pseudo.start()]
                stripped = base.rstrip()
                if stripped.endswith("\\") and len(stripped) < len(base):
                    stripped += base[len(stripped)]       # an escaped space stays
                base = stripped or "*"
                rules.append((base, "::" + pseudo.group(1).lstrip(":").lower(), content))
    return rules


def _style_blocks(text):
    """Contents of each ``<style ...>...</style>`` element, in one forward pass."""
    pos = 0
    while True:
        tag = _STYLE_OPEN.search(text, pos)
        if not tag:
            return
        open_end = text.find(">", tag.end())
        if open_end < 0:
            return
        close = _STYLE_CLOSE.search(text, open_end + 1)
        if not close:
            return
        yield text[open_end + 1:close.start()]
        pos = close.end()


def _strip_comments(css):
    """Drop ``/* ... */`` comments; an unclosed comment runs to the end (CSS Syntax)."""
    out, pos = [], 0
    while True:
        start = css.find("/*", pos)
        if start < 0:
            out.append(css[pos:])
            return "".join(out)
        out.append(css[pos:start])
        end = css.find("*/", start + 2)
        if end < 0:
            return "".join(out)
        pos = end + 2


def _flat_rules(css):
    """``(prelude, body)`` for each ``prelude { body }`` with no nested braces."""
    parts = re.split(r"([{}])", css)      # text, brace, text, brace, ...
    for i in range(1, len(parts) - 2, 2):
        if parts[i] == "{" and parts[i + 2] == "}" and parts[i - 1]:
            yield parts[i - 1], parts[i + 1]


def _strip_important(value):
    """``value`` without a trailing ``!important`` (no regex: runs of spaces
    make a backtracking pattern quadratic)."""
    head = value.rstrip()
    if head[-9:].lower() == "important":
        bang = head[:-9].rstrip()
        if bang.endswith("!"):
            return bang[:-1].rstrip()
    return value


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
    pos = 0
    while True:
        tag = _A_OPEN.search(html_text, pos)
        if not tag:
            break
        end = html_text.find(">", tag.end())
        if end < 0:
            break
        match = _HREF_ATTR.search(html_text, tag.end(), end)
        pos = end + 1
        if match:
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
    """User style sheet text resolving target-counter for every linked id: one
    rule per resolved link and selector, the page number in place.

    Raises ``ValueError`` once the sheet would exceed ``MAX_OVERRIDE_BYTES``
    (links times selectors can grow quadratically with the document).
    """
    stripped = {}       # per author rule (its selectors share one content string)
    rules = []
    for base, pseudo, content in find_rules(html_text):
        if id(content) not in stripped:
            stripped[id(content)] = _strip_important(content)
        rules.append((base, pseudo, stripped[id(content)]))
    out = []
    size = 0
    for href, element_id in href_targets(html_text):
        page = page_map.get(element_id)
        if page is None:
            continue
        number = css_string(str(page))
        target = css_string(href)
        for base, pseudo, content in rules:
            value = _TARGET.sub(lambda _m: number, content)
            line = f"{base}[href={target}]{pseudo}{{content:{value} !important}}"
            size += len(line) + 1
            if size > MAX_OVERRIDE_BYTES:
                raise ValueError(f"target-counter overrides exceed {MAX_OVERRIDE_BYTES} bytes")
            out.append(line)
    return "\n".join(out)


def css_string(text: str) -> str:
    """Quote ``text`` as a CSS string literal (control characters as hex escapes)."""
    out = []
    for ch in text:
        if ch in '\\"':
            out.append("\\" + ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7f:
            out.append(f"\\{ord(ch):x} ")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'
