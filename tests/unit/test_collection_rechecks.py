"""Offline discovery and article checks across collection cycles (#31, #32)."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock

import pytest

from van_article_publishing_system.collection.config import (
    CollectionConfig, RetrySettings, SourceSettings,
)
from van_article_publishing_system.collection.dates import parse_published
from van_article_publishing_system.collection.errors import CollectionError, ErrorKind
from van_article_publishing_system.collection.fulltext import FullTextRules, extract_article
from van_article_publishing_system.collection.http_client import HttpResponse
from van_article_publishing_system.collection.listing import ListingRules, collect_listing
from van_article_publishing_system.collection.pipeline import run_cycle
from van_article_publishing_system.collection.storage import CollectionStore
from van_article_publishing_system.sources.registry import SourceRegistry

from test_collection_http import make_source
from test_collection_pipeline import entry, feed

HOST = "http://site.test"
FEED = HOST + "/feed.xml"
URL = HOST + "/news/1"
START = datetime(2026, 12, 22, tzinfo=timezone.utc)
RULES = FullTextRules(allowed=True, min_feed_body_chars=5)  # fixture only
ARTICLE = """<script type="application/ld+json">{"@type":"NewsArticle",
    "headline":"원문 제목","author":"기자","datePublished":"2026-12-20T10:30:00Z"}</script>
    <article><p>원문 본문</p></article>"""


def response(html, url=URL):
    return HttpResponse(url, html.encode(), "text/html", "utf-8")


def rss(*entries):
    return HttpResponse(FEED, feed(*entries)[2], "application/rss+xml", "utf-8")


def config(tmp_path, rules=RULES):
    return CollectionConfig(
        SourceRegistry((make_source(),), ()), tmp_path / "items.db",
        sources={"s1": SourceSettings(fulltext=rules)}, retry=RetrySettings(max_attempts=1),
    )


def cycle(cfg, routes, requests, seconds=0):
    def get(access, url, **kwargs):
        requests.append(url)
        result = routes[url]
        if isinstance(result, CollectionError):
            raise result
        return result

    return run_cycle(cfg, client=Mock(get=get), clock=lambda: START + timedelta(seconds=seconds))


@pytest.mark.parametrize("parent", ["hidden", 'style="display:none"', 'class="omit"'])
def test_named_container_cannot_override_hidden_or_excluded_parent(parent):
    html = f'<div {parent}><div itemprop="articleBody" class="ad-enabled">제외</div></div>'
    with pytest.raises(CollectionError) as caught:
        extract_article(response(html), replace(RULES, exclude=".omit"))
    assert caught.value.kind == ErrorKind.EXTRACTION_FAILED


def test_feed_needs_a_confirmed_rule_even_on_rediscovery(tmp_path):
    calls = []
    routes = {FEED: rss(entry(1), entry(2, content="짧음")), URL: response(ARTICLE),
              HOST + "/news/2": response(ARTICLE)}
    unset = config(tmp_path, FullTextRules(allowed=True))
    cycle(unset, routes, calls)
    assert calls == [FEED]
    with CollectionStore(unset.database) as store:
        assert len(store.collected_items()) == 2
        assert not store.collected_items(full_text_only=True)
    report = cycle(config(tmp_path), routes, calls, 300)
    assert report.fulltext_collected == 2
    assert report.outcomes[0].counts.duplicate == 2


def test_recheck_pending_and_sufficient_feed_after_rule_change(tmp_path):
    calls = []
    routes = {FEED: rss(entry(1, content="짧음")), URL: CollectionError(ErrorKind.TIMEOUT, "late")}
    cfg = config(tmp_path)
    cycle(cfg, routes, calls)
    cycle(config(tmp_path, FullTextRules(allowed=True)), routes, calls, 300)
    sufficient = config(tmp_path, replace(RULES, min_feed_body_chars=len("짧음")))
    cycle(sufficient, routes, calls, 600)
    assert calls == [FEED, URL, FEED, FEED]
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items(full_text_only=True)
        assert item.body_origin == "feed"
        assert store.item(item.item_id)["fulltext_error"] is None
    routes[URL] = response(ARTICLE)
    assert cycle(cfg, routes, calls, 900).fulltext_collected == 1


def test_summary_or_partial_body_repeated_is_not_full_text(tmp_path):
    cfg = config(tmp_path)
    routes = {FEED: rss(entry(1, content="요약 1").replace("요약 1", "긴 요약 내용"),
                        entry(2, content="일부")),
              URL: response(ARTICLE), HOST + "/news/2": response("<article>일부</article>")}
    report = cycle(cfg, routes, [])
    assert (report.fulltext_collected, report.fulltext_failed) == (1, 1)
    with CollectionStore(cfg.database) as store:
        first, second = store.collected_items()
        assert (first.body_origin, first.summary) == ("page", "긴 요약 내용")
        assert not second.full_text_collected and second.body_text == "일부"
        assert store.item(second.item_id)["fulltext_error"] == "extraction_failed"


def test_missing_title_only_enters_handoff_after_verified_page_title(tmp_path):
    calls = []
    cfg = config(tmp_path)
    incomplete = f"<item><link>{URL}</link><description>요약</description></item>"
    other = incomplete.replace("/1", "/2")
    routes = {FEED: rss(incomplete, other), URL: response(ARTICLE),
              HOST + "/news/2": response("<article>본문만</article>")}
    report = cycle(cfg, routes, calls)
    assert (report.fulltext_collected, report.fulltext_failed) == (1, 1)
    cycle(cfg, routes, calls, 300)
    assert calls.count(URL) == 1
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items()
        assert (item.source_id, item.original_url, item.summary) == ("s1", URL, "요약")
        assert (item.title, item.body_text, item.author) == ("원문 제목", "원문 본문", "기자")
        assert item.published_at == "2026-12-20T10:30:00+00:00"
        assert json.loads(store.item(item.item_id)["filled_from_page"]) == ["author", "published_at", "title"]
    routes[FEED] = rss(entry(1, content="새로운 전체 본문").replace("<guid>", "<author>RSS</author><guid>"))
    cycle(cfg, routes, calls, 600)
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items()
        assert (item.title, item.author, item.body_origin) == ("기사 1", "RSS", "feed")
        assert json.loads(store.item(item.item_id)["filled_from_page"]) == []
        assert store.revisions(item.item_id)[-1]["body"] == "원문 본문"


def test_changed_article_does_not_reuse_old_page_as_new_full_text(tmp_path):
    cfg = config(tmp_path)
    routes = {FEED: rss(entry(1)), URL: response(ARTICLE)}
    cycle(cfg, routes, [])
    routes.update({FEED: rss(entry(1, title="정정", content="일부")), URL: response("<nav>메뉴</nav>")})
    cycle(cfg, routes, [], 300)
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items()
        assert (item.title, item.body_text, item.full_text_collected) == ("정정", "일부", False)
        assert store.revisions(item.item_id)[-1]["body"] == "원문 본문"


def test_changed_excerpt_refreshes_page_but_unchanged_excerpt_does_not(tmp_path):
    cfg = config(tmp_path)
    routes = {FEED: rss(entry(1, content="이전")), URL: response(ARTICLE)}
    calls = []
    cycle(cfg, routes, calls)
    routes[FEED] = rss(entry(1, content="정정"))
    routes[URL] = response("<article>수정한 전문</article>")
    cycle(cfg, routes, calls, 300)
    cycle(cfg, routes, calls, 600)
    assert calls.count(URL) == 2
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items()
        assert item.body_text == "수정한 전문"
        assert store.duplicates()[0]["duplicate_count"] == 2


def test_visible_article_heading_and_marked_publication_time_fill_gaps(tmp_path):
    cfg = config(tmp_path)
    html = """<article><header><h1>현장 소식</h1>
        <time itemprop="datePublished" datetime="2026-12-21T10:30:00+09:00">월요일</time>
        </header><p>확인한 본문</p></article>"""
    routes = {FEED: rss(f"<item><link>{URL}</link></item>"), URL: response(html)}
    cycle(cfg, routes, [])
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items()
        assert (item.title, item.body_text) == ("현장 소식", "확인한 본문")
        assert item.published_at == "2026-12-21T10:30:00+09:00"


def test_timeout_and_changed_markup_keep_feed_and_allow_next_article(tmp_path):
    cfg = config(tmp_path)
    routes = {FEED: rss(entry(1), entry(2), entry(3, content="짧음")),
              HOST + "/news/3": CollectionError(ErrorKind.TIMEOUT, "late"),
              HOST + "/news/2": response("<div>다른 구조</div>"), URL: response(ARTICLE)}
    report = cycle(cfg, routes, [])
    assert (report.fulltext_failed, report.fulltext_collected) == (2, 1)
    with CollectionStore(cfg.database) as store:
        one, two, three = store.collected_items()
        assert one.title == "기사 1" and one.published_at == "2026-12-21T01:00:00+00:00"
        assert store.item(two.item_id)["fulltext_error"] == "extraction_failed"
        assert store.item(three.item_id)["fulltext_error"] == "timeout"
        assert (three.summary, three.body_text, three.full_text_collected) == ("요약 3", "짧음", False)


def test_pending_request_checks_updated_minimum_even_if_feed_is_down(tmp_path):
    routes = {FEED: rss(entry(1, content="짧음")), URL: CollectionError(ErrorKind.TIMEOUT, "late")}
    calls = []
    cycle(config(tmp_path), routes, calls)
    routes[FEED] = CollectionError(ErrorKind.TIMEOUT, "late")
    cfg = config(tmp_path, replace(RULES, min_feed_body_chars=len("짧음")))
    cycle(cfg, routes, calls, 300)
    assert calls == [FEED, URL, FEED]
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items(full_text_only=True)
        assert item.body_origin == "feed"


def test_unchanged_article_keeps_prior_sufficient_feed_body_when_feed_drops_it(tmp_path):
    cfg = config(tmp_path)
    calls = []
    cycle(cfg, {FEED: rss(entry(1, content="충분한 전문"))}, calls)
    cycle(cfg, {FEED: rss(entry(1))}, calls, 300)
    assert calls == [FEED, FEED]
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items(full_text_only=True)
        assert item.body_text == "충분한 전문"


def test_listing_time_only_does_not_create_a_date():
    assert parse_published("14:00", naive_offset=timezone.utc, date_format="%H:%M") is None


def listing_config(tmp_path, *sources):
    return CollectionConfig(
        SourceRegistry(sources, ()), tmp_path / "items.db", retry=RetrySettings(max_attempts=1),
        sources={s.source_id: SourceSettings(
            listing=ListingRules(urls=(HOST + "/" + s.source_id,), item="li", published="time",
                                 link_pattern=r"/news/\d+$", next_page=".next", max_pages=2),
            fulltext=FullTextRules(allowed=True),
        ) for s in sources},
    )


def listing(name, **values):
    return make_source(name, collection_method="listing", feed_url=None, **values)


@pytest.mark.parametrize("flags", [dict(active=False), dict(approved=False), dict(usage_terms_confirmed=False)])
def test_listing_checks_approval_before_calling_even_a_custom_fetcher(tmp_path, flags):
    source = listing("list", **flags)
    cfg = listing_config(tmp_path, source)
    fetch = Mock(return_value=response('<li><a href="/news/1">기사</a></li>'))
    with pytest.raises(CollectionError) as caught:
        collect_listing(cfg.access_for(source), cfg.sources["list"].listing, fetch)
    assert caught.value.kind == ErrorKind.NOT_ELIGIBLE
    fetch.assert_not_called()


def test_listing_failures_and_changed_dates_are_isolated_and_recorded(tmp_path):
    cfg = listing_config(tmp_path, listing("a"), listing("b"), listing("c"),
                         listing("d"), listing("off", approved=False))
    html = """<li><a href="/news/1">기사</a><time datetime="2026-12-21"></time></li>
        <li><a href="/menu">메뉴</a></li><li><a href="http://other.test/news/9">외부</a></li>
        <a class="next" href="http://other.test/more">다음</a>"""
    routes = {HOST + "/a": response("<div>개편</div>"),
              HOST + "/b": CollectionError(ErrorKind.TIMEOUT, "late"),
              HOST + "/c": CollectionError(ErrorKind.ACCESS_DENIED, "denied"),
              HOST + "/d": response(html), URL: response("<article>본문</article>")}
    calls = []
    report = cycle(cfg, routes, calls)
    assert report.failed_sources == ["a", "b", "c"]
    assert calls == [HOST + "/" + s for s in "abcd"] + [URL]
    with CollectionStore(cfg.database) as store:
        assert {e["error_type"] for e in store.errors()} == {"structure_changed", "timeout", "access_denied"}
        item, = store.collected_items()
        assert (item.source_id, item.original_url, item.published_at, item.published_raw) == (
            "d", URL, None, "2026-12-21")
    cycle(cfg, routes, calls, 300)
    routes[HOST + "/d"] = response(html.replace("2026-12-21", "2026-12-22"))
    cycle(cfg, routes, calls, 600)
    assert calls.count(URL) == 1
    with CollectionStore(cfg.database) as store:
        item, = store.collected_items()
        assert item.published_raw == "2026-12-22"
        assert store.duplicates()[0]["duplicate_count"] == 2


def test_changed_listing_rule_blocks_old_pending_link(tmp_path):
    cfg = listing_config(tmp_path, listing("list"))
    calls = []
    routes = {HOST + "/list": response('<li><a href="/news/1">기사</a></li>'),
              URL: CollectionError(ErrorKind.TIMEOUT, "late")}
    cycle(cfg, routes, calls)
    settings = cfg.sources["list"]
    cfg.sources["list"] = replace(settings, listing=replace(settings.listing, link_pattern="/press/"))
    cycle(cfg, routes, calls, 300)
    assert calls == [HOST + "/list", URL, HOST + "/list"]


def test_listing_withdrawn_approval_blocks_discovery_and_pending_requests(tmp_path):
    cfg = listing_config(tmp_path, listing("list"))
    calls = []
    routes = {HOST + "/list": response('<li><a href="/news/1">기사</a></li>'),
              URL: CollectionError(ErrorKind.TIMEOUT, "late")}
    cycle(cfg, routes, calls)
    report = cycle(listing_config(tmp_path, listing("list", approved=False)), routes, calls, 300)
    assert report.skipped == {"list": ["not_approved"]}
    assert calls == [HOST + "/list", URL]
