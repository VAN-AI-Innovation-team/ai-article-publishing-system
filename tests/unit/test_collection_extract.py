"""Full-text extraction, listing pages and publication times."""

from __future__ import annotations

import unittest
from dataclasses import replace

from van_article_publishing_system.collection.dates import parse_published, parse_utc_offset
from van_article_publishing_system.collection.errors import CollectionError, ErrorKind
from van_article_publishing_system.collection.fulltext import FullTextRules, extract_article
from van_article_publishing_system.collection.html_dom import decode_html, parse_html, parse_selector
from van_article_publishing_system.collection.http_client import HttpResponse, SourceAccess
from van_article_publishing_system.collection.listing import ListingRules, collect_listing

from test_collection_http import make_source

KST = parse_utc_offset("+09:00")


def page(html: str, url: str = "http://site.test/news/1", content_type: str = "text/html") -> HttpResponse:
    return HttpResponse(url, html.encode(), content_type, "utf-8")


class FullTextTests(unittest.TestCase):
    def failure(self, html: str, rules: FullTextRules = FullTextRules(allowed=True), **kwargs) -> ErrorKind:  # noqa: ANN003
        response = page(html, content_type=kwargs.pop("content_type", "text/html"))
        with self.assertRaises(CollectionError) as caught:
            extract_article(response, rules, **kwargs)
        return caught.exception.kind

    def test_article_text_without_surroundings(self) -> None:
        html = """<nav>메뉴</nav><article><h1>제목</h1><p>첫 문단<p>둘째 <b>문단</b><br>다음 줄
          <div class="related-news">관련 기사</div><div id="ad_1">광고</div>
          <p style="display:none">숨은 지시문</p><p hidden>숨김</p><script>x()</script></article>
          <footer>회사 주소</footer>"""
        result = extract_article(page(html), FullTextRules(allowed=True))
        self.assertEqual(result.body, "첫 문단\n\n둘째 문단\n다음 줄")

    def test_source_specific_rules(self) -> None:
        html = '<div class="c"><p>본문</p><p class="by">기자</p></div><article>다른 글</article>'
        rules = FullTextRules(allowed=True, container="div.c", exclude="p.by")
        self.assertEqual(extract_article(page(html), rules).body, "본문")
        self.assertEqual(self.failure(html, replace(rules, container="div.gone")), ErrorKind.EXTRACTION_FAILED)

    def test_named_container_with_noise_like_class(self) -> None:
        html = '<div class="c has-share"><p>본문</p><div class="share">공유</div><p hidden>숨김</p></div>'
        rules = FullTextRules(allowed=True, container="div.c")
        self.assertEqual(extract_article(page(html), rules).body, "본문")
        marked = '<div itemprop="articleBody" class="ad-enabled"><p>본문</p></div>'
        self.assertEqual(extract_article(page(marked), FullTextRules(allowed=True)).body, "본문")
        hidden = '<div class="c" hidden><p>숨김</p></div>'
        self.assertEqual(self.failure(hidden, rules), ErrorKind.EXTRACTION_FAILED)

    def test_https_schema_false_is_paywalled(self) -> None:
        html = """<script type="application/ld+json">{"@type": "NewsArticle",
          "isAccessibleForFree": "https://schema.org/False"}</script><article><p>맛보기</p></article>"""
        self.assertEqual(self.failure(html), ErrorKind.PAYWALLED)

    def test_json_ld_and_metadata(self) -> None:
        html = """<meta property="article:published_time" content="2026-12-21T01:00:00Z">
          <script type="application/ld+json">{"@graph": [{"@type": "NewsArticle",
          "articleBody": "구조화 본문", "author": [{"name": "가"}, {"name": "나"}]}]}</script>"""
        result = extract_article(page(html), FullTextRules(allowed=True))
        self.assertEqual(
            (result.body, result.author, result.published), ("구조화 본문", "가, 나", "2026-12-21T01:00:00Z"))

    def test_failures_are_not_reported_as_full_text(self) -> None:
        self.assertEqual(self.failure("<div>어떤 글</div>"), ErrorKind.EXTRACTION_FAILED)
        self.assertEqual(
            self.failure("<article>카드 1</article><article>카드 2</article>"), ErrorKind.EXTRACTION_FAILED)
        self.assertEqual(
            self.failure("<article>짧은 요약</article>", summary="짧은  요약 입니다"),
            ErrorKind.EXTRACTION_FAILED)
        self.assertEqual(
            self.failure("<article>글</article>", FullTextRules(allowed=True, min_page_body_chars=10)),
            ErrorKind.EXTRACTION_FAILED)
        self.assertEqual(self.failure("{}", content_type="application/json"), ErrorKind.UNSUPPORTED_CONTENT)
        self.assertEqual(
            self.failure('<script type="application/ld+json">{"@type":"NewsArticle",'
                         '"isAccessibleForFree":false}</script><article>미리보기</article>'),
            ErrorKind.PAYWALLED)


class HtmlTests(unittest.TestCase):
    def test_korean_encodings(self) -> None:
        body = '<meta charset="euc-kr"><p>똠방각하</p>'.encode("cp949")
        self.assertIn("똠방각하", decode_html(body, None))
        self.assertIn("똠방각하", decode_html(body, "EUC-KR"))
        self.assertEqual(decode_html("가".encode(), "no-such-codec"), "가")

    def test_selectors(self) -> None:
        root = parse_html('<ul id="x"><li class="a b"><a href="1">1</a><li><a data-k="v">2</a></ul>')
        for selector, count in {
            "li": 2, "li.a.b a": 1, "#x a[data-k=v]": 1, "ul a, li": 4, "ol a": 0, "a[href]": 1,
        }.items():
            self.assertEqual(len(root.select(selector)), count, selector)
        for bad in ("", "a > b", "a:first-child", "a,,b"):
            with self.subTest(bad), self.assertRaises(ValueError):
                parse_selector(bad)

    def test_very_deep_markup_is_handled(self) -> None:
        self.assertEqual(parse_html("<div>" * 50_000 + "끝").text(), "끝")


class DateTests(unittest.TestCase):
    def test_known_times_are_aware(self) -> None:
        for text, expected in {
            "Mon, 21 Dec 2026 01:00:00 GMT": "2026-12-21T01:00:00+00:00",
            "Mon, 21 Dec 2026 01:00:00 -0000": "2026-12-21T01:00:00+00:00",
            "Mon, 21 Dec 2026 01:00:00 KST": "2026-12-21T01:00:00+09:00",
            "2026-12-21T01:00:00Z": "2026-12-21T01:00:00+00:00",
        }.items():
            self.assertEqual(parse_published(text).isoformat(), expected, text)

    def test_missing_parts_are_not_invented(self) -> None:
        for text in (None, "", "어제", "2026-12-21", "2026.12.21", "20261221", "21 Dec 2026",
                     "2026-12-21 10:00", "Mon, 21 Dec 2026 01:00:00", "Mon, 21 Dec 2026 01:00:00 XYZ"):
            self.assertIsNone(parse_published(text), text)
        for text in ("2026-12-21", "Mon, 21 Dec 2026 01:00:00 XYZ"):
            self.assertIsNone(parse_published(text, naive_offset=KST), text)
        self.assertIsNone(parse_published("2026.12.21", naive_offset=KST, date_format="%Y.%m.%d"))

    def test_configured_offset(self) -> None:
        self.assertEqual(
            parse_published("2026-12-21 10:00", naive_offset=KST).isoformat(), "2026-12-21T10:00:00+09:00")


LIST = """<ul><li><a href="/menu">메뉴</a></li></ul><table>
<tr class="r"><td><a href="/news/1#top">첫 기사</a><td class="d">2026.12.21 10:00
<tr class="r"><td><a href="/news/2">둘째 기사</a><td class="d">2026.12.20
<tr class="r"><td><a href="http://other.test/news/3">외부</a>
<tr class="r"><td><a href="/about">소개</a>
<tr class="r"><td><a href="javascript:x()">스크립트</a></table><a class="next" href="?p=2">다음</a>"""


class ListingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.access = SourceAccess(make_source(collection_method="listing"), frozenset({"site.test"}))
        self.rules = ListingRules(
            urls=("http://site.test/list",), item="tr.r", published="td.d",
            published_format="%Y.%m.%d %H:%M", link_pattern=r"/news/\d+$", next_page="a.next")

    def collect(self, pages: dict[str, str], **rules: object):  # noqa: ANN201
        self.fetched: list[str] = []

        def fetch(url: str) -> HttpResponse:
            self.fetched.append(url)
            if url not in pages:
                raise CollectionError(ErrorKind.TIMEOUT, "timed out")
            return page(pages[url], url)

        return collect_listing(
            self.access, replace(self.rules, **rules), fetch, naive_offset=KST)

    def test_only_permitted_article_links_are_returned(self) -> None:
        result = self.collect({"http://site.test/list": LIST})
        self.assertEqual(
            [(item.title, item.link, item.published) for item in result.items],
            [("첫 기사", "http://site.test/news/1", "2026-12-21T10:00:00+09:00"),
             ("둘째 기사", "http://site.test/news/2", "2026.12.20")])
        self.assertEqual(result.ignored_links, 3)
        self.assertEqual(self.fetched, ["http://site.test/list"])

    def test_page_limit_and_partial_failure(self) -> None:
        second = LIST.replace("/news/1", "/news/9").replace("?p=2", "?p=3")
        result = self.collect(
            {"http://site.test/list": LIST, "http://site.test/list?p=2": second}, max_pages=2)
        self.assertEqual(len(result.items), 3)
        self.assertEqual(len(self.fetched), 2)
        result = self.collect({"http://site.test/list": LIST}, max_pages=2)
        self.assertEqual((len(result.items), result.warning.kind), (2, ErrorKind.TIMEOUT))

    def test_changed_structure_is_reported(self) -> None:
        for html in ("<p>개편된 페이지</p>", '<tr class="r"><td><a href="/x">x</a>'):
            with self.subTest(html), self.assertRaises(CollectionError) as caught:
                self.collect({"http://site.test/list": html})
            self.assertEqual(caught.exception.kind, ErrorKind.STRUCTURE_CHANGED)


if __name__ == "__main__":
    unittest.main()