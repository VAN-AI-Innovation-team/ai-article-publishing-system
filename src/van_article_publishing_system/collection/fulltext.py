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
    # A feed body shorter than this is not enough. 1 means any feed body is enough.
    min_feed_body_chars: int = 1
    min_page_body_chars: int = 1
    container: str | None = None
    exclude: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractedPage:
    body: str
    title: str = ""
    published: str = ""
    author: str = ""


def extract_article(
    response: HttpResponse, rules: FullTextRules, *, summary: str = ""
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

    body = _page_body(root, rules)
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
    if summary and _squash(body) in _squash(summary):
        raise CollectionError(
            ErrorKind.EXTRACTION_FAILED, "The page only repeats the feed summary."
        )
    return ExtractedPage(
        body=body,
        title=_string(linked.get("headline")) or _meta(root, "og:title"),
        published=_string(linked.get("datePublished")) or _meta(root, "article:published_time"),
        author=_author(linked.get("author")) or _meta(root, "author"),
    )


def _page_body(root: Element, rules: FullTextRules) -> str:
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
    excluded = {id(element) for element in root.select(rules.exclude)} if rules.exclude else set()

    trusted = {id(element) for element in containers} if named else set()

    def skip(element: Element) -> bool:
        if id(element) in excluded or _is_unseen(element):
            return True
        return id(element) not in trusted and _has_noise_name(element)

    return "\n\n".join(text for text in (item.text(skip) for item in containers) if text)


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
    if element.tag in _SKIPPED_TAGS:
        return True
    # Text a reader cannot see must not reach later AI steps.
    if (
        "hidden" in element.attrs
        or element.attrs.get("aria-hidden", "").lower() == "true"
        or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", element.attrs.get("style", ""), re.I)
    ):
        return True
    return False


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


def _squash(value: str) -> str:
    return re.sub(r"\s+", "", value)