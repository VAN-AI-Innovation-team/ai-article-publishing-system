"""Explicitly configured draft delivery only. Never loaded by the demo."""
from __future__ import annotations

import json
import re
from contextlib import closing
from http.client import HTTPSConnection
from typing import Callable
from urllib.parse import urlsplit

from van_article_publishing_system.editorial.workspace import Workspace

from .draft_contract import ContractError, DraftContract
from .draft_upload import DraftReceipt, DraftUploader, TransportError

_MAX_REPLY = 64 * 1024


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous response")
    return result


class _DraftPost:
    """One attempt, no redirects, proxy, automatic retries or raw error output."""

    def __init__(self, contract: DraftContract, credential: Callable[[], str]):
        self.contract = contract
        self.credential = credential

    def create_draft(self, payload: dict, *, idempotency_key: str) -> DraftReceipt:
        c = self.contract
        if (payload.get(c.fields["status"]) != "draft"
                or not payload.keys() <= set(c.fields.values())):
            raise TransportError("request", rejected=True)
        try:
            secret = self.credential()
            if not isinstance(secret, str) or not secret.strip() or not re.fullmatch(r"[ -~]+", secret):
                raise ValueError
        except Exception:
            raise TransportError("authentication", rejected=True) from None

        url = urlsplit(c.endpoint)
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   c.auth_header: secret, c.key_header: idempotency_key}
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        try:
            with closing(HTTPSConnection(url.hostname, url.port, timeout=c.timeout)) as connection:
                connection.set_debuglevel(0)
                connection.request("POST", url.path, body, headers)
                response = connection.getresponse()
                if response.status in c.rejected_statuses:
                    code = "authentication" if response.status in (401, 403) else "request"
                    raise TransportError(code, rejected=True)
                if (response.status not in (200, 201)
                        or response.headers.get_content_type() != "application/json"):
                    raise TransportError("response")
                raw = response.read(_MAX_REPLY + 1)
                if len(raw) > _MAX_REPLY or response.length:
                    raise TransportError("response")
            reply = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
            identifier = reply[c.response_id]
            if (reply[c.response_status] != "draft" or not c.valid_id(identifier)
                    or secret.split()[-1] in identifier):
                raise TransportError("response")
            return DraftReceipt(identifier, simulated=False)
        except TransportError:
            raise
        except Exception:
            raise TransportError("response") from None


class HttpDraftUploader(DraftUploader):
    """Use the existing approval policy before external conversion."""

    def __init__(self, workspace: Workspace, contract: DraftContract, credential: Callable[[], str]):
        if not isinstance(contract, DraftContract) or not callable(credential):
            raise ContractError("Draft contract and credential provider required")
        super().__init__(workspace, _DraftPost(contract, credential), contract)
