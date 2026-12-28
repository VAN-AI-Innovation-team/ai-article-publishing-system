"""Classified collection failures shared by feed, listing and full-text steps."""

from __future__ import annotations

from enum import Enum
from urllib.parse import urlsplit


class ErrorKind(str, Enum):
    """Why a request or an extraction failed. Values are stored in the error log."""

    # Temporary: a later attempt may succeed.
    TIMEOUT = "timeout"
    DNS = "dns"
    CONNECTION = "connection"
    SERVER_ERROR = "server_error"  # HTTP 5xx
    RATE_LIMITED = "rate_limited"  # HTTP 429, or 503 with Retry-After
    ROBOTS_UNAVAILABLE = "robots_unavailable"  # robots.txt could not be read

    # The server answered, and asking again will not help.
    ACCESS_DENIED = "access_denied"  # HTTP 401, 402, 403, 451
    NOT_FOUND = "not_found"  # HTTP 404, 410
    HTTP_ERROR = "http_error"
    TLS = "tls"
    PAYWALLED = "paywalled"  # the page itself says it is not free to read

    # Refused by our own rules.
    NOT_ELIGIBLE = "not_eligible"
    BLOCKED_ADDRESS = "blocked_address"
    HOST_NOT_ALLOWED = "host_not_allowed"
    UNSAFE_REDIRECT = "unsafe_redirect"
    TOO_MANY_REDIRECTS = "too_many_redirects"
    TOO_LARGE = "too_large"
    ROBOTS_DISALLOWED = "robots_disallowed"

    # The content was not what the settings describe.
    UNSUPPORTED_CONTENT = "unsupported_content"
    INVALID_FORMAT = "invalid_format"
    STRUCTURE_CHANGED = "structure_changed"  # a listing page no longer matches its rules
    EXTRACTION_FAILED = "extraction_failed"
    INVALID_ITEM = "invalid_item"

    UNSUPPORTED_METHOD = "unsupported_method"
    INVALID_CONFIG = "invalid_config"
    INTERNAL = "internal"  # unexpected bug; details are in the process log


TRANSIENT_KINDS = frozenset(
    {
        ErrorKind.TIMEOUT,
        ErrorKind.DNS,
        ErrorKind.CONNECTION,
        ErrorKind.SERVER_ERROR,
        ErrorKind.RATE_LIMITED,
        ErrorKind.ROBOTS_UNAVAILABLE,
    }
)


class CollectionError(Exception):
    """An expected, classified failure."""

    def __init__(
        self, kind: ErrorKind, message: str, *, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_after = retry_after

    @property
    def transient(self) -> bool:
        return self.kind in TRANSIENT_KINDS


def loggable_url(url: str | None) -> str:
    """Drop credentials, query and fragment, which may hold access keys."""

    if not url:
        return ""
    try:
        parts = urlsplit(url)
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{parts.hostname or ''}{port}{parts.path}"[:500]
    except ValueError:
        return "(malformed URL)"
