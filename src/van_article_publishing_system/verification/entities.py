"""Issue #16: find people and organisations in Korean and English text.

Word lists and patterns only: no model, no network. A match is ``certain`` when the
text itself shows what it is (a job title, a role word, an organisation suffix, or
the same name shown that way elsewhere). Anything that only looks like a name is
returned with ``certain=False`` so that callers can ask a person instead of guessing.
"""
from __future__ import annotations

import re

from .config import Lexicon
from .extract import HANGUL, JOSA, OBJECT, SUBJECT, TARGET, Token, overlaps, split_josa

_SURNAMES = ("김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진지엄채원천"
             "방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용")
_COMPOUND = ("남궁", "황보", "제갈", "선우", "독고", "사공")
_FULL = rf"(?:(?:{'|'.join(_COMPOUND)})[{HANGUL}]{{1,2}}|[{_SURNAMES}][{HANGUL}]{{1,2}})"
_JOSA = rf"(?P<josa>{'|'.join(JOSA)}|측은|측이)?(?![{HANGUL}])"
_AGE = r"(?:\s?\(\d{1,3}\))?"


def people(text: str, lexicon: Lexicon, known: tuple[Token, ...] = ()) -> list[Token]:
    """People in text order. ``value`` is ``(name, title)``; title may be empty.

    A one-syllable Korean name ("김 대표") or one-word English name ("Mayor Carter")
    is a surname only. ``known`` holds people already found in the surrounding text.
    """
    found = _korean_people(text, lexicon, known)
    taken = [(t.start, t.end) for t in found]
    found += [t for t in _english_people(text, lexicon, known) if not overlaps((t.start, t.end), taken)]
    return sorted(found, key=lambda t: t.start)


def organisations(text: str, lexicon: Lexicon, names: tuple[str, ...] = ()) -> list[Token]:
    """Known organisation names, then names ending in an organisation suffix."""
    found: list[Token] = []
    taken: list[tuple[int, int]] = []

    def add(match: re.Match) -> None:
        name = match["name"]  # dictionary names may be Latin: "Example Electronics"
        if not overlaps(match.span("name"), taken) and name not in lexicon.not_orgs:
            taken.append(match.span("name"))
            found.append(Token("org", *match.span("name"), name, (name,), match["josa"] or ""))

    end = rf"(?P<josa>{'|'.join(JOSA)}|측)?(?![{HANGUL}A-Za-z0-9])"
    for start, stop in _english_orgs(text, lexicon):
        taken.append((start, stop))
        name = text[start:stop]
        found.append(Token("org", start, stop, name, (name,), _josa_at(text, stop)))
    if names:
        listed = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        for match in re.finditer(rf"(?<![{HANGUL}A-Za-z0-9])(?P<name>{listed}){end}", text):
            add(match)
    suffixes = "|".join(map(re.escape, lexicon.org_suffixes))
    for match in re.finditer(
            rf"(?<![{HANGUL}A-Za-z0-9])(?P<name>[{HANGUL}A-Za-z0-9·&]{{2,15}}?(?:{suffixes})){end}", text):
        add(match)
    return sorted(found, key=lambda t: t.start)


def without_legal_form(name: str, lexicon: Lexicon) -> str:
    """ "Acme Corp." and "Acme Corporation" both become "Acme"."""
    words = name.replace(",", " ").split()
    while len(words) > 1 and words[-1].strip(".").casefold() in lexicon.english.legal_suffixes:
        words.pop()
    return " ".join(words)


def same_person(a: str, b: str) -> bool:
    """Equal, or one is only the surname of the other."""
    if a.isascii() and b.isascii():
        x, y = a.casefold().split(), b.casefold().split()
        return x == y or 1 in (len(x), len(y)) and x[-1:] == y[-1:]
    return a == b or 1 in (len(a), len(b)) and a[:1] == b[:1]


# --- Korean -------------------------------------------------------------------------


def _likely_name(name: str, lexicon: Lexicon) -> bool:
    given = name[2:] if name[:2] in _COMPOUND and len(name) > 2 else name[1:]
    return bool(given) and all(c in lexicon.name_syllables for c in given)


def _korean_people(text: str, lexicon: Lexicon, known: tuple[Token, ...]) -> list[Token]:
    titles, roles = ("|".join(map(re.escape, w)) for w in (lexicon.titles, lexicon.roles))
    long_name = rf"(?:(?:{'|'.join(_COMPOUND)})[{HANGUL}]{{1,2}}|[{_SURNAMES}][{HANGUL}]{{2}})"
    left = rf"(?<![{HANGUL}])"
    found: list[Token] = []
    taken: list[tuple[int, int]] = []

    def blocked(name: str) -> bool:
        return (name in lexicon.not_people or split_josa(name)[0] in lexicon.not_people
                or any(name.endswith(s) for s in lexicon.org_suffixes if len(s) > 1))

    def fit(match: re.Match) -> tuple[str, str]:
        """"남궁솔이" is 남궁솔 + 이, although four syllables would also fit."""
        name, josa = match["name"], match["josa"] or ""
        if len(name) == 4 and not josa and split_josa(name)[1] in SUBJECT | OBJECT:
            return split_josa(name)
        return name, josa

    def add(match: re.Match, title: str, certain: bool) -> None:
        name, josa = fit(match)
        start = match.start("name")
        if not overlaps((start, start + len(name)), taken):
            taken.append((start, start + len(name)))
            found.append(Token("person", start, start + len(name), name, (name, title), josa, certain))

    # 1. Job titles. "시장" also means market, so it needs a likely name.
    for index, pattern in enumerate((
            rf"{left}(?P<name>{_FULL})\s?(?:\(\d+\)\s?)?(?P<title>{titles}){_JOSA}",
            rf"{left}(?P<name>[{_SURNAMES}])\s(?P<title>{titles}){_JOSA}",
            rf"(?P<title>{titles})\s(?P<name>[{_SURNAMES}][{HANGUL}]{{2}}){_AGE}{_JOSA}",
            # "김가나 예시전자 대표": one organisation word between name and title
            rf"{left}(?P<name>[{_SURNAMES}][{HANGUL}]{{2}})\s[{HANGUL}A-Za-z0-9]{{2,15}}\s"
            rf"(?P<title>{titles}){_JOSA}")):
        for match in re.finditer(pattern, text):
            name = match["name"]
            if (blocked(name) or (index == 1 and name in "전현")
                    or (index == 3 and split_josa(name)[1] not in ("", "나", "로", "만"))):
                continue
            # "이 시장" is a surname only if such a person was named; else maybe "this market"
            likely = (any(t.value[0][0] == name and len(t.value[0]) > 1 and t.value[1] == match["title"] for t in (*known, *found))
                      if index == 1 else _likely_name(name, lexicon))
            if likely or index == 1 or index != 3 and match["title"] != "시장" and len(name) > 2:
                add(match, match["title"], likely and not (match["title"] == "시장" and len(name) == 2))

    # 2. The same full name, shown with a title or role elsewhere in the text.
    sure = {t.value[0] for t in (*known, *found) if t.certain}
    role_patterns = (
        rf"{left}(?P<title>{roles})\s(?P<name>{long_name}|[{_SURNAMES}][{HANGUL}]){_AGE}{_JOSA}",
        rf"{left}(?P<name>{_FULL}){_AGE}\s(?P<title>{roles}){_JOSA}")
    hits = [m for p in role_patterns for m in re.finditer(p, text)
            if not blocked(m["name"]) and _likely_name(fit(m)[0], lexicon)]
    sure |= {fit(m)[0] for m in hits if len(m["name"]) > 2 and m["name"][-1] not in lexicon.noun_endings}
    for match in hits:
        # Two syllables after a role word may be a common noun ("작가 지원").
        title = "" if match["title"] in ("씨", "군", "양") else match["title"]
        add(match, title, fit(match)[0] in sure or match["title"] == "씨")
    seen = sure | {t.value[0] for t in known} | {fit(m)[0] for m in hits}
    listed = "|".join(re.escape(n) for n in sorted(seen, key=len, reverse=True)
                      if len(n) > 2 and not n.isascii())
    if listed:
        for match in re.finditer(rf"{left}(?P<name>{listed}){_AGE}{_JOSA}", text):
            add(match, "", match["name"] in sure)

    # 3. Only the shape of a name and a particle: worth asking about, not proof.
    for match in re.finditer(rf"{left}(?P<name>{long_name}){_AGE}{_JOSA}", text):
        if (match["josa"] in SUBJECT | OBJECT | TARGET and split_josa(match["name"] + match["josa"])[1]
                and match["name"][-1] not in lexicon.noun_endings
                and not (match["name"][-1] in "하되" and match["josa"] == "는")  # 성장하는
                and _likely_name(match["name"], lexicon) and not blocked(match["name"])):
            add(match, "", False)
    return found


# --- English -------------------------------------------------------------------------

_CAP = r"(?:[A-Z]\.|[A-Z][A-Za-z]*(?:['’-][A-Z]?[a-z]+)*)"
_RUN = re.compile(rf"(?<![A-Za-z0-9]){_CAP}(?: (?:& )?{_CAP})*(?![0-9])")


def _runs(text: str) -> list[list[tuple[int, int, str]]]:
    """Runs of capitalised words, each word with its position."""
    result = []
    for run in _RUN.finditer(text):
        words = []
        for word in re.finditer(_CAP, run.group()):
            value = re.sub(r"['’]s$", "", word.group())
            words.append((run.start() + word.start(), run.start() + word.start() + len(value), value))
            if value != word.group():  # a possessive ends the name: "Acme Bank's John Doe"
                result.append(words)
                words = []
        if words:
            result.append(words)
    return result


def _headline(text: str) -> bool:
    words = [w for w in re.findall(r"[A-Za-z]+", text) if len(w) > 3]
    return len(words) > 3 and sum(w[0].isupper() for w in words) / len(words) > 0.7


def _english_orgs(text: str, lexicon: Lexicon) -> list[tuple[int, int]]:
    english, found = lexicon.english, []
    heads = "|".join(sorted(map(re.escape, english.org_heads), key=len, reverse=True))
    for match in re.finditer(rf"\b(?i:{heads}) of (?:the )?{_CAP}(?:(?:,? and|\s&)? {_CAP})*", text):
        if match.group()[0].isupper():
            end = len(re.sub(r"['’]s$", "", match.group()).rstrip("."))
            found.append((match.start(), match.start() + end))
    for run in _runs(text):
        run = _strip_openers(run, lexicon)
        start = 0
        for i, (_, end, word) in enumerate(run):
            if word.strip(".").casefold() not in english.org_suffixes:
                continue
            following = run[i + 1][2].strip(".").casefold() if i + 1 < len(run) else ""
            if following in english.org_suffixes or following in english.not_names:
                continue  # "Acme Holdings Inc.", "Union Station"
            name = run[start:i + 1]
            # "Mayor John Carter Group": a title starts a person, not a company
            if len(name) > 1 and not all(w.casefold() in english.not_names for *_, w in name[:-1]):
                stop = end + (text[end:end + 1] == "." and word.casefold() in ("inc", "corp", "ltd", "co"))
                if not overlaps((name[0][0], stop), found):
                    found.append((name[0][0], stop))
            start = i + 1
    return found


def _strip_openers(run, lexicon: Lexicon):
    """Drop sentence-initial words that are capitalised only by position."""
    while run and run[0][2].casefold() in lexicon.english.openers:
        run = run[1:]
    return run


def _english_people(text: str, lexicon: Lexicon, known: tuple[Token, ...]) -> list[Token]:
    english = lexicon.english
    if not re.search(r"[A-Z][a-z]", text):
        return []
    orgs, headline = _english_orgs(text, lexicon), _headline(text)
    titles = "|".join(re.escape(t).replace(r"\ ", r"\s") for t in english.titles)
    before = re.compile(rf"(?<![A-Za-z])(?P<title>(?i:{titles}))\.?\s$")
    after = re.compile(rf"(?:,?\s\(?\d{{1,3}}\)?,|,\s(?:(?:the|a|an|its|their|his|her)\s)?"
                       rf"(?:[a-z'’-]+\s){{0,3}}?(?P<title>{titles})\b)")
    speech = "|".join(map(re.escape, english.speech))
    found: list[Token] = []

    def add(words, title, certain):
        start, end = words[0][0], words[-1][1]
        name = text[start:end]
        title = "" if title.casefold().strip(".") in english.courtesy else title.casefold()
        found.append(Token("person", start, end, name, (name, title), _josa_at(text, end), certain))

    for run in _runs(text):
        if len(run) > 40:  # not prose; also keeps hostile input from being slow
            continue
        run = _strip_openers([w for w in run if not overlaps(w[:2], orgs)], lexicon)
        title = ""
        while run:  # "Former Mayor John Carter": continue after the last title word
            lead = " ".join(w[2] for w in run).casefold()
            hit = next((t for t in english.titles if re.match(rf"{re.escape(t)}\.?(?:\s|$)", lead)), None)
            inner = None if hit else next((i for i in range(1, len(run)) if any(
                re.match(rf"{re.escape(t)}\.?\s", " ".join(w[2] for w in run[i:]).casefold())
                for t in english.titles)), None)
            if hit:
                title, run = hit, run[len(hit.split()):]
            elif inner and run[0][2].casefold() not in english.given_names:
                run = run[inner:]
            else:
                break
        if not run:
            continue
        if not title and (match := before.search(text[:run[0][0]])):
            title = match["title"]
        first = run[0][2].casefold()
        size = 2 if headline else 3
        if len(run) > 1 and len(run[1][2].strip(".")) == 1:
            size = 3  # middle initial
        name = run[:size]
        # In a headline the words after the name are capitalised too: "John Carter Opens New Library"
        if any(w.casefold().strip(".") in english.not_names for *_, w in (name if headline else run)):
            continue
        if len(run) > 3 and not headline:
            continue
        follow = after.match(text, name[-1][1])
        speaks = re.match(rf"\s(?:{speech})\b", text[name[-1][1]:]) or re.search(
            rf"\b(?:{speech})\s$", text[:name[0][0]])
        if title:
            add(name, title, not headline or first in english.given_names)
        elif len(name) > 1 and (first in english.given_names or follow):
            add(name, (follow and follow["title"]) or "", not headline or bool(follow))
        elif len(name) > 1 and speaks:
            add(name, "", False)  # "Acme Robotics said" looks the same as a person
    # A surname alone, after the full name appeared
    surnames = {t.value[0].split()[-1] for t in (*known, *found)
                if t.certain and t.text.isascii() and " " in t.value[0]}
    taken = [(t.start, t.end) for t in found] + orgs
    for run in _runs(text):
        run = _strip_openers(run, lexicon)
        if len(run) == 1 and run[0][2] in surnames and not overlaps(run[0][:2], taken):
            add(run, "", True)
    return found


def _josa_at(text: str, end: int) -> str:
    match = re.match(rf"(?:{'|'.join(JOSA)}|측은|측이)(?![{HANGUL}])", text[end:])
    return match.group() if match else ""
