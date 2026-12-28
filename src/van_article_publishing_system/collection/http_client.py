"""The only way the collection pipeline talks to a web server.

Checked before every request, including every redirect hop:
* the source is active, approved and has confirmed usage terms;
* the URL is HTTP(S), has no credentials, and its host is listed for the source;
* robots.txt allows the path;
* the host's minimum request interval (or a longer Crawl-delay) has passed;
* every address the host resolves to is public. The connection is then opened to
  the checked address itself, so a second DNS answer cannot redirect it.

Response size, total time and redirect count are limited. No cookies or
credentials are sent. Proxy environment variables are not used.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Mapping
from urllib.parse import SplitResult, quote, urljoin, urlsplit
import http.client
import ipaddress
import socket
import ssl
import threading
import time

from ..sources.registry import Source
from .errors import CollectionError, ErrorKind
from .robots import ALLOW_ALL, DISALLOW_ALL, RobotsRules, parse_robots

_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_ROBOTS_MAX_BYTES = 512 * 1024
_DEFAULT_PORTS = {"http": 80, "https": 443}

RSS_ACCEPT = "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8"
HTML_ACCEPT = "text/html, application/xhtml+xml;q=0.9"


@dataclass(frozen=True, slots=True)
class HttpSettings:
    user_agent: str = "van-article-publishing-system/0.1"
    timeout_seconds: float = 15.0
    total_timeout_seconds: float = 60.0
    max_response_bytes: int = 5 * 1024 * 1024
    max_redirects: int = 3
    min_interval_seconds: float = 5.0
    # A longer Crawl-delay is not shortened; the request is refused instead.
    max_crawl_delay_seconds: float = 60.0


@dataclass(frozen=True, slots=True)
class SourceAccess:
    """What one source permits. Built from the registry and collection settings."""

    source: Source
    allowed_hosts: frozenset[str]  # "host" (default ports) or "host:port"
    min_interval_seconds: float = 0.0

    def allows(self, parts: SplitResult) -> bool:
        host = (parts.hostname or "").lower()
        if parts.port in (None, _DEFAULT_PORTS.get(parts.scheme)):
            return host in self.allowed_hosts
        return f"{host}:{parts.port}" in self.allowed_hosts


@dataclass(frozen=True, slots=True)
class HttpResponse:
    url: str  # final URL after redirects
    body: bytes
    content_type: str
    charset: str | None


def is_public_address(address: str) -> bool:
    """True only for a public unicast address, looking inside IPv4-in-IPv6 forms."""

    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6:
        embedded = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if embedded is None and ip in ipaddress.ip_network("64:ff9b::/96"):
            embedded = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        if embedded is not None and not is_public_address(str(embedded)):
            return False
        if ip.ipv4_mapped is not None:
            return True
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


class SafeHttpClient:
    """Issue guarded GET requests. Create one per collection cycle.

    ``fixture_hosts`` maps reserved ``.test`` names to a local fixture server.
    When it is given the client is offline: every other host is refused.
    """

    def __init__(
        self,
        settings: HttpSettings,
        *,
        fixture_hosts: Mapping[str, tuple[str, int]] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if fixture_hosts is not None and any(
            not host.endswith(".test") for host in fixture_hosts
        ):
            raise ValueError("Fixture hosts must use the reserved .test domain.")
        self.settings = settings
        self._fixture_hosts = fixture_hosts
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request: dict[str, float] = {}
        self._robots: dict[tuple[str, str], RobotsRules] = {}

    def get(self, access: SourceAccess, url: str, *, accept: str = HTML_ACCEPT) -> HttpResponse:
        return self._fetch(access, url, accept=accept, use_robots=True)

    # -- request flow -----------------------------------------------------

    def _fetch(
        self, access: SourceAccess, url: str, *, accept: str, use_robots: bool
    ) -> HttpResponse:
        if not access.source.eligible_for_collection:
            raise CollectionError(
                ErrorKind.NOT_ELIGIBLE,
                "Source is not active, approved and confirmed for collection.",
            )
        parts = self._check_url(access, url)
        for _ in range(self.settings.max_redirects + 1):
            delay = max(self.settings.min_interval_seconds, access.min_interval_seconds)
            if use_robots:
                rules = self._robots_for(access, parts)
                target = _request_target(parts)
                if not rules.allows(target):
                    raise CollectionError(
                        ErrorKind.ROBOTS_DISALLOWED,
                        "robots.txt does not allow this path, or its rules were refused to us.",
                    )
                if rules.crawl_delay is not None:
                    if rules.crawl_delay > self.settings.max_crawl_delay_seconds:
                        raise CollectionError(
                            ErrorKind.ROBOTS_DISALLOWED,
                            f"robots.txt Crawl-delay {rules.crawl_delay:g}s exceeds the configured limit.",
                        )
                    delay = max(delay, rules.crawl_delay)
            self._wait_for_turn(parts.hostname or "", delay)

            max_bytes = self.settings.max_response_bytes if use_robots else _ROBOTS_MAX_BYTES
            status, headers, body = self._request(
                parts, accept=accept, max_bytes=max_bytes, truncate=not use_robots
            )
            if status in _REDIRECT_CODES:
                parts = self._check_redirect(access, parts, headers.get("Location"))
                continue
            _raise_for_status(status, headers)
            if headers.get("Content-Encoding", "identity").strip().lower() not in {"", "identity"}:
                raise CollectionError(
                    ErrorKind.UNSUPPORTED_CONTENT, "Server sent an unrequested content encoding."
                )
            return HttpResponse(
                url=parts.geturl(),
                body=body,
                content_type=headers.get_content_type() if headers.get("Content-Type") else "",
                charset=headers.get_content_charset(),
            )
        raise CollectionError(
            ErrorKind.TOO_MANY_REDIRECTS,
            f"More than {self.settings.max_redirects} redirects.",
        )

    def _check_url(self, access: SourceAccess, url: str) -> SplitResult:
        try:
            parts = urlsplit(url)
            parts.port  # noqa: B018 - raises ValueError when malformed
        except ValueError as exc:
            raise CollectionError(ErrorKind.BLOCKED_ADDRESS, "URL is malformed.") from exc
        if (
            parts.scheme not in _DEFAULT_PORTS
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or any(ord(char) <= 0x20 or ord(char) == 0x7F for char in url)
        ):
            raise CollectionError(
                ErrorKind.BLOCKED_ADDRESS, "Only absolute HTTP(S) URLs without credentials are requested."
            )
        if not access.allows(parts):
            raise CollectionError(
                ErrorKind.HOST_NOT_ALLOWED,
                f"Host '{parts.hostname}' is not listed for source {access.source.source_id}.",
            )
        return parts

    def _check_redirect(
        self, access: SourceAccess, current: SplitResult, location: str | None
    ) -> SplitResult:
        if not location:
            raise CollectionError(ErrorKind.HTTP_ERROR, "Redirect without a Location header.")
        try:
            target = self._check_url(access, urljoin(current.geturl(), location.strip()))
        except ValueError as exc:
            raise CollectionError(ErrorKind.UNSAFE_REDIRECT, "Redirect target is malformed.") from exc
        except CollectionError as exc:
            raise CollectionError(ErrorKind.UNSAFE_REDIRECT, f"Redirect refused: {exc.message}") from exc
        if current.scheme == "https" and target.scheme == "http":
            raise CollectionError(
                ErrorKind.UNSAFE_REDIRECT, "Redirect refused: HTTPS would be downgraded to HTTP."
            )
        return target

    def _robots_for(self, access: SourceAccess, parts: SplitResult) -> RobotsRules:
        key = (parts.scheme, parts.netloc.lower())
        if key in self._robots:
            return self._robots[key]
        try:
            response = self._fetch(
                access, f"{parts.scheme}://{parts.netloc}/robots.txt",
                accept="text/plain", use_robots=False,
            )
            rules = parse_robots(
                response.body.decode("utf-8", errors="replace"), self.settings.user_agent
            )
        except CollectionError as exc:
            if exc.transient:
                raise CollectionError(
                    ErrorKind.ROBOTS_UNAVAILABLE,
                    f"robots.txt could not be read ({exc.kind.value}); nothing was requested.",
                    retry_after=exc.retry_after,
                ) from exc
            if exc.kind in {ErrorKind.BLOCKED_ADDRESS, ErrorKind.TLS}:
                raise
            # A missing robots.txt sets no limits. Anything else is treated as a refusal.
            missing = exc.kind in {ErrorKind.NOT_FOUND, ErrorKind.HTTP_ERROR}
            rules = ALLOW_ALL if missing else DISALLOW_ALL
        self._robots[key] = rules
        return rules

    def _wait_for_turn(self, host: str, delay: float) -> None:
        previous = self._last_request.get(host)
        if previous is not None:
            remaining = previous + delay - self._monotonic()
            if remaining > 0:
                self._sleep(remaining)
        self._last_request[host] = self._monotonic()

    # -- connection -------------------------------------------------------

    def _addresses(self, parts: SplitResult) -> list[tuple[str, int]]:
        host = (parts.hostname or "").lower()
        port = parts.port or _DEFAULT_PORTS[parts.scheme]
        if self._fixture_hosts is not None:
            if host not in self._fixture_hosts:
                raise CollectionError(
                    ErrorKind.BLOCKED_ADDRESS, "Fixture mode is offline; this host is not a fixture."
                )
            return [self._fixture_hosts[host]]
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError) as exc:
            raise CollectionError(ErrorKind.DNS, "DNS lookup failed.") from exc
        addresses = list(dict.fromkeys(info[4][0] for info in infos))
        if not addresses:
            raise CollectionError(ErrorKind.DNS, "DNS lookup returned no addresses.")
        if not all(is_public_address(address) for address in addresses):
            raise CollectionError(
                ErrorKind.BLOCKED_ADDRESS, "Host resolves to a non-public address."
            )
        return [(address, port) for address in addresses]

    def _request(
        self, parts: SplitResult, *, accept: str, max_bytes: int, truncate: bool
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        addresses = self._addresses(parts)
        connection = _PinnedConnection(parts, addresses, self.settings.timeout_seconds)
        expired = threading.Event()

        def stop() -> None:
            expired.set()
            connection.abort()

        # Socket timeouts restart with every byte; this one bounds the whole exchange.
        timer = threading.Timer(self.settings.total_timeout_seconds, stop)
        timer.daemon = True
        timer.start()
        try:
            connection.request(
                "GET",
                _request_target(parts),
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": accept,
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            body = b""
            if 200 <= response.status < 300:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    if not truncate:
                        raise CollectionError(
                            ErrorKind.TOO_LARGE, f"Response exceeds {max_bytes} bytes."
                        )
                    body = body[:max_bytes]
                elif response.length:  # shorter than the announced Content-Length
                    raise CollectionError(ErrorKind.CONNECTION, "Response ended early.")
            if expired.is_set():
                raise TimeoutError
            return response.status, response.headers, body
        except CollectionError:
            if expired.is_set():
                raise CollectionError(ErrorKind.TIMEOUT, "Request took too long.") from None
            raise
        except Exception as exc:
            if expired.is_set() or isinstance(exc, TimeoutError):
                raise CollectionError(ErrorKind.TIMEOUT, "Request timed out.") from exc
            if isinstance(exc, ssl.SSLCertVerificationError):
                raise CollectionError(ErrorKind.TLS, "TLS certificate is not valid.") from exc
            if isinstance(exc, (OSError, http.client.HTTPException)):
                raise CollectionError(
                    ErrorKind.CONNECTION, f"Connection failed ({type(exc).__name__})."
                ) from exc
            raise
        finally:
            timer.cancel()
            connection.close()


class _PinnedConnection(http.client.HTTPConnection):
    """Connect to already-checked addresses while keeping the original host name."""

    def __init__(
        self, parts: SplitResult, addresses: list[tuple[str, int]], timeout: float
    ) -> None:
        host = parts.hostname or ""
        if not host.isascii():
            try:
                host = host.encode("idna").decode("ascii")
            except UnicodeError as exc:
                raise CollectionError(ErrorKind.BLOCKED_ADDRESS, "Host name is not valid.") from exc
        super().__init__(host, parts.port or _DEFAULT_PORTS[parts.scheme], timeout=timeout)
        self.default_port = _DEFAULT_PORTS[parts.scheme]  # omit it from the Host header
        self._tls = parts.scheme == "https"
        self._addresses = addresses
        self._live: socket.socket | None = None  # http.client drops self.sock early

    def connect(self) -> None:
        last_error: OSError | None = None
        for address in self._addresses:
            try:
                self.sock = self._live = socket.create_connection(address, self.timeout)
                break
            except OSError as exc:
                last_error = exc
        else:
            raise last_error or OSError("no address")
        if self._tls:
            self.sock = self._live = ssl.create_default_context().wrap_socket(
                self.sock, server_hostname=self.host, do_handshake_on_connect=False
            )
            self.sock.do_handshake()

    def abort(self) -> None:
        if self._live is not None:
            try:
                self._live.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass


def _request_target(parts: SplitResult) -> str:
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._")
    if parts.query:
        path += "?" + quote(parts.query, safe="/%:@!$&'()*+,;=~-._?[]|")
    return path


def _raise_for_status(status: int, headers: http.client.HTTPMessage) -> None:
    if 200 <= status < 300:
        return
    retry_after = _retry_after(headers.get("Retry-After"))
    message = f"Server returned HTTP {status}."
    if status == 429 or (status == 503 and retry_after is not None):
        raise CollectionError(ErrorKind.RATE_LIMITED, message, retry_after=retry_after)
    if status == 408:
        raise CollectionError(ErrorKind.TIMEOUT, message)
    if status >= 500:
        raise CollectionError(ErrorKind.SERVER_ERROR, message)
    if status in {401, 402, 403, 451}:
        raise CollectionError(ErrorKind.ACCESS_DENIED, message)
    if status in {404, 410}:
        raise CollectionError(ErrorKind.NOT_FOUND, message)
    raise CollectionError(ErrorKind.HTTP_ERROR, message)


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(min(int(value[:9]), 7 * 86400))
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None
    return min(max(seconds, 0.0), 7 * 86400.0)
