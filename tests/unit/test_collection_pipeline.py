"""Collection cycles: schedule, resume, duplicates, isolation, retries and hand-off."""

from __future__ import annotations

import contextlib
import io
import json
import socket
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import yaml

from van_article_publishing_system.collection import pipeline
from van_article_publishing_system.collection.__main__ import main
from van_article_publishing_system.collection.config import (
    CollectionConfig, CollectionConfigError, RetrySettings, SourceSettings, load_collection_config,
)
from van_article_publishing_system.collection.fulltext import FullTextRules
from van_article_publishing_system.collection.handoff import CollectedItem
from van_article_publishing_system.collection.http_client import HttpSettings, SafeHttpClient
from van_article_publishing_system.collection.listing import ListingRules
from van_article_publishing_system.collection.storage import (
    AlreadyRunningError, CollectionStore, canonical_url, cycle_lock,
)
from van_article_publishing_system.sources.registry import SourceRegistry

from test_collection_http import SiteServer, make_source

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "collection" / "collection.yaml"


def feed(*items: str) -> tuple[int, dict, bytes]:
    body = ('<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>'
            + "".join(items) + "</channel></rss>")
    return 200, {"Content-Type": "application/rss+xml"}, body.encode()


def entry(number: int, *, title: str | None = None, guid: bool = True, content: str = "",
          link: str | None = None) -> str:
    return (
        f"<item><title>{title or f'기사 {number}'}</title>"
        f"<link>{link or f'http://site.test/news/{number}'}</link>"
        + (f"<guid>g{number}</guid>" if guid else "")
        + f"<pubDate>Mon, 21 Dec 2026 0{number}:00:00 GMT</pubDate><description>요약 {number}</description>"
        + (f"<content:encoded>{content}</content:encoded>" if content else "") + "</item>"
    )


def article(text: str) -> tuple[int, dict, bytes]:
    return 200, {"Content-Type": "text/html; charset=utf-8"}, f"<article><p>{text}</p></article>".encode()


class PipelineTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.site = SiteServer()
        self.addCleanup(self.site.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "data" / "items.sqlite3"
        self.now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        self.sleeps: list[float] = []

    def config(self, *sources, settings=None, **values) -> CollectionConfig:  # noqa: ANN001, ANN002, ANN003
        return CollectionConfig(
            registry=SourceRegistry(tuple(sources), ()), database=self.database,
            http=HttpSettings(min_interval_seconds=0, timeout_seconds=2),
            sources=settings or {}, **values)

    def run_cycle(self, config: CollectionConfig, *, later: float = 0):  # noqa: ANN201
        self.now += timedelta(seconds=later)
        client = SafeHttpClient(
            config.http, fixture_hosts={"site.test": self.site.address}, sleep=self.sleeps.append)
        return pipeline.run_cycle(
            config, client=client, clock=lambda: self.now, sleep=self.sleeps.append)

    def store(self) -> CollectionStore:
        store = CollectionStore(self.database)
        self.addCleanup(store.close)
        return store


class ScheduleTests(PipelineTestCase):
    def test_each_source_follows_its_own_interval_across_restarts(self) -> None:
        self.site.routes.update({"/fast": feed(entry(1)), "/slow": feed(entry(2))})
        config = self.config(
            make_source("fast", feed_url="http://site.test/fast", poll_interval_seconds=60),
            make_source("slow", feed_url="http://site.test/slow", poll_interval_seconds=600))
        self.run_cycle(config)
        report = self.run_cycle(config, later=59)
        self.assertEqual((report.outcomes, sorted(report.not_due)), ([], ["fast", "slow"]))
        report = self.run_cycle(config, later=1)
        self.assertEqual([o.source_id for o in report.outcomes], ["fast"])
        self.assertEqual(self.site.paths(), ["/fast", "/slow", "/fast"])
        state = self.store().source_state("fast")
        self.assertEqual(state["last_checked_at"], state["last_success_at"])
        self.assertEqual(datetime.fromisoformat(state["last_checked_at"]), self.now)

    def test_sources_without_every_approval_are_skipped_with_a_reason(self) -> None:
        report = self.run_cycle(self.config(
            make_source("off", active=False), make_source("no", approved=False),
            make_source("terms", usage_terms_confirmed=False), make_source("bare", priority=None)))
        self.assertEqual(report.skipped, {
            "off": ["inactive"], "no": ["not_approved"], "terms": ["usage_terms_unconfirmed"],
            "bare": ["incomplete_settings"]})
        self.assertEqual(self.site.requests, [])

    def test_crash_while_saving_keeps_nothing_and_the_source_stays_due(self) -> None:
        self.site.routes["/feed.xml"] = feed(entry(1), entry(2))
        config = self.config(make_source())
        real = CollectionStore.save_item
        calls = []

        def crash(store, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
            calls.append(1)
            if len(calls) == 2:
                raise KeyboardInterrupt  # the process is stopped halfway
            return real(store, *args, **kwargs)

        with mock.patch.object(CollectionStore, "save_item", crash), self.assertRaises(KeyboardInterrupt):
            self.run_cycle(config)
        self.assertEqual(self.store().collected_items(), ())
        report = self.run_cycle(config)
        self.assertEqual(report.outcomes[0].counts.new, 2)
        self.assertEqual([run["status"] for run in self.store().runs()], ["completed", "interrupted"])

    def test_pending_pages_are_resumed_after_a_crash(self) -> None:
        self.site.routes.update({
            "/feed.xml": feed(entry(1), entry(2)), "/news/1": article("본문 하나"), "/news/2": article("본문 둘")})
        config = self.config(
            make_source(), settings={"s1": SourceSettings(
                fulltext=FullTextRules(allowed=True, min_feed_body_chars=1))})
        real = CollectionStore.save_fulltext
        with mock.patch.object(
            CollectionStore, "save_fulltext", side_effect=[None, KeyboardInterrupt], autospec=False,
        ), self.assertRaises(KeyboardInterrupt):
            self.run_cycle(config)
        self.assertIs(CollectionStore.save_fulltext, real)
        report = self.run_cycle(config, later=1)  # the feed itself is not due yet
        self.assertEqual((report.not_due, report.fulltext_collected), (["s1"], 2))
        self.assertTrue(all(item.full_text_collected for item in self.store().collected_items()))

    def test_only_one_cycle_runs_at_a_time(self) -> None:
        with cycle_lock(self.database), self.assertRaises(AlreadyRunningError):
            self.run_cycle(self.config(make_source()))
        self.run_cycle(self.config())  # released


class DuplicateTests(PipelineTestCase):
    def test_same_items_are_stored_once_and_counted(self) -> None:
        self.site.routes["/feed.xml"] = feed(entry(1), entry(2, guid=False), entry(1))
        config = self.config(make_source())
        first = self.run_cycle(config).outcomes[0].counts
        second = self.run_cycle(config, later=300).outcomes[0].counts
        self.assertEqual((first.new, first.duplicate), (2, 1))
        self.assertEqual((second.new, second.duplicate), (0, 3))
        self.assertEqual(sorted(row["duplicate_count"] for row in self.store().duplicates()), [1, 3])

    def test_item_without_id_uses_the_url_and_adopts_the_id_later(self) -> None:
        self.site.routes["/feed.xml"] = [
            feed(entry(1, guid=False, link="http://site.test/news/1?utm_source=a")),
            feed(entry(1, link="http://SITE.test:80/news/1#x")), feed(entry(1, guid=False))]
        config = self.config(make_source())
        for _ in range(3):
            self.run_cycle(config, later=300)
        items = self.store().collected_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(self.store().item(items[0].item_id)["guid"], "g1")

    def test_different_sources_keep_their_own_items(self) -> None:
        self.site.routes["/feed.xml"] = feed(entry(1))
        self.run_cycle(self.config(make_source("a"), make_source("b")))
        self.assertEqual(
            sorted((i.source_id, i.source_name, i.original_url) for i in self.store().collected_items()),
            [("a", "Name a", "http://site.test/news/1"), ("b", "Name b", "http://site.test/news/1")])

    def test_changed_item_is_updated_and_the_old_version_is_kept(self) -> None:
        self.site.routes["/feed.xml"] = [
            feed(entry(1, content="처음 본문")), feed(entry(1, title="고친 제목", content="고친 본문"))]
        config = self.config(make_source())
        self.run_cycle(config)
        self.assertEqual(self.run_cycle(config, later=300).outcomes[0].counts.updated, 1)
        item, = self.store().collected_items()
        self.assertEqual((item.title, item.body_text), ("고친 제목", "고친 본문"))
        old, = self.store().revisions(item.item_id)
        self.assertEqual((old["title"], old["body"]), ("기사 1", "처음 본문"))

    def test_canonical_url(self) -> None:
        for url, expected in {
            "HTTP://Site.Test:80?utm_source=x#f": "http://site.test/",
            "https://site.test/a?id=1&utm_medium=x&b=": "https://site.test/a?id=1&b=",
            "https://site.test:8443/A/": "https://site.test:8443/A/",
        }.items():
            self.assertEqual(canonical_url(url), expected)


class FailureTests(PipelineTestCase):
    def test_one_failing_source_does_not_stop_the_others(self) -> None:
        self.site.routes.update({
            "/ok": feed(entry(1)), "/html": (200, {}, b"<html>"), "/deny": (403, {}, b"")})
        config = self.config(
            make_source("deny", feed_url="http://site.test/deny"),
            make_source("html", feed_url="http://site.test/html"),
            make_source("api", collection_method="api"),
            make_source("unset", collection_method="listing"),
            make_source("ok", feed_url="http://site.test/ok", priority=3))
        report = self.run_cycle(config)
        self.assertEqual(
            {o.source_id: o.error.kind.value if o.error else o.status for o in report.outcomes},
            {"deny": "access_denied", "html": "invalid_format", "api": "unsupported_method",
             "unset": "invalid_config", "ok": "ok"})
        self.assertEqual(len(self.store().errors()), 4)

    def test_unexpected_error_is_contained(self) -> None:
        self.site.routes["/feed.xml"] = feed(entry(1))
        real = CollectionStore.save_item

        def broken(store, run_id, source, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
            if source.source_id == "bad":
                raise RuntimeError("secret detail")
            return real(store, run_id, source, *args, **kwargs)

        with mock.patch.object(CollectionStore, "save_item", broken), \
                self.assertLogs(pipeline.logger, "ERROR"):
            report = self.run_cycle(self.config(make_source("bad"), make_source("good")))
        self.assertEqual([o.status for o in report.outcomes], ["failed", "ok"])
        self.assertNotIn("secret", self.store().errors()[0]["message"])

    def test_temporary_errors_are_retried_up_to_the_limit(self) -> None:
        self.site.routes["/feed.xml"] = (500, {}, b"")
        config = self.config(
            make_source(), retry=RetrySettings(max_attempts=3, backoff_seconds=2))
        outcome = self.run_cycle(config).outcomes[0]
        self.assertEqual((outcome.status, outcome.attempts, len(self.site.paths())), ("failed", 3, 3))
        self.assertEqual(self.sleeps, [2, 4])
        self.assertEqual([e["will_retry"] for e in self.store().errors()], [0, 1, 1])
        self.site.routes["/feed.xml"] = feed(entry(1))
        self.assertEqual(self.run_cycle(config, later=299).outcomes, [])
        self.assertEqual(self.run_cycle(config, later=1).outcomes[0].status, "ok")
        state = self.store().source_state("s1")
        self.assertEqual(
            (state["last_status"], state["consecutive_failures"], state["last_error_type"]),
            ("ok", 0, "server_error"))

    def test_retry_can_succeed_and_permanent_errors_are_not_retried(self) -> None:
        self.site.routes.update({
            "/flaky": [(503, {}, b""), feed(entry(1))], "/gone": (404, {}, b"")})
        report = self.run_cycle(self.config(
            make_source("flaky", feed_url="http://site.test/flaky"),
            make_source("gone", feed_url="http://site.test/gone")))
        self.assertEqual([(o.status, o.attempts) for o in report.outcomes], [("ok", 2), ("failed", 1)])

    def test_long_retry_after_postpones_the_source(self) -> None:
        self.site.routes["/feed.xml"] = (429, {"Retry-After": "3600"}, b"")
        config = self.config(make_source())
        self.assertEqual(self.run_cycle(config).outcomes[0].attempts, 1)
        self.assertEqual(self.run_cycle(config, later=3599).outcomes, [])
        self.assertEqual(len(self.run_cycle(config, later=1).outcomes), 1)

    def test_invalid_items_are_counted_and_logged(self) -> None:
        self.site.routes["/feed.xml"] = feed(entry(1), "<item><title>링크 없음</title></item>")
        counts = self.run_cycle(self.config(make_source())).outcomes[0].counts
        self.assertEqual((counts.new, counts.invalid), (1, 1))
        self.assertEqual(self.store().errors()[0]["error_type"], "invalid_item")


class FullTextTests(PipelineTestCase):
    def settings(self, **rules: object) -> dict[str, SourceSettings]:
        rules.setdefault("min_feed_body_chars", 1)  # preserve the original test fixture policy
        return {"s1": SourceSettings(fulltext=FullTextRules(allowed=True, **rules))}  # type: ignore[arg-type]

    def test_page_is_requested_only_when_the_feed_body_is_not_enough(self) -> None:
        self.site.routes.update({
            "/feed.xml": feed(entry(1, content="충분히 긴 피드 본문"), entry(2, content="짧음"), entry(3)),
            "/news/2": article("두 번째 전체 본문"), "/news/3": article("세 번째 전체 본문")})
        self.run_cycle(self.config(make_source(), settings=self.settings(min_feed_body_chars=5)))
        self.assertEqual(sorted(self.site.paths()), ["/feed.xml", "/news/2", "/news/3"])
        self.assertEqual(
            [(i.body_text, i.body_origin) for i in self.store().collected_items()],
            [("충분히 긴 피드 본문", "feed"), ("두 번째 전체 본문", "page"), ("세 번째 전체 본문", "page")])

    def test_page_requests_need_explicit_permission(self) -> None:
        self.site.routes.update({"/feed.xml": feed(entry(1)), "/news/1": article("본문")})
        self.run_cycle(self.config(make_source()))
        self.assertEqual(self.site.paths(), ["/feed.xml"])
        item, = self.store().collected_items()
        self.assertEqual((item.body_text, item.full_text_collected, item.summary), ("", False, "요약 1"))
        # Permission given later also covers items that are still in the feed.
        self.run_cycle(self.config(make_source(), settings=self.settings()), later=300)
        self.assertEqual(self.store().collected_items()[0].body_text, "본문")

    def test_failures_keep_feed_data_and_do_not_stop_other_articles(self) -> None:
        self.site.routes.update({
            "/feed.xml": feed(entry(1), entry(2), entry(3), entry(4, link="http://elsewhere.test/x"), entry(5)),
            "/news/1": (403, {}, b""), "/news/2": (404, {}, b""),
            "/news/3": (200, {"Content-Type": "text/html"}, b"<p>x</p>"), "/news/5": article("본문")})
        report = self.run_cycle(self.config(make_source(), settings=self.settings()))
        self.assertEqual((report.fulltext_collected, report.fulltext_failed), (1, 4))
        store = self.store()
        rows = [store.item(item.item_id) for item in store.collected_items()]
        self.assertEqual(
            [(row["fulltext_status"], row["fulltext_error"]) for row in rows],
            [("failed", "access_denied"), ("failed", "not_found"), ("failed", "extraction_failed"),
             ("failed", "host_not_allowed"), ("collected", None)])
        self.assertEqual(rows[0]["summary"], "요약 1")

    def test_temporary_page_failures_stop_after_the_configured_cycles(self) -> None:
        self.site.routes.update({"/feed.xml": feed(entry(1)), "/news/1": (500, {}, b"")})
        config = self.config(
            make_source(), settings=self.settings(),
            retry=RetrySettings(max_attempts=2, backoff_seconds=0, fulltext_max_cycles=2))
        for _ in range(4):
            self.run_cycle(config, later=300)
        self.assertEqual(self.site.paths().count("/news/1"), 4)  # 2 tries x 2 cycles
        store = self.store()
        self.assertEqual(store.item(store.collected_items()[0].item_id)["fulltext_status"], "failed")
        self.site.routes["/news/1"] = article("본문")
        self.assertEqual(store.requeue_failed_fulltext("s1"), 1)
        self.assertEqual(self.run_cycle(config, later=1).fulltext_collected, 1)

    def test_rate_limit_stops_further_pages_of_the_source(self) -> None:
        self.site.routes.update({
            "/feed.xml": feed(entry(1), entry(2)),
            "/news/1": (429, {"Retry-After": "900"}, b""), "/news/2": (429, {"Retry-After": "900"}, b"")})
        config = self.config(make_source(), settings=self.settings())
        self.run_cycle(config)
        self.assertEqual(len(self.site.paths()), 2)
        self.run_cycle(config, later=899)
        self.assertEqual(len(self.site.paths()), 2)

    def test_page_metadata_only_fills_gaps(self) -> None:
        self.site.routes.update({
            "/feed.xml": feed("<item><title>제목</title><link>http://site.test/n</link></item>"),
            "/n": (200, {"Content-Type": "text/html; charset=utf-8"},
                   '<script type="application/ld+json">{"@type":"NewsArticle","headline":"다른 제목",'
                   '"datePublished":"2026-12-21T09:00:00+09:00","author":"가나다"}</script>'
                   "<article>본문</article>".encode())})
        self.run_cycle(self.config(make_source(), settings=self.settings()))
        item, = self.store().collected_items()
        self.assertEqual(
            (item.title, item.author, item.published_at), ("제목", "가나다", "2026-12-21T09:00:00+09:00"))
        self.assertEqual(
            json.loads(self.store().item(item.item_id)["filled_from_page"]), ["author", "published_at"])

    def test_summary_change_keeps_the_page_text(self) -> None:
        self.site.routes.update({
            "/feed.xml": [feed(entry(1)), feed(entry(1).replace("요약", "새 요약"))],
            "/news/1": article("본문")})
        config = self.config(make_source(), settings=self.settings())
        self.run_cycle(config)
        self.run_cycle(config, later=300)
        item, = self.store().collected_items()
        self.assertEqual((item.summary, item.body_text), ("새 요약 1", "본문"))
        self.assertEqual(self.site.paths().count("/news/1"), 1)


class ListingPipelineTests(PipelineTestCase):
    def test_listing_uses_the_same_storage_and_full_text_steps(self) -> None:
        self.site.routes.update({
            "/list": (200, {"Content-Type": "text/html; charset=utf-8"},
                      '<ul><li><a href="/news/1">기사</a></ul>'.encode()),
            "/news/1": article("본문")})
        settings = {"s1": SourceSettings(
            fulltext=FullTextRules(allowed=True),
            listing=ListingRules(urls=("http://site.test/list",), item="li"))}
        config = self.config(
            make_source(collection_method="listing", feed_url=None), settings=settings)
        self.assertEqual(self.run_cycle(config).outcomes[0].counts.new, 1)
        self.assertEqual(self.run_cycle(config, later=300).outcomes[0].counts.duplicate, 1)
        item, = self.store().collected_items()
        self.assertEqual((item.title, item.body_text, item.published_at), ("기사", "본문", None))
        self.site.routes["/list"] = (200, {"Content-Type": "text/html"}, b"<p>new design</p>")
        self.assertEqual(
            self.run_cycle(config, later=300).outcomes[0].error.kind.value, "structure_changed")
        self.assertEqual(len(self.store().collected_items()), 1)


class HandoffTests(unittest.TestCase):
    def test_contract_rejects_naive_times_and_false_full_text(self) -> None:
        values = dict(item_id="1", source_id="s", source_name="n", original_url="http://site.test/",
                      published_at=None, title="t", body_text="")
        CollectedItem(**values)
        for change in ({"published_at": "2026-12-21T09:00:00"}, {"full_text_collected": True}, {"title": ""}):
            with self.subTest(change), self.assertRaises(ValueError):
                CollectedItem(**{**values, **change})


class ConfigTests(unittest.TestCase):
    def load(self, **changes: object) -> CollectionConfig:
        document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
        document.update(sources_file=str(EXAMPLE.parent / "sources.yaml"),
                        fixture_site=str(EXAMPLE.parent / "site"), **changes)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "c.yaml"
            path.write_text(yaml.safe_dump(document), encoding="utf-8")
            return load_collection_config(path)

    def test_mistakes_are_reported_instead_of_ignored(self) -> None:
        for changes in (
            {"htttp": {}}, {"http": {"max_redirect": 1}}, {"http": {"max_response_bytes": 0}},
            {"http": {"min_interval_seconds": float("nan")}}, {"http": {"user_agent": "a\r\nb: c"}},
            {"retry": {"max_attempts": 0}}, {"retry": {"max_attempts": 1000}},
            {"sources": {"NOPE": {}}}, {"sources": {"EX-WIRE": {"fulltext": {"allowed": "yes"}}}},
            {"sources": {"EX-WIRE": {"allowed_hosts": ["*.test"]}}},
            {"sources": {"EX-WIRE": {"naive_utc_offset": "KST"}}},
            {"sources": {"EX-WIRE": {"listing": {"urls": ["file:///x"], "item": "li"}}}},
            {"sources": {"EX-WIRE": {"listing": {"urls": ["http://a.test/"], "item": "li > a"}}}},
            {"stories": {"group_window_hours": 1}}, {"fixture_site": "missing"},
        ):
            with self.subTest(changes), self.assertRaises(CollectionConfigError):
                if "fixture_site" in changes:
                    with tempfile.TemporaryDirectory() as folder:
                        path = Path(folder) / "c.yaml"
                        path.write_text(yaml.safe_dump({
                            "sources_file": str(EXAMPLE.parent / "sources.yaml"),
                            "database": "d", **changes}), encoding="utf-8")
                        load_collection_config(path)
                else:
                    self.load(**changes)

    def test_shipped_config_enables_no_registered_source(self) -> None:
        config = load_collection_config(ROOT / "config" / "collection.yaml")
        self.assertEqual(config.registry.eligible_sources, ())
        self.assertIsNone(config.stories)

    def test_no_implicit_minimum_when_omitted_or_null(self) -> None:
        for fields in ({}, {"min_feed_body_chars": None}):
            cfg = self.load(sources={"EX-WIRE": {"fulltext": {"allowed": True, **fields}}})
            self.assertIsNone(cfg.sources["EX-WIRE"].fulltext.min_feed_body_chars)


class CommandLineTests(unittest.TestCase):
    def call(self, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main(list(args))
        return code, output.getvalue()

    def test_bundled_example_runs_offline(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            common = ("--config", str(EXAMPLE), "--db", str(Path(folder) / "x.sqlite3"))
            real = socket.getaddrinfo
            looked_up: set[str] = set()

            def lookup(host, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
                looked_up.add(host)
                return real(host, *args, **kwargs)

            with mock.patch("socket.getaddrinfo", lookup):
                code, text = self.call("run", *common, "--strict")
            self.assertEqual(looked_up, {"127.0.0.1"})  # nothing outside this computer
            self.assertEqual(code, 1)  # EX-BROKEN fails on purpose
            self.assertIn("[failed] EX-BROKEN", text)
            self.assertIn("원문 확보 3, 원문 실패 1", text)
            items = [json.loads(line) for line in self.call("items", *common)[1].splitlines()]
            self.assertEqual(len(items), 6)
            for item in items:
                CollectedItem(**item)
            self.assertEqual(
                {item["source_type"] for item in items}, {"foreign_media", "domestic_press_release"})
            self.assertFalse(any("광고" in item["body_text"] for item in items))
            stories = json.loads(self.call("stories", *common)[1])
            self.assertEqual(len(stories["groups"][0]["items"]), 3)
            self.assertEqual(len(stories["follow_ups"]), 1)
            status = json.loads(self.call("status", *common)[1])
            self.assertEqual(len(status["sources"]), 4)
            self.assertEqual(self.call("run", *common)[0], 0)

    def test_bad_config_and_busy_database_have_their_own_exit_codes(self) -> None:
        self.assertEqual(self.call("run", "--config", "missing.yaml")[0], 2)
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "x.sqlite3"
            with cycle_lock(database):
                self.assertEqual(self.call("run", "--config", str(EXAMPLE), "--db", str(database))[0], 3)


if __name__ == "__main__":
    unittest.main()
