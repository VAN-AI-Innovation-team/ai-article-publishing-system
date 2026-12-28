"""A small HTML tree with simple selectors, built on the standard library.

Supported selectors: ``tag``, ``.class``, ``#id``, ``[attr]``, ``[attr=value]``,
combinations such as ``div.body[itemprop=articleBody]``, descendants separated
by spaces, and alternatives separated by commas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Iterator
import re

_VOID_TAGS = frozenset(
    "area base br col embed hr img input link meta param source track wbr".split()
)
_BLOCK_TAGS = frozenset(
    "address article aside blockquote dd div dl dt fieldset figcaption figure footer form "
    "h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section table tbody td th tr ul".split()
)
_MAX_DEPTH = 256  # deeper markup is flattened so hostile pages stay cheap to process


@dataclass(eq=False, slots=True)
class Element:
    tag: str
    attrs: dict[str, str]
    parent: Element | None = None
    children: list[Element | str] = field(default_factory=list)

    @property
    def classes(self) -> list[str]:
        return self.attrs.get("class", "").split()

    def walk(self) -> Iterator[Element]:
        """Yield this element and its descendants in document order."""

        stack: list[Element] = [self]
        while stack:
            element = stack.pop()
            yield element
            stack.extend(c for c in reversed(element.children) if isinstance(c, Element))

    def select(self, selector: str) -> list[Element]:
        """Return descendants matching ``selector`` in document order."""

        alternatives = parse_selector(selector)
        return [
            element
            for element in self.walk()
            if element is not self
            and any(_matches(element, steps, self) for steps in alternatives)
        ]

    def text(self, skip=lambda element: False) -> str:  # noqa: ANN001
        """Readable text; blocks become paragraphs. ``skip`` leaves elements out."""

        parts: list[str] = []
        stack: list[Element | str] = [self]
        while stack:
            node = stack.pop()
            if isinstance(node, str):
                parts.append(node)
                continue
            if node.tag in {"script", "style", "template", "noscript"} or skip(node):
                continue
            if node.tag == "br":
                parts.append("\n")
                continue
            block = node.tag in _BLOCK_TAGS
            if block:
                parts.append("\0")
                stack.append("\0")
            stack.extend(reversed(node.children))
        paragraphs = []
        for paragraph in "".join(parts).split("\0"):
            lines = (re.sub(r"\s+", " ", line).strip() for line in paragraph.split("\n"))
            cleaned = "\n".join(line for line in lines if line)
            if cleaned:
                paragraphs.append(cleaned)
        return "\n\n".join(paragraphs)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("#document", {})
        self._open = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._close_implied(tag)
        parent = self._open[-1]
        element = Element(tag, {name: value or "" for name, value in reversed(attrs)}, parent)
        parent.children.append(element)
        if tag not in _VOID_TAGS and len(self._open) < _MAX_DEPTH:
            self._open.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)  # in HTML "<div/>" still opens a div

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._open) - 1, 0, -1):
            if self._open[index].tag == tag:
                del self._open[index:]
                return

    def handle_data(self, data: str) -> None:
        # NUL marks paragraph boundaries in Element.text, so it must not come from input.
        # Source line breaks are plain spaces in HTML.
        self._open[-1].children.append(re.sub(r"[\0\s]+", " ", data))

    def _close_implied(self, tag: str) -> None:
        if tag in _BLOCK_TAGS and self._open[-1].tag == "p":
            self._open.pop()
        for siblings, limits in (
            ({"li"}, {"ul", "ol"}),
            ({"dt", "dd"}, {"dl"}),
            ({"td", "th"}, {"tr", "table"}),
            ({"tr"}, {"table"}),
        ):
            if tag in siblings:
                for index in range(len(self._open) - 1, 0, -1):
                    if self._open[index].tag in limits:
                        break
                    if self._open[index].tag in siblings:
                        del self._open[index:]
                        break


def parse_html(text: str) -> Element:
    builder = _TreeBuilder()
    builder.feed(text)
    builder.close()
    return builder.root


def decode_html(body: bytes, charset: str | None) -> str:
    """Decode with the HTTP charset, then the page's own declaration, then UTF-8."""

    if body.startswith(b"\xef\xbb\xbf"):
        return body[3:].decode("utf-8", errors="replace")
    if charset is None:
        found = re.search(rb"<meta[^>]{0,200}?charset\s*=\s*[\"']?\s*([A-Za-z0-9_-]+)", body[:4096], re.I)
        charset = found.group(1).decode("ascii") if found else "utf-8"
    if charset.lower().replace("_", "-") in {"euc-kr", "ks-c-5601-1987", "ksc5601"}:
        charset = "cp949"  # superset that Korean sites use under the euc-kr label
    try:
        return body.decode(charset, errors="replace")
    except (LookupError, UnicodeError):
        return body.decode("utf-8", errors="replace")


# -- selectors ---------------------------------------------------------------

_Step = tuple[str | None, tuple[tuple[str, str | None], ...]]
_TOKEN = re.compile(
    r"(?P<tag>^[A-Za-z][A-Za-z0-9-]*)|\.(?P<cls>[\w-]+)|#(?P<id>[\w-]+)"
    r"|\[(?P<attr>[\w:-]+)(?:=(?P<q>[\"']?)(?P<value>[^\"'\]\s]*)(?P=q))?\]"
)


def parse_selector(selector: str) -> tuple[tuple[_Step, ...], ...]:
    """Parse a selector, raising ``ValueError`` for anything unsupported."""

    alternatives = []
    for part in selector.split(","):
        steps = tuple(_parse_step(step) for step in part.split())
        if not steps:
            raise ValueError(f"Empty selector in {selector!r}")
        alternatives.append(steps)
    return tuple(alternatives)


def _parse_step(text: str) -> _Step:
    tag: str | None = None
    conditions: list[tuple[str, str | None]] = []
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise ValueError(f"Unsupported selector: {text!r}")
        if match["tag"]:
            tag = match["tag"].lower()
        elif match["cls"]:
            conditions.append(("class", match["cls"]))
        elif match["id"]:
            conditions.append(("id", match["id"]))
        else:
            conditions.append((f"={match['attr'].lower()}", match["value"]))
        position = match.end()
    return tag, tuple(conditions)


def _matches_step(element: Element, step: _Step) -> bool:
    tag, conditions = step
    if tag is not None and element.tag != tag:
        return False
    for name, value in conditions:
        if name == "class":
            if value not in element.classes:
                return False
        elif name == "id":
            if element.attrs.get("id") != value:
                return False
        elif name[1:] not in element.attrs or (
            value is not None and element.attrs[name[1:]] != value
        ):
            return False
    return True


def _matches(element: Element, steps: tuple[_Step, ...], root: Element) -> bool:
    if not _matches_step(element, steps[-1]):
        return False
    remaining = len(steps) - 2
    ancestor = element.parent
    while remaining >= 0 and ancestor is not None and ancestor is not root:
        if _matches_step(ancestor, steps[remaining]):
            remaining -= 1
        ancestor = ancestor.parent
    return remaining < 0
