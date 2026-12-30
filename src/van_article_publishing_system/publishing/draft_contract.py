"""Opt-in support for a narrow JSON draft contract. No CMS defaults."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping
from urllib.parse import urlsplit

from van_article_publishing_system.editorial.review_query import timestamp, web_url

from .metadata import Metadata


class ContractError(ValueError):
    """Safe preflight failure. Never include configuration or article values."""


_BASE = {"title", "body", "category", "status"}
_IMAGE = {"thumbnail.url", "thumbnail.caption", "thumbnail.credit", "thumbnail.alt"}
_SUPPORTED = _BASE | _IMAGE | {"lead", "summary", "tags", "sources"}
_RESERVED_HEADERS = {"host", "content-length", "transfer-encoding", "connection",
                     "content-type", "accept", "accept-encoding", "expect", "upgrade",
                     "proxy-authorization", "cookie", "x-http-method-override"}


def _name(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", value)


def _positive(value):
    return type(value) is int and value > 0


def _distinct_names(names):
    return (all(_name(v) for v in names)
            and len({v.lower() for v in names}) == len(names))


@dataclass(frozen=True, kw_only=True, repr=False)
class DraftContract:
    """Only for confirmed draft-only POSTs with a literal 'draft' state both ways."""

    confirmed_draft_only: bool
    endpoint: str
    auth_header: str
    key_header: str
    fields: Mapping[str, str]
    required: frozenset[str]
    categories: Mapping[str, str | int]
    response_id: str
    response_status: str
    timeout: float
    source_fields: Mapping[str, str] | None = None
    tag_limits: tuple[int, int] | None = None  # maximum count, characters per tag
    allowed_tags: frozenset[str] | None = None  # None means confirmed free text
    rejected_statuses: frozenset[int] = frozenset()  # confirmed no write

    def __post_init__(self):
        if self.confirmed_draft_only is not True:
            raise ContractError("Confirmed draft-only contract required")
        if (not isinstance(self.endpoint, str) or not self.endpoint.isascii()
                or re.search(r"[\x00-\x20\x7f\\?#@]", self.endpoint)):
            raise ContractError("Invalid draft endpoint")
        try:
            url = urlsplit(self.endpoint)
            valid = (url.scheme == "https" and url.hostname and url.port != 0
                     and not url.netloc.endswith(":") and url.path.startswith("/")
                     and not url.path.startswith("//") and "publish" not in url.path.lower().split("/"))
        except ValueError:
            valid = False
        if not valid or type(self.timeout) not in (int, float) or not 0 < self.timeout <= 120:
            raise ContractError("Invalid draft endpoint or timeout")
        headers = (self.auth_header, self.key_header)
        if (not all(_name(h) and h.lower() not in _RESERVED_HEADERS for h in headers)
                or self.auth_header.lower() == self.key_header.lower()):
            raise ContractError("Distinct authentication and idempotency headers required")
        if (not _name(self.response_id) or not _name(self.response_status)
                or self.response_id.lower() == self.response_status.lower()
                or not isinstance(self.rejected_statuses, frozenset)
                or any(type(s) is not int or s not in (400, 401, 403, 422)
                       for s in self.rejected_statuses)):
            raise ContractError("Invalid response contract")
        if not isinstance(self.fields, Mapping) or not isinstance(self.categories, Mapping):
            raise ContractError("Field and category maps required")
        # Freeze caller-owned maps, including between preflight and a retry.
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))
        object.__setattr__(self, "categories", MappingProxyType(dict(self.categories)))
        fields = set(self.fields)
        if (not _BASE <= fields <= _SUPPORTED or not isinstance(self.required, frozenset)
                or not self.required <= fields or not _distinct_names(self.fields.values())
                or any("publish" in v.lower() for v in self.fields.values())
                or (fields & _IMAGE and not _IMAGE <= fields)):
            raise ContractError("Missing, conflicting or unsupported draft fields")
        if "sources" in fields:
            if (not isinstance(self.source_fields, Mapping) or not self.source_fields
                    or not self.source_fields.keys() <= {"name", "url", "published_at"}
                    or not _distinct_names(self.source_fields.values())):
                raise ContractError("Explicit public source fields required")
            object.__setattr__(self, "source_fields", MappingProxyType(dict(self.source_fields)))
        elif self.source_fields is not None:
            raise ContractError("No source field configured")
        if not self.categories or any(
            not isinstance(k, str) or not k.strip() or not (
                _positive(v) or isinstance(v, str) and re.fullmatch(r"[\w.-]+", v)
            ) for k, v in self.categories.items()
        ):
            raise ContractError("Explicit category codes required")
        if "tags" in fields:
            if (not isinstance(self.tag_limits, tuple) or len(self.tag_limits) != 2
                    or not all(map(_positive, self.tag_limits))
                    or self.allowed_tags is not None and (
                        not isinstance(self.allowed_tags, frozenset)
                        or not all(isinstance(t, str) and t.strip() for t in self.allowed_tags))):
                raise ContractError("Invalid tag rules")
        elif self.tag_limits is not None or self.allowed_tags is not None:
            raise ContractError("No tag field configured")

    @property
    def target(self) -> str:
        # A mock receipt or a different key namespace cannot settle this request.
        identity = (self.endpoint, self.key_header.lower(), self.auth_header.lower(),
                    self.response_id, self.response_status)
        return hashlib.sha256(repr(identity).encode()).hexdigest()

    @staticmethod
    def valid_id(value) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value))

    def project(self, payload: dict, metadata: Metadata) -> dict:
        """Translate only public, reviewed values. Never reuse a demo section ID."""
        if payload.get("status") != "draft" or metadata.category not in self.categories:
            raise ContractError("Draft status and mapped category required")
        values = {"status": "draft", "category": self.categories[metadata.category]}
        for name in ("title", "body", "lead", "summary"):
            if name in self.fields:
                text = payload.get(name)
                if not isinstance(text, str) or not text.strip():
                    raise ContractError("Draft text required")
                values[name] = text
        if metadata.tags:
            if self.tag_limits is None:
                raise ContractError("Tags are unsupported")
            count, length = self.tag_limits
            if (len(metadata.tags) > count or any(len(t) > length for t in metadata.tags)
                    or self.allowed_tags is not None and not self.allowed_tags.issuperset(metadata.tags)):
                raise ContractError("Tags outside confirmed limits")
            values["tags"] = list(metadata.tags)
        image = metadata.thumbnail
        if image:
            if (not _IMAGE <= self.fields.keys() or not image.confirmed_by or not image.source
                    or "?" in image.url):
                raise ContractError("Unsupported or unverified thumbnail")
            values.update({"thumbnail.url": image.url, "thumbnail.caption": image.caption,
                           "thumbnail.credit": image.credit, "thumbnail.alt": image.alt})
        if self.source_fields:
            sources = payload.get("sources")
            if not isinstance(sources, list) or not sources:
                raise ContractError("Source attribution required")
            values["sources"] = [self._source(source) for source in sources]
        if not self.required <= values.keys():
            raise ContractError("Missing required draft metadata")
        return {self.fields[name]: value for name, value in values.items()}

    def _source(self, source):
        result = {}
        for name, field in self.source_fields.items():
            text = source.get(name) if isinstance(source, dict) else None
            if (not isinstance(text, str) or not text.strip()
                    or name == "url" and (not web_url(text) or "?" in text or "#" in text)
                    or name == "published_at" and not timestamp(text)):
                raise ContractError("Unsupported source attribution")
            result[field] = text
        return result
