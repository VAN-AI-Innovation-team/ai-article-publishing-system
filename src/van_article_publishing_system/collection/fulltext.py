"""Extract an article's text from an approved article page (issue #31).

Only text found in a configured or clearly marked article container is used.
When the page does not identify its article, extraction fails instead of
returning menus or a summary as if it were the full text.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re

from .errors import CollectionError, ErrorKind
from .html_dom import Element, decode_html, parse_html
from .http_client import HttpResponse

_SKIPPED_TAGS = frozenset(  # h1 is the headline, which is stored separately
    "h1 nav aside footer header form button figure figcaption iframe svg select dialog".split()
)
_NOISE_WORDS = frozenset(
    "ad ads advert advertisement banner related recommend recommended share sns social "
    "breadcrumb comment comments newsletter promo sponsored subscribe".split()
)
_HTML_TYPES = frozenset({"", "text/html", "application/xhtml+xml"})
_ARTICLE_TYPES = frozenset(
    {"Article", "NewsArticle", "ReportageNewsArticle", "BlogPosting", "AnalysisNewsArticle"}
)


@dataclass(frozen=True, slots=True)
class FullTextRules:
    """Per-source settings. ``allowed`` must be switched on explicitly."""

    allowed: bool = False
    # Without an editorial rule, keep RSS text but defer both decisions.
    min_feed_body_chars: int | None = None
    min_page_body_chars: int = 1
    container: str | None = None
    exclude: str | None = None

    def sufficient_feed_body(self, body: str, summary: str) -> bool:
        return (
            self.min_feed_body_chars is not None
            and len(body) >= self.min_feed_body_chars
            and not _repeats(body, summary)
        )


@dataclass(frozen=True, slots=True)
class ExtractedPage:
    body: str
    title: str = ""
    published: str = ""
    author: str = ""


def extract_article(
    response: HttpResponse, rules: FullTextRules, *, summary: str = "", partial_body: str = ""
) -> ExtractedPage:
    """Return the article text and metadata, or raise a classified ``CollectionError``."""

    if response.content_type not in _HTML_TYPES:
        raise CollectionError(
            ErrorKind.UNSUPPORTED_CONTENT, f"Expected an HTML page, got {response.content_type}."
        )
    root = parse_html(decode_html(response.body, response.charset))
    linked = _linked_article(root)
    if str(linked.get("isAccessibleForFree", "")).strip().lower() in {
        "false", "http://schema.org/false", "https://schema.org/false"
    }:
        raise CollectionError(ErrorKind.PAYWALLED, "The page is marked as not free to read.")

    excluded = set(root.select(rules.exclude)) if rules.exclude else set()
    body = _page_body(root, rules, excluded)
    if not body and rules.container is None:
        value = linked.get("articleBody")
        body = parse_html(value).text() if isinstance(value, str) else ""
    if not body:
        raise CollectionError(ErrorKind.EXTRACTION_FAILED, "No article text was found on the page.")
    if len(body) < rules.min_page_body_chars:
        raise CollectionError(
            ErrorKind.EXTRACTION_FAILED,
            f"Extracted text has {len(body)} characters, below the configured minimum.",
        )
    if _repeats(body, summary) or _repeats(body, partial_body):
        raise CollectionError(
            ErrorKind.EXTRACTION_FAILED, "The page only repeats the summary or partial feed text."
        )
    headline, published = _article_metadata(root, excluded)
    return ExtractedPage(
        body=body,
        title=_string(linked.get("headline")) or _meta(root, "og:title") or headline,
        published=_string(linked.get("datePublished")) or _meta(root, "article:published_time") or published,
        author=_author(linked.get("author")) or _meta(root, "author"),
    )


def _article_metadata(root: Element, excluded: set[Element]) -> tuple[str, str]:
    """Use a single visible article heading and explicitly marked publication time."""

    articles = root.select("article")
    if len(articles) != 1:
        return "", ""

    def visible(node: Element | None) -> bool:
        while node is not None:
            if node in excluded or _hidden(node) or node.tag in {"nav", "aside", "footer"}:
                return False
            node = node.parent
        return True

    headings = [h for h in articles[0].select("h1") if visible(h)]
    times = [t for t in articles[0].select("time[itemprop=datePublished]") if visible(t)]
    return (
        _string(headings[0].text(lambda e: e in excluded or _hidden(e))) if len(headings) == 1 else "",
        _string(times[0].attrs.get("datetime")) if len(times) == 1 else "",
    )


def _page_body(root: Element, rules: FullTextRules, excluded: set[Element]) -> str:
    # A container named by config or markup is the article even if its class
    # names look like noise, for example "article-body has-share".
    named = True
    if rules.container is not None:
        containers = _outermost(root.select(rules.container))
    else:
        containers = _outermost(root.select("[itemprop=articleBody]"))
        if not containers:
            named = False
            containers = _outermost(root.select("article"))
            if len(containers) != 1:  # none, or a page of article cards
                return ""
    trusted = set(containers) if named else set()

    def skip(element: Element) -> bool:
        if element in excluded or _is_unseen(element):
            return True
        return element not in trusted and _has_noise_name(element)

    def visible_text(item: Element) -> str:
        # text() starts at the chosen element, so check its ancestors here.
        parent = item.parent
        while parent is not None:
            if parent in excluded or _is_unseen(parent):
                return ""
            parent = parent.parent
        return item.text(skip)

    return "\n\n".join(text for text in (visible_text(item) for item in containers) if text)


def _outermost(elements: list[Element]) -> list[Element]:
    chosen = {id(element) for element in elements}
    result = []
    for element in elements:
        ancestor = element.parent
        while ancestor is not None and id(ancestor) not in chosen:
            ancestor = ancestor.parent
        if ancestor is None:
            result.append(element)
    return result


def _is_unseen(element: Element) -> bool:
    return (element.tag in _SKIPPED_TAGS or _hidden(element)
            or (element.tag == "time" and element.attrs.get("itemprop") == "datePublished"))


def _hidden(element: Element) -> bool:
    return bool(
        element.tag in {"template", "noscript"}
        or "hidden" in element.attrs
        or element.attrs.get("aria-hidden", "").lower() == "true"
        or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", element.attrs.get("style", ""), re.I)
    )


def _has_noise_name(element: Element) -> bool:
    names = f"{element.attrs.get('class', '')} {element.attrs.get('id', '')}".lower()
    return not _NOISE_WORDS.isdisjoint(re.split(r"[^a-z0-9]+", names))


def _linked_article(root: Element) -> dict:
    """Return the page's JSON-LD article object, or an empty dict."""

    for script in root.select("script[type=application/ld+json]"):
        try:
            document = json.loads("".join(c for c in script.children if isinstance(c, str)))
        except (ValueError, RecursionError):
            continue
        entries = document if isinstance(document, list) else [document]
        for entry in list(entries):
            if isinstance(entry, dict) and isinstance(entry.get("@graph"), list):
                entries = [*entries, *entry["@graph"]]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            types = entry.get("@type")
            names = types if isinstance(types, list) else [types]
            if any(isinstance(name, str) and name in _ARTICLE_TYPES for name in names):
                return entry
    return {}


def _meta(root: Element, name: str) -> str:
    for element in root.select("meta"):
        if name in (element.attrs.get("property"), element.attrs.get("name")):
            return _string(element.attrs.get("content"))
    return ""


def _author(value: object) -> str:
    entries = value if isinstance(value, list) else [value]
    names = (_string(e.get("name") if isinstance(e, dict) else e) for e in entries)
    return ", ".join(name for name in names if name)


def _string(value: object) -> str:
    return re.sub(r"\s+", " ", value).strip()[:500] if isinstance(value, str) else ""


def _repeats(body: str, excerpt: str) -> bool:
    return bool(excerpt) and re.sub(r"\s+", "", body) in re.sub(r"\s+", "", excerpt)
