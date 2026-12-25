"""Two-pass ``target-counter(attr(href), page)`` helpers (pure Python).

WebKit does not resolve ``target-counter()`` during layout. The renderer
rewrites each ``target-counter(attr(href), page)`` in the document's parsed
style rules to ``var(--zwebkit-tc)`` (``REWRITE_SCRIPT``), prints once
in measure-only mode with ``PLACEHOLDER_SHEET``, reads the ``element-id page``
map the fork writes, then prints again with a user style sheet that sets the
property to the resolved page number on each linking element (or, past
``MAX_FAST_RULES`` links, with the property set on the elements themselves). The
author's own rules carry the number, so the author cascade decides which content
applies.

The scanners are linear in the document size: documents are untrusted.
"""
import html
import json
import re
from urllib.parse import unquote

_TARGET = re.compile(r"target-counter\(\s*attr\(\s*href\s*\)\s*,\s*page\s*\)", re.I)
_PSEUDO = re.compile(r"(::?(?:after|before))\s*$", re.I)
_A_OPEN = re.compile(r"<a\b", re.I)
_STYLE_OPEN = re.compile(r"<style(?!\w)", re.I)
_STYLE_CLOSE = re.compile(r"</style", re.I)
# An href attribute whose value is a fragment: quoted, or failing that unquoted
# (ending at HTML whitespace, a quote or ">"), so "href=#x" written inside
# another attribute's value never overrides a quoted href. The name must start
# after whitespace, "/" or a closing quote: data-href or @href is another name.
_HREF_NAME = r"""(?<=[\t\n\f\r /"'])href[\t\n\f\r ]*=[\t\n\f\r ]*"""
_HREF_QUOTED = re.compile(_HREF_NAME + r"""(["'])(#[^"']*)\1""", re.I)
_HREF_UNQUOTED = re.compile(_HREF_NAME + r"""(#[^\t\n\f\r "'>]*)""", re.I)
# Upper bound for what build_overrides() and build_number_script() embed.
MAX_OVERRIDE_BYTES = 4 * 1024 * 1024
# WebKit tests every link against every rule of the build_overrides() sheet: the
# final print takes one to two seconds at this many, and 40 s at 15,000. Past it
# the renderer uses build_number_script().
MAX_FAST_RULES = 2000
# The custom property the rewritten rules read the page number from.
PAGE_PROPERTY = "--zwebkit-tc"
# The fork draws an unresolved target-counter as one space: the measure pass
# lays out the same. On every element, so a link's descendants do not inherit
# its number.
PLACEHOLDER_SHEET = f'*{{{PAGE_PROPERTY}:" "}}'
# Run in the page (a script world of its own) before the measure pass: edits
# the parsed rules through the CSSOM (style sheets, @import, grouping and
# nested rules, adopted sheets, open shadow roots), so no sheet is re-parsed or
# fetched again. Text inside CSS strings is kept; cross-origin sheets, whose
# rules cannot be read, are skipped. No var() fallback: one holding
# target-counter() makes the fork drop the whole content. Returns how many
# declarations it changed.
REWRITE_SCRIPT = rf"""(() => {{
  const re = new RegExp({json.dumps(_TARGET.pattern)}, "gi");
  const strings = /("(?:[^"\\]|\\.)*")/;
  // Built-ins are read through the prototypes: named elements of the document
  // (<form name=styleSheets>, <input name=shadowRoot>) shadow them on the
  // objects themselves, in this script world too.
  const getter = (proto, name) => Object.getOwnPropertyDescriptor(proto, name).get;
  const sheets = new Map([[Document.prototype, getter(Document.prototype, "styleSheets")],
                          [ShadowRoot.prototype, getter(ShadowRoot.prototype, "styleSheets")]]);
  const adopted = new Map([[Document.prototype, getter(Document.prototype, "adoptedStyleSheets")],
                           [ShadowRoot.prototype, getter(ShadowRoot.prototype, "adoptedStyleSheets")]]);
  const all = new Map([[Document.prototype, Document.prototype.querySelectorAll],
                       [ShadowRoot.prototype, DocumentFragment.prototype.querySelectorAll]]);
  const shadowRoot = getter(Element.prototype, "shadowRoot");
  const seen = new Set();
  let n = 0;
  function rules(list) {{
    for (const r of list) {{
      if (r.style) {{
        const v = r.style.getPropertyValue("content");
        const u = v.split(strings)
          .map((part, i) => i % 2 ? part : part.replace(re, "var({PAGE_PROPERTY})")).join("");
        if (u !== v) {{
          r.style.setProperty("content", u, r.style.getPropertyPriority("content"));
          n++;
        }}
      }}
      if (r.styleSheet) sheet(r.styleSheet);
      if (r.cssRules) rules(r.cssRules);
    }}
  }}
  function sheet(s) {{
    if (seen.has(s)) return;
    seen.add(s);
    let list;
    try {{ list = s.cssRules; }} catch (e) {{ return; }}
    rules(list);
  }}
  function root(r, proto) {{
    for (const s of sheets.get(proto).call(r)) sheet(s);
    for (const s of adopted.get(proto).call(r)) sheet(s);
    for (const el of all.get(proto).call(r, "*")) {{
      const inner = shadowRoot.call(el);
      if (inner) root(inner, ShadowRoot.prototype);
    }}
  }}
  root(document, Document.prototype);
  return n;
}})()"""
# build_number_script() fills in __PAGES__. Built-ins are read through the
# prototypes, as above.
_NUMBER_SCRIPT = f"""(() => {{
  const pages = new Map(Object.entries(JSON.parse(__PAGES__)));
  const getter = (proto, name) => Object.getOwnPropertyDescriptor(proto, name).get;
  const shadowRoot = getter(Element.prototype, "shadowRoot");
  const attribute = Element.prototype.getAttribute;
  const styles = [HTMLElement, SVGElement, MathMLElement].map(c => [c, getter(c.prototype, "style")]);
  let n = 0;
  function root(r, all) {{
    for (const el of all.call(r, "*")) {{
      const page = pages.get(attribute.call(el, "href"));
      const style = page !== undefined && styles.find(([c]) => el instanceof c);
      if (style) {{
        style[1].call(el).setProperty("{PAGE_PROPERTY}", `"${{page}}"`);
        n++;
      }}
      const inner = shadowRoot.call(el);
      if (inner) root(inner, DocumentFragment.prototype.querySelectorAll);
    }}
  }}
  root(document, Document.prototype.querySelectorAll);
  return n;
}})()"""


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
        match = (_HREF_QUOTED.search(html_text, tag.end(), end)
                 or _HREF_UNQUOTED.search(html_text, tag.end(), end))
        pos = end + 1
        if match:
            href = html.unescape(match.groups()[-1])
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
    """User style sheet text for the pass after ``REWRITE_SCRIPT``: the
    placeholder, then the page number on each element linking to a resolved id
    (one rule per link, whatever the selectors).

    Raises ``ValueError`` once the sheet would exceed ``MAX_OVERRIDE_BYTES``.
    """
    out = [PLACEHOLDER_SHEET]
    size = len(PLACEHOLDER_SHEET)
    for href, element_id in href_targets(html_text):
        page = page_map.get(element_id)
        if page is None:
            continue
        line = f"[href={css_string(href)}]{{{PAGE_PROPERTY}:{css_string(str(page))}}}"
        size += len(line) + 1
        if size > MAX_OVERRIDE_BYTES:
            raise ValueError(f"target-counter overrides exceed {MAX_OVERRIDE_BYTES} bytes")
        out.append(line)
    return "\n".join(out)


def build_number_script(html_text: str, page_map: dict[str, int]) -> str:
    """Script setting the page number on each element linking to a resolved id,
    as an inline ``--zwebkit-tc``; it returns how many it set. For documents with
    more than ``MAX_FAST_RULES`` links. Evaluate it in a script world of its own,
    with ``PLACEHOLDER_SHEET`` still in place.

    Unlike the ``build_overrides`` sheet it reaches only the HTML, SVG and MathML
    elements present when it runs, outside closed shadow roots, and gives them a
    ``style`` attribute.

    Raises ``ValueError`` once the numbers would exceed ``MAX_OVERRIDE_BYTES``.
    """
    pages = {href: page_map[element_id] for href, element_id in href_targets(html_text)
             if element_id in page_map}
    data = json.dumps(pages, separators=(",", ":"), ensure_ascii=False)
    if len(data) > MAX_OVERRIDE_BYTES:
        raise ValueError(f"target-counter numbers exceed {MAX_OVERRIDE_BYTES} bytes")
    return _NUMBER_SCRIPT.replace("__PAGES__", json.dumps(data))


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
