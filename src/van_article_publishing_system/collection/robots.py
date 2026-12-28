"""robots.txt rules following RFC 9309.

``urllib.robotparser`` ignores ``*`` and ``$`` inside paths and uses the first
matching rule instead of the most specific one, so it can allow paths that a
site has disallowed. This parser covers those cases without regular
expressions, so a hostile robots.txt cannot cause slow matching.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote, unquote


@dataclass(frozen=True, slots=True)
class RobotsRules:
    """The rules that apply to one user agent on one origin."""

    rules: tuple[tuple[bool, str], ...] = ()  # (allowed, pattern)
    crawl_delay: float | None = None

    def allows(self, path: str) -> bool:
        path = _normalize(path or "/")
        best_length = -1
        allowed = True
        for rule_allows, pattern in self.rules:
            if not _matches(pattern, path):
                continue
            length = len(pattern)
            if length > best_length or (length == best_length and rule_allows):
                best_length, allowed = length, rule_allows
        return allowed


ALLOW_ALL = RobotsRules()
DISALLOW_ALL = RobotsRules(rules=((False, "/"),))


def parse_robots(text: str, user_agent: str) -> RobotsRules:
    """Return the rules of the groups naming ``user_agent``, else the ``*`` groups."""

    product = user_agent.split("/", 1)[0].strip().lower()
    groups: list[tuple[set[str], list[tuple[bool, str]], list[float]]] = []
    reading_agents = False

    for raw_line in text.lstrip("\ufeff").splitlines():
        field, separator, value = raw_line.split("#", 1)[0].partition(":")
        if not separator:
            continue
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if not reading_agents:
                groups.append((set(), [], []))
                reading_agents = True
            groups[-1][0].add(value.split("/", 1)[0].strip().lower())
        elif field in {"allow", "disallow", "crawl-delay"}:
            reading_agents = False
            if not groups:
                continue
            if field == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                if 0 <= delay < float("inf"):
                    groups[-1][2].append(delay)
            elif value:  # an empty Disallow means "nothing is disallowed"
                groups[-1][1].append((field == "allow", _normalize(value)))

    chosen = [group for group in groups if product in group[0]]
    if not chosen:
        chosen = [group for group in groups if "*" in group[0]]
    delays = [delay for group in chosen for delay in group[2]]
    return RobotsRules(
        rules=tuple(rule for group in chosen for rule in group[1]),
        crawl_delay=max(delays) if delays else None,
    )


def _normalize(value: str) -> str:
    # Compare "/뉴스" and "/%EB%89%B4..." as equal, but keep encoded slashes distinct.
    pieces = value.replace("%2f", "%2F").split("%2F")
    return "%2F".join(quote(unquote(piece), safe="/*$?=&:@!'()+,;~-._%") for piece in pieces)


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    segments = (pattern[:-1] if anchored else pattern).split("*")
    if not path.startswith(segments[0]):
        return False
    position = len(segments[0])
    if len(segments) == 1:
        return not anchored or position == len(path)
    for segment in segments[1:-1]:
        found = path.find(segment, position)
        if found < 0:
            return False
        position = found + len(segment)
    last = segments[-1]
    if anchored:
        return len(path) - len(last) >= position and path.endswith(last)
    return path.find(last, position) >= 0
