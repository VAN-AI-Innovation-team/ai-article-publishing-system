"""Load the settings of the collection pipeline.

Approval, usage terms and active flags stay in the source registry. This file
only adds how to collect: limits, extra hosts, listing rules, full-text rules
and grouping conditions. Unknown keys are errors, so a misspelled limit cannot
be ignored silently.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import re

import yaml

from ..processing.story_candidates import StoryRules
from ..sources.registry import Source, SourceRegistry, load_source_registry
from .dates import parse_utc_offset
from .fulltext import FullTextRules
from .html_dom import parse_selector
from .http_client import HttpSettings, SourceAccess
from .listing import ListingRules


class CollectionConfigError(ValueError):
    """The configuration file cannot be used."""


@dataclass(frozen=True, slots=True)
class RetrySettings:
    max_attempts: int = 3  # total tries per request, including the first
    backoff_seconds: float = 2.0  # doubled after every failed try
    max_backoff_seconds: float = 60.0
    fulltext_max_cycles: int = 3  # cycles in which one article may be tried again


@dataclass(frozen=True, slots=True)
class SourceSettings:
    allowed_hosts: tuple[str, ...] = ()
    min_interval_seconds: float = 0.0
    naive_offset: timezone | None = None
    fulltext: FullTextRules = FullTextRules()
    listing: ListingRules | None = None

    def can_fetch_page(self, source: Source) -> bool:
        if not self.fulltext.allowed or not source.eligible_for_collection:
            return False
        if source.collection_method == "listing":
            return self.listing is not None
        return source.collection_method == "rss" and self.fulltext.min_feed_body_chars is not None


@dataclass(frozen=True, slots=True)
class CollectionConfig:
    registry: SourceRegistry
    database: Path
    http: HttpSettings = HttpSettings()
    retry: RetrySettings = RetrySettings()
    max_items_per_source: int = 500
    max_fulltext_per_source: int = 20
    sources: dict[str, SourceSettings] = field(default_factory=dict)
    stories: StoryRules | None = None
    fixture_site: Path | None = None

    def settings_for(self, source: Source) -> SourceSettings:
        return self.sources.get(source.source_id, SourceSettings())

    def access_for(self, source: Source) -> SourceAccess:
        settings = self.settings_for(source)
        hosts = {host.lower() for host in settings.allowed_hosts}
        urls = [source.url, source.feed_url]
        if settings.listing:
            urls.extend(settings.listing.urls)
        for url in filter(None, urls):
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            default = {"http": 80, "https": 443}.get(parts.scheme)
            hosts.add(host if parts.port in (None, default) else f"{host}:{parts.port}")
        return SourceAccess(source, frozenset(hosts), settings.min_interval_seconds)


def load_collection_config(path: str | Path) -> CollectionConfig:
    """Read and validate a config file. Relative paths start at the file's folder."""

    config_path = Path(path).resolve()
    try:
        document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise CollectionConfigError(f"Cannot read collection config: {exc}") from exc
    except yaml.YAMLError as exc:
        raise CollectionConfigError(f"Invalid YAML: {exc}") from exc

    top = _mapping(document, "config")
    _known(top, "config", {
        "sources_file", "database", "http", "retry", "max_items_per_source",
        "max_fulltext_per_source", "sources", "stories", "fixture_site",
    })
    base = config_path.parent
    registry = load_source_registry(base / _text(top, "sources_file", "config"))

    source_settings = {
        str(source_id): _source_settings(value, f"sources.{source_id}")
        for source_id, value in _mapping(top.get("sources") or {}, "sources").items()
    }
    known_ids = {source.source_id for source in registry.sources}
    known_ids |= {issue.source_id for issue in registry.issues if issue.source_id}
    unknown = sorted(set(source_settings) - known_ids)
    if unknown:
        raise CollectionConfigError(f"Settings for unregistered source(s): {', '.join(unknown)}")

    fixture_site = None
    if top.get("fixture_site") is not None:
        fixture_site = base / _text(top, "fixture_site", "config")
        if not fixture_site.is_dir():
            raise CollectionConfigError(f"fixture_site is not a folder: {fixture_site}")

    return CollectionConfig(
        registry=registry,
        database=base / _text(top, "database", "config"),
        http=_http(top.get("http") or {}),
        retry=_retry(top.get("retry") or {}),
        max_items_per_source=_number(top, "max_items_per_source", "config", 500, int, 1),
        max_fulltext_per_source=_number(top, "max_fulltext_per_source", "config", 20, int, 1),
        sources=source_settings,
        stories=_stories(top["stories"]) if top.get("stories") is not None else None,
        fixture_site=fixture_site,
    )


def _http(value: Any) -> HttpSettings:
    data, defaults = _mapping(value, "http"), HttpSettings()
    _known(data, "http", set(HttpSettings.__slots__))
    agent = data.get("user_agent", defaults.user_agent)
    if not isinstance(agent, str) or not re.fullmatch(r"[A-Za-z0-9_-]+(/[\x20-\x7e]+)?", agent):
        raise CollectionConfigError("http.user_agent must look like 'product-name/1.0 (...)'.")
    return HttpSettings(
        user_agent=agent,
        timeout_seconds=_number(data, "timeout_seconds", "http", defaults.timeout_seconds, float, 0.1),
        total_timeout_seconds=_number(
            data, "total_timeout_seconds", "http", defaults.total_timeout_seconds, float, 0.1),
        max_response_bytes=_number(
            data, "max_response_bytes", "http", defaults.max_response_bytes, int, 1),
        max_redirects=_number(data, "max_redirects", "http", defaults.max_redirects, int, 0, 10),
        min_interval_seconds=_number(
            data, "min_interval_seconds", "http", defaults.min_interval_seconds, float, 0),
        max_crawl_delay_seconds=_number(
            data, "max_crawl_delay_seconds", "http", defaults.max_crawl_delay_seconds, float, 0),
    )


def _retry(value: Any) -> RetrySettings:
    data, defaults = _mapping(value, "retry"), RetrySettings()
    _known(data, "retry", set(RetrySettings.__slots__))
    return RetrySettings(
        max_attempts=_number(data, "max_attempts", "retry", defaults.max_attempts, int, 1, 10),
        backoff_seconds=_number(data, "backoff_seconds", "retry", defaults.backoff_seconds, float, 0),
        max_backoff_seconds=_number(
            data, "max_backoff_seconds", "retry", defaults.max_backoff_seconds, float, 0, 600),
        fulltext_max_cycles=_number(
            data, "fulltext_max_cycles", "retry", defaults.fulltext_max_cycles, int, 1, 100),
    )


def _source_settings(value: Any, where: str) -> SourceSettings:
    data = _mapping(value, where)
    _known(data, where, {
        "allowed_hosts", "min_interval_seconds", "naive_utc_offset", "fulltext", "listing",
    })
    hosts = data.get("allowed_hosts") or []
    if not isinstance(hosts, list) or any(
        not isinstance(host, str) or not re.fullmatch(r"[^\s/*@:]+(:\d{1,5})?", host) for host in hosts
    ):
        raise CollectionConfigError(f"{where}.allowed_hosts must list exact host names.")
    offset = data.get("naive_utc_offset")
    try:
        naive_offset = parse_utc_offset(offset) if offset is not None else None
    except (ValueError, TypeError) as exc:
        raise CollectionConfigError(f"{where}.naive_utc_offset must look like '+09:00'.") from exc
    return SourceSettings(
        allowed_hosts=tuple(hosts),
        min_interval_seconds=_number(data, "min_interval_seconds", where, 0.0, float, 0),
        naive_offset=naive_offset,
        fulltext=_fulltext(data.get("fulltext") or {}, f"{where}.fulltext"),
        listing=_listing(data["listing"], f"{where}.listing") if data.get("listing") else None,
    )


def _fulltext(value: Any, where: str) -> FullTextRules:
    data = _mapping(value, where)
    _known(data, where, set(FullTextRules.__slots__))
    return FullTextRules(
        allowed=_flag(data, "allowed", where, False),
        min_feed_body_chars=(
            _number(data, "min_feed_body_chars", where, None, int, 1)
            if data.get("min_feed_body_chars") is not None else None
        ),
        min_page_body_chars=_number(data, "min_page_body_chars", where, 1, int, 1),
        container=_selector(data, "container", where),
        exclude=_selector(data, "exclude", where),
    )


def _listing(value: Any, where: str) -> ListingRules:
    data = _mapping(value, where)
    _known(data, where, set(ListingRules.__slots__))
    urls = data.get("urls")
    if not isinstance(urls, list) or not urls or any(
        not isinstance(url, str) or not re.match(r"https?://[^\s/@]+(/|$)", url) for url in urls
    ):
        raise CollectionConfigError(f"{where}.urls must list absolute HTTP(S) URLs.")
    item = _selector(data, "item", where)
    if item is None:
        raise CollectionConfigError(f"{where}.item is required.")
    pattern = data.get("link_pattern")
    if pattern is not None:
        try:
            re.compile(pattern)
        except (re.error, TypeError) as exc:
            raise CollectionConfigError(f"{where}.link_pattern is not a valid pattern.") from exc
    max_pages = _number(data, "max_pages", where, len(urls), int, 1, 50)
    if max_pages < len(urls):
        raise CollectionConfigError(f"{where}.max_pages is smaller than the number of urls.")
    published_format = data.get("published_format")
    if published_format is not None and not isinstance(published_format, str):
        raise CollectionConfigError(f"{where}.published_format must be a string.")
    return ListingRules(
        urls=tuple(urls), item=item, link=_selector(data, "link", where) or "a",
        title=_selector(data, "title", where), published=_selector(data, "published", where),
        published_format=published_format, link_pattern=pattern,
        next_page=_selector(data, "next_page", where), max_pages=max_pages,
    )


def _stories(value: Any) -> StoryRules:
    data = _mapping(value, "stories")
    _known(data, "stories", set(StoryRules.__slots__))
    try:
        return StoryRules(**data)
    except (TypeError, ValueError) as exc:
        raise CollectionConfigError(f"stories: {exc}") from exc


# -- value checks ------------------------------------------------------------


def _mapping(value: Any, where: str) -> dict:
    if not isinstance(value, dict):
        raise CollectionConfigError(f"{where} must be a mapping.")
    return value


def _known(data: dict, where: str, allowed: set[str]) -> None:
    unknown = sorted(str(key) for key in set(data) - allowed)
    if unknown:
        raise CollectionConfigError(f"{where}: unsupported key(s): {', '.join(unknown)}")


def _text(data: dict, key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CollectionConfigError(f"{where}.{key} must be a non-empty string.")
    return value.strip()


def _flag(data: dict, key: str, where: str, default: bool) -> bool:
    value = data.get(key, default)
    if type(value) is not bool:
        raise CollectionConfigError(f"{where}.{key} must be true or false.")
    return value


def _number(
    data: dict, key: str, where: str, default: Any, kind: type,
    minimum: float, maximum: float = float("inf"),
) -> Any:
    value = data.get(key, default)
    allowed = (int, float) if kind is float else (int,)
    if type(value) not in allowed or not minimum <= value <= maximum or value == float("inf"):
        limit = f" and at most {maximum:g}" if maximum != float("inf") else ""
        raise CollectionConfigError(f"{where}.{key} must be a number of at least {minimum:g}{limit}.")
    return kind(value)


def _selector(data: dict, key: str, where: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    try:
        parse_selector(value)
    except (ValueError, AttributeError) as exc:
        raise CollectionConfigError(f"{where}.{key} is not a supported selector.") from exc
    return value
