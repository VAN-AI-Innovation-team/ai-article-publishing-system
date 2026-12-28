"""Request guards: approval, hosts, addresses, redirects, robots.txt and limits."""

from __future__ import annotations

import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlsplit

from van_article_publishing_system.collection import http_client
from van_article_publishing_system.collection.errors import CollectionError, ErrorKind, loggable_url
from van_article_publishing_system.collection.http_client import (
    HttpSettings, SafeHttpClient, SourceAccess, is_public_address,
)
from van_article_publishing_system.collection.robots import parse_robots
from van_article_publishing_system.sources.registry import Source


def make_source(source_id: str = "s1", **overrides: object) -> Source:
    values: dict[str, object] = dict(
        source_id=source_id, name=f"Name {source_id}", url="http://site.test/",
        source_type="foreign_media", region_language=None, collection_method="rss",
        priority=1, poll_interval_seconds=300, active=True, approved=True,
        usage_terms_confirmed=True, feed_url="http://site.test/feed.xml",
    )
    values.update(overrides)
    return Source(**values)  # type: ignore[arg-type]


class SiteServer:
    """A local server whose replies are set per path as (status, headers, body)."""

    def __init__(self) -> None:
        self.routes: dict[str, object] = {}
        self.requests: list[tuple[str, str]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # noqa: ANN002
                pass

            def do_GET(self) -> None:  # noqa: N802
                host = self.headers["Host"]
                site.requests.append((host, self.path))
                route = site.routes.get(host + self.path, site.routes.get(self.path, (404, {}, b"")))
                if isinstance(route, list):  # one reply per request, the last one repeats
                    route = route.pop(0) if len(route) > 1 else route[0]
                if callable(route):
                    route(self)
                    return
                status, headers, body = route
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.address = ("127.0.0.1", self._server.server_address[1])
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def paths(self) -> list[str]:
        return [path for _, path in self.requests if path != "/robots.txt"]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class ClientTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.site = SiteServer()
        self.addCleanup(self.site.close)
        self.sleeps: list[float] = []
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def client(self, **settings: object) -> SafeHttpClient:
        values: dict[str, object] = {"min_interval_seconds": 0.0, **settings}
        return SafeHttpClient(
            HttpSettings(**values),  # type: ignore[arg-type]
            fixture_hosts={"site.test": self.site.address, "other.test": self.site.address},
            sleep=self.sleep, monotonic=lambda: self.now,
        )

    def access(self, *hosts: str, **source: object) -> SourceAccess:
        return SourceAccess(make_source(**source), frozenset(hosts or ("site.test",)))

    def assert_kind(self, kind: ErrorKind, client: SafeHttpClient, url: str, access=None):  # noqa: ANN001, ANN201
        with self.assertRaises(CollectionError) as caught:
            client.get(access or self.access(), url)
        self.assertEqual(caught.exception.kind, kind, caught.exception.message)
        return caught.exception


class GuardTests(ClientTestCase):
    def test_ineligible_sources_cause_no_request_at_all(self) -> None:
        for flags in ({"active": False}, {"approved": False}, {"usage_terms_confirmed": False}):
            with self.subTest(flags):
                self.assert_kind(
                    ErrorKind.NOT_ELIGIBLE, self.client(), "http://site.test/a", self.access(**flags))
        self.assertEqual(self.site.requests, [])

    def test_unlisted_hosts_ports_and_bad_urls_cause_no_request(self) -> None:
        for url, kind in (
            ("http://other.test/a", ErrorKind.HOST_NOT_ALLOWED),
            ("http://site.test:8080/a", ErrorKind.HOST_NOT_ALLOWED),
            ("http://site.test.other.test/", ErrorKind.HOST_NOT_ALLOWED),
            ("file:///etc/passwd", ErrorKind.BLOCKED_ADDRESS),
            ("http://u:p@site.test/", ErrorKind.BLOCKED_ADDRESS),
            ("http://site.test/a\r\nX: y", ErrorKind.BLOCKED_ADDRESS),
            ("http://site.test:bad/", ErrorKind.BLOCKED_ADDRESS),
        ):
            with self.subTest(url):
                self.assert_kind(kind, self.client(), url)
        self.assertEqual(self.site.requests, [])

    def test_fixture_mode_refuses_real_host_names(self) -> None:
        with self.assertRaises(ValueError):
            SafeHttpClient(HttpSettings(), fixture_hosts={"example.com": ("127.0.0.1", 80)})
        with mock.patch.object(http_client.socket, "getaddrinfo") as lookup:
            self.assert_kind(
                ErrorKind.BLOCKED_ADDRESS, self.client(), "http://real.example/",
                self.access("real.example"))
        lookup.assert_not_called()

    def test_address_classification(self) -> None:
        for address in (
            "127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "172.16.0.1", "100.64.0.1",
            "0.0.0.0", "224.0.0.1", "::1", "fe80::1%en0", "fc00::1", "::ffff:10.0.0.1",
            "64:ff9b::7f00:1", "2002:7f00:1::", "not-an-address",
        ):
            self.assertFalse(is_public_address(address), address)
        for address in ("93.184.216.34", "2606:2800:220:1::1", "::ffff:93.184.216.34"):
            self.assertTrue(is_public_address(address), address)

    def test_private_and_mixed_dns_answers_are_refused_before_connecting(self) -> None:
        client = SafeHttpClient(HttpSettings(min_interval_seconds=0))
        for addresses in (["10.0.0.5"], ["93.184.216.34", "127.0.0.1"]):
            infos = [(2, 1, 6, "", (address, 80)) for address in addresses]
            with self.subTest(addresses), \
                    mock.patch.object(http_client.socket, "getaddrinfo", return_value=infos), \
                    mock.patch.object(http_client.socket, "create_connection") as connect:
                self.assert_kind(ErrorKind.BLOCKED_ADDRESS, client, "http://site.test/a")
                connect.assert_not_called()

    def test_connection_uses_the_checked_address(self) -> None:
        client = SafeHttpClient(HttpSettings(min_interval_seconds=0))
        infos = [(2, 1, 6, "", ("93.184.216.34", 80))]
        with mock.patch.object(http_client.socket, "getaddrinfo", return_value=infos), \
                mock.patch.object(http_client.socket, "create_connection", side_effect=OSError) as connect:
            self.assert_kind(ErrorKind.ROBOTS_UNAVAILABLE, client, "http://site.test/a")
        self.assertEqual(connect.call_args.args[0], ("93.184.216.34", 80))


class RedirectTests(ClientTestCase):
    def redirect(self, location: str) -> None:
        self.site.routes["/go"] = (302, {"Location": location}, b"")

    def test_redirect_inside_the_listed_hosts_is_followed(self) -> None:
        self.redirect("/a")
        self.site.routes["/a"] = (200, {"Content-Type": "text/html; charset=utf-8"}, b"ok")
        response = self.client().get(self.access(), "http://site.test/go")
        self.assertEqual((response.url, response.body), ("http://site.test/a", b"ok"))

    def test_unsafe_targets_are_never_requested(self) -> None:
        for location in (
            "http://other.test/x", "http://127.0.0.1/x", "http://169.254.169.254/latest",
            "file:///etc/passwd", "http://u:p@site.test/x", "http://[bad/",
        ):
            with self.subTest(location):
                self.site.requests.clear()
                self.redirect(location)
                self.assert_kind(ErrorKind.UNSAFE_REDIRECT, self.client(), "http://site.test/go")
                self.assertEqual(self.site.paths(), ["/go"])

    def test_https_downgrade_is_refused(self) -> None:
        with self.assertRaises(CollectionError) as caught:
            self.client()._check_redirect(
                self.access(), urlsplit("https://site.test/a"), "http://site.test/a")
        self.assertEqual(caught.exception.kind, ErrorKind.UNSAFE_REDIRECT)

    def test_redirect_count_is_limited(self) -> None:
        self.redirect("/go")
        self.assert_kind(ErrorKind.TOO_MANY_REDIRECTS, self.client(max_redirects=2), "http://site.test/go")
        self.assertEqual(len(self.site.paths()), 3)

    def test_robots_applies_to_the_redirect_target(self) -> None:
        self.site.routes["/robots.txt"] = (200, {}, b"User-agent: *\nDisallow: /secret")
        self.redirect("/secret")
        self.assert_kind(ErrorKind.ROBOTS_DISALLOWED, self.client(), "http://site.test/go")
        self.assertEqual(self.site.paths(), ["/go"])


class LimitTests(ClientTestCase):
    def test_statuses_are_told_apart(self) -> None:
        for status, kind in (
            (401, ErrorKind.ACCESS_DENIED), (403, ErrorKind.ACCESS_DENIED),
            (404, ErrorKind.NOT_FOUND), (410, ErrorKind.NOT_FOUND), (418, ErrorKind.HTTP_ERROR),
            (429, ErrorKind.RATE_LIMITED), (500, ErrorKind.SERVER_ERROR),
        ):
            with self.subTest(status):
                self.site.routes["/s"] = (status, {"Retry-After": "7"}, b"")
                error = self.assert_kind(kind, self.client(), "http://site.test/s")
                self.assertEqual(error.retry_after, 7 if status == 429 else None)

    def test_oversized_response(self) -> None:
        self.site.routes["/big"] = (200, {}, b"x" * 5000)
        self.assert_kind(ErrorKind.TOO_LARGE, self.client(max_response_bytes=1000), "http://site.test/big")

    def test_truncated_response_is_not_accepted(self) -> None:
        self.site.routes["/cut"] = (200, {"Content-Length": "100"}, b"short")
        self.assert_kind(ErrorKind.CONNECTION, self.client(), "http://site.test/cut")

    def test_unrequested_compression_is_refused(self) -> None:
        self.site.routes["/gz"] = (200, {"Content-Encoding": "gzip"}, b"x")
        self.assert_kind(ErrorKind.UNSUPPORTED_CONTENT, self.client(), "http://site.test/gz")

    def test_silent_server_times_out(self) -> None:
        self.site.routes["/slow"] = lambda handler: time.sleep(1)
        self.assert_kind(ErrorKind.TIMEOUT, self.client(timeout_seconds=0.2), "http://site.test/slow")

    def test_dripping_server_hits_the_total_time_limit(self) -> None:
        def drip(handler: BaseHTTPRequestHandler) -> None:
            handler.send_response(200)
            handler.end_headers()
            try:
                for _ in range(40):
                    handler.wfile.write(b"x")
                    time.sleep(0.05)
            except OSError:
                pass

        self.site.routes["/drip"] = drip
        started = time.monotonic()
        self.assert_kind(
            ErrorKind.TIMEOUT, self.client(timeout_seconds=1, total_timeout_seconds=0.3),
            "http://site.test/drip")
        self.assertLess(time.monotonic() - started, 1.5)

    def test_requests_to_one_host_are_spaced(self) -> None:
        self.site.routes["/a"] = (200, {}, b"a")
        client = self.client(min_interval_seconds=5)
        client.get(self.access(), "http://site.test/a")
        client.get(self.access(), "http://site.test/a")
        self.assertEqual(self.sleeps, [5.0, 5.0])  # robots.txt, then a, then a


class RobotsTests(ClientTestCase):
    def test_disallowed_path_is_not_requested_and_robots_is_read_once(self) -> None:
        self.site.routes["/robots.txt"] = (200, {}, b"User-agent: *\nDisallow: /private/")
        self.site.routes["/a"] = (200, {}, b"a")
        client = self.client()
        self.assert_kind(ErrorKind.ROBOTS_DISALLOWED, client, "http://site.test/private/x")
        client.get(self.access(), "http://site.test/a")
        self.assertEqual([path for _, path in self.site.requests], ["/robots.txt", "/a"])

    def test_unreadable_robots_means_no_request(self) -> None:
        for status, kind in ((503, ErrorKind.ROBOTS_UNAVAILABLE), (403, ErrorKind.ROBOTS_DISALLOWED)):
            with self.subTest(status):
                self.site.requests.clear()
                self.site.routes["/robots.txt"] = (status, {}, b"")
                self.assert_kind(kind, self.client(), "http://site.test/a")
                self.assertEqual(self.site.paths(), [])

    def test_bad_certificate_is_not_reported_as_a_robots_refusal(self) -> None:
        failure = CollectionError(ErrorKind.TLS, "TLS certificate is not valid.")
        client = self.client()
        with mock.patch.object(client, "_request", side_effect=failure):
            self.assert_kind(ErrorKind.TLS, client, "http://site.test/a")

    def test_crawl_delay_slows_requests_or_refuses_when_too_long(self) -> None:
        self.site.routes["/a"] = (200, {}, b"a")
        self.site.routes["/robots.txt"] = (200, {}, b"User-agent: *\nCrawl-delay: 9")
        self.client().get(self.access(), "http://site.test/a")
        self.assertEqual(self.sleeps, [9.0])
        self.assert_kind(
            ErrorKind.ROBOTS_DISALLOWED, self.client(max_crawl_delay_seconds=5), "http://site.test/a")

    def test_rule_matching(self) -> None:
        rules = parse_robots(
            "\ufeffUser-agent: other\nDisallow: /\n\n"
            "User-agent: *\nDisallow: /news/\nAllow: /news/open/ # comment\n"
            "Disallow: /*?print=\nDisallow: /*.pdf$\nDisallow: /비공개\n",
            "van-article-publishing-system/0.1",
        )
        for path, allowed in {
            "/": True, "/news/1": False, "/news/open/1": True, "/a?print=1": False,
            "/a.pdf": False, "/a.pdf?x": True, "/%EB%B9%84%EA%B3%B5%EA%B0%9C/1": False,
        }.items():
            self.assertEqual(rules.allows(path), allowed, path)

    def test_own_group_wins_over_the_wildcard_group(self) -> None:
        text = "User-agent: *\nDisallow:\n\nUser-agent: Van-Article-Publishing-System\nDisallow: /\n"
        self.assertFalse(parse_robots(text, "van-article-publishing-system/0.1").allows("/a"))
        self.assertTrue(parse_robots(text, "someone/1").allows("/a"))


class LogTests(unittest.TestCase):
    def test_logged_urls_hold_no_secrets(self) -> None:
        self.assertEqual(
            loggable_url("https://u:p@site.test:8443/feed?key=abc#x"), "https://site.test:8443/feed")


if __name__ == "__main__":
    unittest.main()
