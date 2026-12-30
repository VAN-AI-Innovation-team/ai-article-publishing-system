"""Run one collection cycle: discover, store, fetch full text, suggest stories.

Each source is handled on its own. Its items and its checkpoint are committed
together, so a crash either keeps both or leaves the source due again. Pages
that still need fetching are stored as pending and picked up by the next cycle.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TypeVar
import logging
import time

from ..processing.normalization import normalize_feed_item
from ..processing.story_candidates import (
    FollowUpSuggestion, StoryItem, StoryRules, arrange_groups, follow_up_match, group_match,
    missing_reason, suggest_follow_ups,
)
from ..sources.registry import Source
from .config import CollectionConfig
from .dates import parse_published
from .errors import CollectionError, ErrorKind
from .feeds import FeedCollectionError, FeedErrorKind, FeedItem, collect_rss_feeds
from .fixture_server import serve_fixtures
from .fulltext import extract_article
from .http_client import RSS_ACCEPT, SafeHttpClient, SourceAccess
from .listing import collect_listing
from .storage import CollectionStore, ItemCounts, cycle_lock

logger = logging.getLogger(__name__)
T = TypeVar("T")

_FEED_KINDS = {
    FeedErrorKind.NETWORK: ErrorKind.CONNECTION,
    FeedErrorKind.INVALID_FORMAT: ErrorKind.INVALID_FORMAT,
    FeedErrorKind.UNSUPPORTED_METHOD: ErrorKind.UNSUPPORTED_METHOD,
    FeedErrorKind.INVALID_URL: ErrorKind.INVALID_CONFIG,
    FeedErrorKind.INTERNAL: ErrorKind.INTERNAL,
}


@dataclass(frozen=True, slots=True)
class SourceOutcome:
    source_id: str
    status: str  # "ok", "partial" or "failed"
    attempts: int
    counts: ItemCounts
    error: CollectionError | None = None


@dataclass(slots=True)
class CycleReport:
    run_id: int
    outcomes: list[SourceOutcome] = field(default_factory=list)
    not_due: list[str] = field(default_factory=list)
    skipped: dict[str, list[str]] = field(default_factory=dict)  # source ID -> reasons
    fulltext_collected: int = 0
    fulltext_failed: int = 0
    grouped_items: int = 0
    follow_ups: int = 0

    @property
    def failed_sources(self) -> list[str]:
        return [outcome.source_id for outcome in self.outcomes if outcome.status == "failed"]


def ineligible_reasons(source: Source) -> list[str]:
    """Explain why a registered source is not collected. Empty when it is."""

    if source.eligible_for_collection:
        return []
    reasons = []
    if not source.active:
        reasons.append("inactive")
    if not source.approved:
        reasons.append("not_approved")
    if not source.usage_terms_confirmed:
        reasons.append("usage_terms_unconfirmed")
    return reasons or ["incomplete_settings"]


def run_cycle(
    config: CollectionConfig,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    sleep: Callable[[float], None] = time.sleep,
    client: SafeHttpClient | None = None,
) -> CycleReport:
    """Collect every due source once. Raises ``AlreadyRunningError`` when busy."""

    if client is not None or config.fixture_site is None:
        site = nullcontext(None)
    else:
        site = serve_fixtures(config.fixture_site)
    with cycle_lock(config.database), site as hosts, CollectionStore(config.database) as store:
        http = client or SafeHttpClient(config.http, fixture_hosts=hosts, sleep=sleep)
        return _Cycle(config, store, http, clock, sleep).run()


class _Cycle:
    def __init__(
        self, config: CollectionConfig, store: CollectionStore, client: SafeHttpClient,
        clock: Callable[[], datetime], sleep: Callable[[float], None],
    ) -> None:
        self.config, self.store, self.client = config, store, client
        self.clock, self.sleep = clock, sleep
        self.report = CycleReport(run_id=0)

    def run(self) -> CycleReport:
        self.report.run_id = self.store.start_run(self.clock())
        eligible = []
        for source in self.config.registry.sources:
            reasons = ineligible_reasons(source)
            if reasons:
                self.report.skipped[source.source_id] = reasons
            else:
                eligible.append(source)

        for source in self._due(eligible):
            self.report.outcomes.append(self._collect(source))
        for source in eligible:
            self._collect_fulltext(source)
        if self.config.stories is not None:
            self._suggest_stories(self.config.stories)

        self.store.finish_run(
            self.report.run_id, self.clock(),
            "completed_with_failures" if self.report.failed_sources else "completed",
        )
        return self.report

    def _due(self, sources: list[Source]) -> list[Source]:
        now = self.clock()
        due: list[tuple[int, datetime, str, Source]] = []
        for source in sources:
            next_check = self.store.next_check_at(source)
            if next_check is not None and next_check > now:
                self.report.not_due.append(source.source_id)
                continue
            oldest = next_check or datetime.min.replace(tzinfo=timezone.utc)
            due.append((source.priority or 9, oldest, source.source_id, source))
        return [entry[-1] for entry in sorted(due, key=lambda entry: entry[:3])]

    # -- discovery --------------------------------------------------------

    def _collect(self, source: Source) -> SourceOutcome:
        started = self.clock()
        attempts = _Attempts()
        counts = ItemCounts()
        warning: CollectionError | None = None
        try:
            items, warning = self._discover(source, attempts)
            with self.store.transaction():
                counts, invalid_message = self._save(source, items)
                status = "partial" if warning else "ok"
                self.store.finish_source(
                    self.report.run_id, source.source_id, started=started, now=self.clock(),
                    status=status, attempts=attempts.count, counts=counts, error=warning,
                )
            if invalid_message:
                self.store.log_error(
                    self.report.run_id, source.source_id, "normalize",
                    CollectionError(ErrorKind.INVALID_ITEM, invalid_message), now=self.clock(),
                )
            return SourceOutcome(source.source_id, status, attempts.count, counts, warning)
        except CollectionError as exc:
            error = exc
        except Exception:  # noqa: BLE001 - one source must not stop the others
            logger.exception("Unexpected error while collecting source %s", source.source_id)
            error = CollectionError(ErrorKind.INTERNAL, "Unexpected error; see the process log.")
        if not attempts.logged(error):
            self.store.log_error(
                self.report.run_id, source.source_id, "discover", error, now=self.clock(),
                url=source.feed_url,
            )
        counts = ItemCounts()
        with self.store.transaction():
            self.store.finish_source(
                self.report.run_id, source.source_id, started=started, now=self.clock(),
                status="failed", attempts=attempts.count, counts=counts, error=error,
            )
        return SourceOutcome(source.source_id, "failed", attempts.count, counts, error)

    def _discover(
        self, source: Source, attempts: _Attempts
    ) -> tuple[tuple[FeedItem, ...], CollectionError | None]:
        access = self.config.access_for(source)
        settings = self.config.settings_for(source)
        if source.collection_method == "listing":
            if settings.listing is None:
                raise CollectionError(
                    ErrorKind.INVALID_CONFIG, "No listing rules are configured for this source."
                )
            result = collect_listing(
                access, settings.listing,
                lambda url: self._request(attempts, source, "listing", url, lambda: self.client.get(access, url)),
                naive_offset=settings.naive_offset, max_items=self.config.max_items_per_source,
            )
            if result.warning and not attempts.logged(result.warning):
                self.store.log_error(
                    self.report.run_id, source.source_id, "listing", result.warning, now=self.clock()
                )
            return result.items, result.warning
        return self._discover_feed(source, access, attempts), None

    def _discover_feed(
        self, source: Source, access: SourceAccess, attempts: _Attempts
    ) -> tuple[FeedItem, ...]:
        """Use the existing RSS collector with the guarded client as its transport."""

        failure: list[CollectionError] = []

        def fetch(url: str) -> bytes:
            try:
                return self._request(
                    attempts, source, "feed", url,
                    lambda: self.client.get(access, url, accept=RSS_ACCEPT),
                ).body
            except CollectionError as exc:
                failure.append(exc)  # keeps the detail that FeedErrorKind cannot hold
                raise FeedCollectionError(FeedErrorKind.NETWORK, exc.message) from exc

        results = collect_rss_feeds(
            [source], fetch=fetch, max_items_per_feed=self.config.max_items_per_source
        )
        if not results:
            raise CollectionError(ErrorKind.NOT_ELIGIBLE, "Source is not eligible for collection.")
        result = results[0]
        if failure:
            raise failure[0]
        if result.failure is not None:
            raise CollectionError(_FEED_KINDS[result.failure.kind], result.failure.message)
        return result.items

    def _save(self, source: Source, items: tuple[FeedItem, ...]) -> tuple[ItemCounts, str]:
        settings = self.config.settings_for(source)
        counts = ItemCounts()
        first_error = ""
        fetch_page = settings.can_fetch_page(source)
        for raw in items:
            result = normalize_feed_item(raw, require_title=not fetch_page)
            if result.item is None:
                counts.invalid += 1
                first_error = first_error or " ".join(result.errors)
                continue
            item = result.item
            body_is_full = settings.fulltext.sufficient_feed_body(item.body, item.summary)
            if not item.title and body_is_full:
                # Do not make an extra request solely for a missing headline.
                counts.invalid += 1
                first_error = first_error or "Missing required field: title."
                continue
            outcome = self.store.save_item(
                self.report.run_id, source, item,
                published=parse_published(item.published_at, naive_offset=settings.naive_offset),
                body_is_full=body_is_full, fetch_page=fetch_page, now=self.clock(),
                feed_rules=settings.fulltext,
            )
            setattr(counts, outcome, getattr(counts, outcome) + 1)
        message = f"{counts.invalid} item(s) were not stored. First reason: {first_error}"
        return counts, message if counts.invalid else ""

    # -- full text --------------------------------------------------------

    def _collect_fulltext(self, source: Source) -> None:
        settings = self.config.settings_for(source)
        if not settings.can_fetch_page(source):
            return
        state = self.store.source_state(source.source_id)
        if state and state["not_before"] and datetime.fromisoformat(state["not_before"]) > self.clock():
            return
        access = self.config.access_for(source)
        rows = self.store.pending_fulltext(
            source.source_id, self.clock(), self.config.max_fulltext_per_source
        )
        for row in rows:
            attempts = _Attempts()
            url = row["original_url"]
            # Eligibility may have changed since a retry or interrupted cycle.
            if row["body_origin"] == "feed" and settings.fulltext.sufficient_feed_body(
                row["body"], row["summary"]
            ):
                self.store.accept_feed_body(row["item_id"])
                continue
            try:
                if source.collection_method == "listing" and (
                    not settings.listing or not settings.listing.accepts_article(access, url)
                ):
                    raise CollectionError(ErrorKind.NOT_ELIGIBLE, "Link no longer matches listing rules.")
                response = self._request(
                    attempts, source, "fulltext", url, lambda: self.client.get(access, url),
                    item_id=row["item_id"],
                )
                page = extract_article(
                    response, settings.fulltext, summary=row["summary"],
                    partial_body=row["body"] if row["body_origin"] == "feed" else "",
                )
                if not row["title"] and not page.title:
                    raise CollectionError(ErrorKind.EXTRACTION_FAILED, "Missing article headline.")
                self.store.save_fulltext(
                    row["item_id"], page.body, title=page.title,
                    published=parse_published(page.published, naive_offset=settings.naive_offset),
                    published_raw=page.published, author=page.author, now=self.clock(),
                )
                self.report.fulltext_collected += 1
                continue
            except CollectionError as exc:
                error = exc
            except Exception:  # noqa: BLE001 - one article must not stop the others
                logger.exception("Unexpected error while reading item %s", row["item_id"])
                error = CollectionError(ErrorKind.INTERNAL, "Unexpected error; see the process log.")
            if not attempts.logged(error):
                self.store.log_error(
                    self.report.run_id, source.source_id, "fulltext", error, now=self.clock(),
                    url=url, item_id=row["item_id"],
                )
            retry_at = None
            if error.transient and row["fulltext_cycles"] + 1 < self.config.retry.fulltext_max_cycles:
                retry_at = self.clock() + timedelta(
                    seconds=max(source.poll_interval_seconds or 0, error.retry_after or 0)
                )
            self.store.fail_fulltext(row["item_id"], error, retry_at=retry_at, now=self.clock())
            self.report.fulltext_failed += 1
            if error.kind in {ErrorKind.RATE_LIMITED, ErrorKind.ROBOTS_UNAVAILABLE}:
                # The site asked us to stop, or we cannot tell what it permits.
                if error.retry_after:
                    self.store.postpone_source(
                        source.source_id, self.clock() + timedelta(seconds=error.retry_after)
                    )
                return

    # -- retries ----------------------------------------------------------

    def _request(
        self, attempts: _Attempts, source: Source, stage: str, url: str, call: Callable[[], T],
        *, item_id: str | None = None,
    ) -> T:
        """Try a request up to ``max_attempts`` times and log every failure."""

        retry = self.config.retry
        for attempt in range(1, retry.max_attempts + 1):
            attempts.count += 1
            try:
                return call()
            except CollectionError as exc:
                wait = min(retry.backoff_seconds * 2 ** (attempt - 1), retry.max_backoff_seconds)
                if exc.retry_after is not None:
                    wait = max(wait, exc.retry_after)
                will_retry = (
                    exc.transient
                    and attempt < retry.max_attempts
                    and wait <= retry.max_backoff_seconds
                )
                self.store.log_error(
                    self.report.run_id, source.source_id, stage, exc, now=self.clock(),
                    attempt=attempt, will_retry=will_retry, url=url, item_id=item_id,
                )
                attempts.last_logged = exc
                if not will_retry:
                    raise
                self.sleep(wait)
        raise AssertionError("unreachable: max_attempts is at least 1")

    # -- story candidates -------------------------------------------------

    def _suggest_stories(self, rules: StoryRules) -> None:
        """Check new and changed items, and everything their arrival or change can affect."""

        waiting = self.store.items_awaiting_story_check()
        if not waiting:
            return
        now = self.clock()
        with self.store.transaction():
            related = self._related_items(waiting, rules)
            moved, self.report.grouped_items = self.store.save_groups(
                related, arrange_groups(related.values(), rules), now
            )
            reach = timedelta(days=rules.follow_up_max_days)
            recheck: dict[str, StoryItem] = {}
            for item_id in {item.item_id for item in waiting} | moved:
                item = recheck[item_id] = related[item_id]
                for later in self.store.items_following(item_id):
                    recheck[later.item_id] = later
                if item.published_at is not None:
                    for later, _ in self.store.story_neighbours(
                        item.published_at, before=timedelta(0), after=reach
                    ):
                        if follow_up_match(later, item, rules):
                            recheck[later.item_id] = later
            for item in recheck.values():
                found: tuple[FollowUpSuggestion, ...] = ()
                if item.published_at is not None:
                    found = suggest_follow_ups(
                        item,
                        self.store.story_neighbours(
                            item.published_at, before=reach, after=timedelta(0)),
                        rules, own_group_id=self.store.group_of(item.item_id),
                    )
                self.report.follow_ups += self.store.save_follow_ups(item.item_id, found, now)
            for item in waiting:
                self.store.finish_story_check(item.item_id, missing_reason(item, rules), now)

    def _related_items(self, items: list[StoryItem], rules: StoryRules) -> dict[str, StoryItem]:
        """The items plus all that are connected to them by a match or a current group."""

        # A minute more than the window, because matches use rounded hours.
        reach = timedelta(hours=rules.group_window_hours, minutes=1)
        related: dict[str, StoryItem] = {}
        queue = list(items)
        while queue:
            item = queue.pop()
            if item.item_id in related:
                continue
            related[item.item_id] = item
            group_id = self.store.group_of(item.item_id)
            if group_id is not None:
                queue += self.store.group_members(group_id)
            if item.published_at is not None:
                queue += [
                    other for other, _ in self.store.story_neighbours(
                        item.published_at, before=reach, after=reach)
                    if other.item_id not in related and group_match(item, other, rules)
                ]
        return related


@dataclass(slots=True)
class _Attempts:
    """Counts requests and remembers which error is already in the log."""

    count: int = 0
    last_logged: CollectionError | None = None

    def logged(self, error: CollectionError) -> bool:
        return error is self.last_logged
