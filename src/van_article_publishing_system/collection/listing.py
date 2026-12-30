"""Find article links on an approved listing page (issue #32).

For outlets without RSS or an API. Every page structure is described by
settings; nothing outside the configured rows, link pattern, hosts and page
limit is followed. Results are ``FeedItem`` values, so normalization, storage
and duplicate handling are the same as for RSS.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timezone
from typing import Callable
from urllib.parse import urldefrag, urljoin, urlsplit
import re

from .dates import parse_published
from .errors import CollectionError, ErrorKind
from .feeds import FeedItem
from .html_dom import Element, decode_html, parse_html
from .http_client import HttpResponse, SourceAccess


@dataclass(frozen=True, slots=True)
class ListingRules:
    urls: tuple[str, ...]
    item: str
    link: str = "a"
    title: str | None = None  # defaults to the link text
    published: str | None = None
    published_format: str | None = None
    link_pattern: str | None = None
    next_page: str | None = None
    max_pages: int = 1

    def accepts_article(self, access: SourceAccess, url: str) -> bool:
        return _permitted(access, url) and (
            not self.link_pattern or re.search(self.link_pattern, url) is not None
        )


@dataclass(frozen=True, slots=True)
class ListingResult:
    items: tuple[FeedItem, ...]
    ignored_links: int = 0
    # Set when a later page failed after earlier pages produced items.
    warning: CollectionError | None = None


def collect_listing(
    access: SourceAccess,
    rules: ListingRules,
    fetch: Callable[[str], HttpResponse],
    *,
    naive_offset: timezone | None = None,
    max_items: int = 500,
) -> ListingResult:
    """Read the listing pages of one source, up to ``max_pages`` in total."""

    if not access.source.eligible_for_collection or access.source.collection_method != "listing":
        raise CollectionError(ErrorKind.NOT_ELIGIBLE, "Source is not enabled for listing collection.")
    items: dict[str, FeedItem] = {}
    ignored = 0
    queue = list(rules.urls)
    visited: set[str] = set()
    while queue and len(visited) < rules.max_pages and len(items) < max_items:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            if not _permitted(access, url):
                raise CollectionError(ErrorKind.HOST_NOT_ALLOWED, "Listing URL is not allowed.")
            response = fetch(url)
            found, skipped, next_url = parse_listing(
                access, rules, response, naive_offset=naive_offset
            )
        except CollectionError as exc:
            if items:
                return ListingResult(tuple(items.values()), ignored, warning=exc)
            raise
        for item in found:
            items.setdefault(item.link or "", item)
        ignored += skipped
        if next_url:
            queue.insert(0, next_url)
    return ListingResult(tuple(items.values())[:max_items], ignored)


def parse_listing(
    access: SourceAccess,
    rules: ListingRules,
    response: HttpResponse,
    *,
    naive_offset: timezone | None = None,
) -> tuple[list[FeedItem], int, str | None]:
    """Return (items, ignored link count, next page URL) for one page."""

    if response.content_type not in {"", "text/html", "application/xhtml+xml"}:
        raise CollectionError(
            ErrorKind.UNSUPPORTED_CONTENT, f"Expected an HTML page, got {response.content_type}."
        )
    root = parse_html(decode_html(response.body, response.charset))
    rows = root.select(rules.item)
    if not rows:
        raise CollectionError(
            ErrorKind.STRUCTURE_CHANGED, f"No row matches the listing rule '{rules.item}'."
        )

    items: list[FeedItem] = []
    ignored = 0
    for row in rows:
        link = _first(row, rules.link)
        url = _absolute(response.url, link)
        if url is None or not rules.accepts_article(access, url):
            ignored += 1
            continue
        title = _first(row, rules.title) if rules.title else link
        title_text = re.sub(r"\s+", " ", title.text()).strip() if title else ""
        if not title_text:
            ignored += 1
            continue
        items.append(
            FeedItem(
                source_id=access.source.source_id,
                title=title_text,
                link=url,
                guid=None,
                published=_published(row, rules, naive_offset),
                author=None,
                summary=None,
                content=None,
            )
        )
    if not items:
        raise CollectionError(
            ErrorKind.STRUCTURE_CHANGED,
            f"{len(rows)} rows matched, but none had a permitted article link and a title.",
        )

    next_url = None
    if rules.next_page:
        next_url = _absolute(response.url, _first(root, rules.next_page))
        if next_url and not _permitted(access, next_url):
            next_url = None
    return items, ignored, next_url


def _first(element: Element, selector: str) -> Element | None:
    found = element.select(selector)
    return found[0] if found else None


def _absolute(base: str, link: Element | None) -> str | None:
    href = link.attrs.get("href", "").strip() if link else ""
    if not href or href.startswith("#"):
        return None
    try:
        return urldefrag(urljoin(base, href)).url
    except ValueError:
        return None


def _permitted(access: SourceAccess, url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme in {"http", "https"} and parts.username is None
                and parts.password is None and access.allows(parts))
    except ValueError:
        return False


def _published(row: Element, rules: ListingRules, naive_offset: timezone | None) -> str | None:
    """ISO time when it can be established, otherwise the page's own text."""

    element = _first(row, rules.published) if rules.published else None
    if element is None:
        return None
    text = element.text()
    for value, date_format in (
        (element.attrs.get("datetime"), None), (text, rules.published_format),
    ):
        parsed = parse_published(value, naive_offset=naive_offset, date_format=date_format)
        if parsed is not None:
            return parsed.isoformat()
    return text or element.attrs.get("datetime") or None
