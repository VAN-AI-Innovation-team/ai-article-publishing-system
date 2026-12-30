"""Read publication times without inventing missing parts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import re

_DATE_ONLY = re.compile(r"^\d{4}[-./]\s?\d{1,2}[-./]\s?\d{1,2}\.?$|^\d{8}$")


def parse_utc_offset(value: str) -> timezone:
    """Read ``+09:00`` style offsets. Zone names are avoided: Windows has no zone data."""

    match = re.fullmatch(r"([+-])(\d{2}):(\d{2})", value)
    if match is None or int(match[2]) > 14 or int(match[3]) > 59:
        raise ValueError("UTC offset must look like '+09:00'.")
    delta = timedelta(hours=int(match[2]), minutes=int(match[3]))
    return timezone(-delta if match[1] == "-" else delta)


def parse_published(
    value: str | None, *, naive_offset: timezone | None = None, date_format: str | None = None
) -> datetime | None:
    """Return a timezone-aware time, or None when the text does not establish one.

    A date without a time, or a time whose zone is unknown and not configured,
    gives None. Callers keep the original text.
    """

    text = (value or "").strip()
    if not text:
        return None
    parsed: datetime | None = None
    if date_format is not None:
        # strptime silently supplies 1900-01-01 for a clock without a date.
        codes = set(re.findall(r"%([A-Za-z])", date_format.replace("%%", "")))
        date_known = (
            (codes & {"Y", "y"} and ("j" in codes or ("d" in codes and codes & {"m", "b", "B"})))
            or {"G", "V", "u"} <= codes
        )
        if not date_known or not ("H" in codes or {"I", "p"} <= codes):
            return None
        try:
            parsed = datetime.strptime(text, date_format)
        except ValueError:
            pass
    if parsed is None:
        if _DATE_ONLY.match(text):
            return None
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = parsedate_to_datetime(text)
            except (ValueError, TypeError, IndexError, OverflowError):
                return None
            if ":" not in text:
                return None
            if parsed.tzinfo is None:
                zone = text.rsplit(None, 1)[-1].upper()
                if zone == "-0000":
                    parsed = parsed.replace(tzinfo=timezone.utc)
                elif zone == "KST":
                    parsed = parsed.replace(tzinfo=timezone(timedelta(hours=9)))
                elif zone.isalpha():  # a named zone we cannot place; do not guess
                    return None
    if parsed.utcoffset() is None:
        if naive_offset is None:
            return None
        parsed = parsed.replace(tzinfo=naive_offset)
    try:
        parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None
    return parsed
