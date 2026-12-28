"""Find numbers, dates, quotes, people and organisations in Korean news text.

Regular expressions and word lists only: no model, no network. Offsets always
refer to the text passed in. English numbers and dates are recognised so that a
Korean draft can be compared with an English source.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re

from .config import Lexicon

HANGUL = "가-힣"
JOSA = ("으로부터", "에게서", "이라고", "에서는", "에서도", "으로는", "이라는", "까지", "부터", "에게", "께서",
        "에서", "에는", "에도", "으로", "라고", "라는", "이나", "처럼", "보다", "마다", "조차", "만", "은",
        "는", "이", "가", "을", "를", "의", "에", "와", "과", "도", "로", "나")
SUBJECT = frozenset(("은", "는", "이", "가", "께서"))
OBJECT = frozenset(("을", "를"))
TARGET = frozenset(("에게", "에게서"))
_AFTER_FINAL = frozenset(("은", "이", "을", "과", "으로", "이라고", "이라는", "이나", "으로부터", "으로는"))
_AFTER_VOWEL = frozenset(("는", "가", "를", "와", "로", "라고", "라는", "나"))


def final_consonant(char: str) -> int | None:
    """Jongseong index of a Hangul syllable (0 = none), or None if not Hangul."""
    code = ord(char) - 0xAC00
    return code % 28 if 0 <= code < 11172 else None


def split_josa(token: str) -> tuple[str, str]:
    """Split a trailing particle, checking that it fits the preceding syllable."""
    for josa in JOSA:
        stem = token[:-len(josa)]
        if len(stem) < 2 or not token.endswith(josa):
            continue
        final = final_consonant(stem[-1])
        if final is not None:
            if josa in _AFTER_FINAL and final == 0:
                continue
            if josa in ("으로", "으로부터", "으로는") and final == 8:
                continue
            if josa in _AFTER_VOWEL and final and not (josa == "로" and final == 8):
                continue
        return stem, josa
    return token, ""


@dataclass(frozen=True, slots=True)
class Token:
    kind: str  # number, date, time, quote, person, org
    start: int
    end: int
    text: str
    value: tuple = ()
    josa: str = ""


# --- quotes -----------------------------------------------------------------

_DOUBLE = re.compile(r'“([^“”\n]+)”|"([^"\n]+)"|「([^」\n]+)」|『([^』\n]+)』')
_SINGLE = re.compile(r"‘([^‘’\n]+)’|(?<![A-Za-z0-9])'(?!\d\d\s?년)([^'\n]+)'(?![A-Za-z])")


def quotes(text: str) -> list[Token]:
    """Direct quotes (value ``double``) and emphasis quotes (``single``)."""
    found = []
    for pattern, kind in ((_DOUBLE, "double"), (_SINGLE, "single")):
        for match in pattern.finditer(text):
            inner = next(i for i in range(1, pattern.groups + 1) if match.group(i) is not None)
            if kind == "single" and any(q.start <= match.start() < q.end for q in found):
                continue
            found.append(Token("quote", match.start(), match.end(), match.group(inner), (kind,)))
    return sorted(found, key=lambda t: t.start)


def unbalanced_quotes(text: str) -> bool:
    return text.count('"') % 2 == 1 or text.count("“") != text.count("”")


def squash(text: str) -> str:
    """Normalise only typography (spaces and quote glyphs), never words."""
    text = re.sub(r"[“”„«»]", '"', text)
    text = re.sub(r"[‘’`]", "'", text)
    return re.sub(r"\s+", " ", text).strip()


# --- dates and times ----------------------------------------------------------

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_MONTH_EN = (r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
             r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b\.?")
_DURATION = r"(?!\s?(?:간|동안|만에|째|치|차|분|이내|안에|내에|넘게|이상|이하|정도|가량))"
_DATE_PATTERNS = tuple((re.compile(p), order) for p, order in (
    (r"(?<!\d)(\d{4})\s?년\s?(\d{1,2})\s?월\s?(\d{1,2})\s?일", "ymd"),
    (r"['’‘](\d{2})\s?년\s?(\d{1,2})\s?월\s?(\d{1,2})\s?일", "ymd"),
    (r"(?<!\d)(\d{4})\s?년\s?(\d{1,2})\s?월", "ym"),
    (r"['’‘](\d{2})\s?년\s?(\d{1,2})\s?월", "ym"),
    (r"(?<![\d-])(\d{4})(?:-|\.\s?|/)(\d{1,2})(?:-|\.\s?|/)(\d{1,2})(?![\d-])\.?", "ymd"),
    (r"(?<!\d)(\d{4})\s?년(?!간|\s?동안|\s?만에)", "y"),
    (r"['’‘](\d{2})\s?년", "y"),
    (r"(?<!\d)(\d{1,2})월\s?(\d{1,2})\s?일", "md"),
    (r"(?<!\d)(\d{1,2})월\s?(\d{1,2})(?=\s?[~∼〜–-]\s?\d{1,2}일)", "md"),
    (r"(?<!\d)(\d{1,2})월(?!\s?(?:\d|간))", "m"),
    (r"(?<![\d.])(\d{1,2})(?=\s?[~∼〜–-]\s?\d{1,2}일" + _DURATION + ")", "d"),
    (r"(?<![\d.])(\d{1,2})일" + _DURATION, "d"),
    (r"\b" + _MONTH_EN + r"\s(\d{1,2})(?:st|nd|rd|th)?,?\s(\d{4})\b", "Mdy"),
    (r"\b(\d{1,2})\s" + _MONTH_EN + r"\s(\d{4})\b", "dMy"),
    (r"\b" + _MONTH_EN + r"\s(\d{1,2})(?:st|nd|rd|th)?\b(?!,?\s?\d)", "Md"),
    (r"\b" + _MONTH_EN + r"\s(\d{4})\b", "My"),
))
_TIME = re.compile(r"(?:(오전|오후|낮|밤|새벽|저녁)\s?)?(?<!\d)(\d{1,2})시(?!간|즌|장|민|도|내|설|스)"
                   r"(?:\s?(\d{1,2})분|\s?(반))?|(?<![\d:])(\d{1,2}):(\d{2})(?![\d:])")


def _dates(text: str, taken: list[tuple[int, int]]) -> list[Token]:
    found = []
    for pattern, order in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            if _overlaps(match.span(), taken):
                continue
            parts = {"y": None, "m": None, "d": None}
            for key, raw in zip(order, match.groups()):
                parts[key.lower()] = _MONTHS[raw[:3].lower()] if key == "M" else int(raw)
            if parts["y"] is not None and parts["y"] < 100:
                parts["y"] += 2000
            if not (1 <= (parts["m"] or 1) <= 12 and 1 <= (parts["d"] or 1) <= 31):
                continue
            taken.append(match.span())
            found.append(Token("date", *match.span(), match.group(),
                               (parts["y"], parts["m"], parts["d"])))
    # "12월 15~17일": the later day belongs to the month before it.
    found.sort(key=lambda t: t.start)
    for i, token in enumerate(found[1:], 1):
        before = found[i - 1]
        gap = text[before.end:token.start].strip()
        if gap in ("~", "∼", "〜", "–", "-") and token.value[1] is None and before.value[1]:
            found[i] = Token("date", token.start, token.end, token.text,
                             (before.value[0], before.value[1], token.value[2]))
    return found


def _times(text: str, taken: list[tuple[int, int]]) -> list[Token]:
    found = []
    for match in _TIME.finditer(text):
        if _overlaps(match.span(), taken):
            continue
        half, hour, minute, ban, hour24, minute24 = match.groups()
        h = int(hour or hour24)
        m = int(minute or minute24 or (30 if ban else 0))
        if h > 24 or m > 59:
            continue
        if half in ("오후", "저녁", "밤", "낮") and h < 12 and not (half == "낮" and h > 6):
            h += 12
        if half in ("오전", "새벽", "밤") and h == 12:
            h = 0
        taken.append(match.span())
        found.append(Token("time", *match.span(), match.group(), (h, m, bool(half or hour24))))
    return found


# --- numbers --------------------------------------------------------------------

_SMALL = {"십": 10, "백": 100, "천": 1000}
_BIG = {"만": 10**4, "억": 10**8, "조": 10**12}
_ENGLISH = {"thousand": 10**3, "million": 10**6, "billion": 10**9, "trillion": 10**12,
            "bn": 10**9, "mn": 10**6}
_UNITS = {
    "퍼센트포인트": "%p", "%포인트": "%p", "%p": "%p", "%P": "%p", "포인트": "포인트",
    "퍼센트": "%", "프로": "%", "%": "%", "％": "%", "percent": "%",
    "원": "원", "won": "원", "달러": "달러", "dollars": "달러", "유로": "유로", "euros": "유로",
    "엔": "엔", "위안": "위안", "파운드": "파운드",
    "명": "명", "인": "명", "people": "명", "employees": "명", "workers": "명",
    "개월": "개월", "months": "개월", "개국": "개국", "개사": "개사", "개": "개", "곳": "곳",
    "건": "건", "대": "대", "척": "척", "채": "채", "가구": "가구", "세대": "가구", "마리": "마리",
    "권": "권", "장": "장", "편": "편", "표": "표", "석": "석", "점": "점", "배": "배", "차례": "회",
    "번": "번", "번째": "번째", "회": "회", "차": "차", "위": "위", "호": "호",
    "년": "년", "years": "년", "주": "주", "weeks": "주", "일": "일", "days": "일", "시간": "시간",
    "hours": "시간", "분기": "분기", "분": "분", "minutes": "분", "초": "초", "살": "세", "세": "세",
    "톤": "톤", "kg": "kg", "킬로그램": "kg", "g": "g", "그램": "g", "km": "km", "킬로미터": "km",
    "m": "m", "미터": "m", "cm": "cm", "㎡": "㎡", "제곱미터": "㎡", "평": "평", "층": "층",
    "GW": "GW", "MW": "MW", "GWh": "GWh", "MWh": "MWh", "도": "도",
}
_UNIT = "|".join(re.escape(u) + (r"\b" if u.isascii() and u.isalpha() else "")
                 for u in sorted(_UNITS, key=len, reverse=True))
_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_MULT = r"(?:[십백천]?(?:만(?!큼|에\s)|억|조(?!각|항|치|사))|[십백천])"
_CHAIN = rf"{_NUM}(?:\s?{_MULT}(?:\s?{_NUM}(?!\s?[년월일]|\d))?)*"
_NUMBER = re.compile(
    rf"(?P<pre>약|최소|최대|최고|총|제)?\s?(?P<cur>US\$|\$|₩|€|¥|£)?\s?"
    rf"(?<![A-Za-z\d.])(?P<num>{_CHAIN})(?P<yeo>\s?여)?"
    rf"(?:\s?(?P<eng>thousand|million|billion|trillion|bn|mn)\b)?\s?(?P<unit>{_UNIT})?"
    rf"(?P<dae>대(?=로|의|에|를|가|는|다|까지|[^{HANGUL}]|$))?(?:\s?(?P<post>이상|이하|미만|초과|가량|정도|안팎|쯤|넘))?")
_CURRENCY = {"US$": "달러", "$": "달러", "₩": "원", "€": "유로", "¥": "엔", "£": "파운드"}
_NATIVE = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8,
           "아홉": 9, "열": 10}
_COUNTERS = "명|곳|개월|개국|개사|개|건|차례|번째|번|배|살|대|척|채|가지|마리"
_NATIVE_RE = re.compile(rf"(?<![{HANGUL}\d])(?:(열)\s?)?({'|'.join(_NATIVE)})\s?({_COUNTERS})(?=[^{HANGUL}]|$|"
                        rf"{'|'.join(JOSA)}|씩|째)")
_SINO = {c: i for i, c in enumerate("일이삼사오육칠팔구", 1)}
_SINO_RE = re.compile(r"(?<![가-힣\d])(수)?([일이삼사오육칠팔구십백천만억조]*[십백천만억조])\s?"
                      r"(원|달러|명|유로|엔|개|건|가구|톤)")
_QUALIFIER = {"약": "~", "여": "~", "대": "~", "가량": "~", "정도": "~", "안팎": "~", "쯤": "~",
              "이상": ">=", "최소": ">=", "이하": "<=", "최대": "<=", "미만": "<", "초과": ">", "넘": ">"}


def _parse_digits(raw: str) -> Decimal:
    total = group = Decimal(0)
    for number, mult in re.findall(rf"({_NUM})\s?([십백천]?[만억조]|[십백천])?", raw):
        value = Decimal(number.replace(",", ""))
        big = None
        for char in mult:
            if char in _SMALL:
                value *= _SMALL[char]
            else:
                big = _BIG[char]
        group += value
        if big:
            total += group * big
            group = Decimal(0)
    return total + group


def _parse_sino(raw: str) -> Decimal:
    total = group = digit = 0
    for char in raw:
        if char in _SINO:
            digit = _SINO[char]
        elif char in _SMALL:
            group += (digit or 1) * _SMALL[char]
            digit = 0
        else:
            total += (group + digit or 1) * _BIG[char]
            group = digit = 0
    return Decimal(total + group + digit)


def _numbers(text: str, taken: list[tuple[int, int]]) -> list[Token]:
    found = []
    for match in _NUMBER.finditer(text):
        start, end = match.start("num"), match.end()
        if _overlaps((start, end), taken):
            continue
        unit = _UNITS.get(match["unit"] or "", "")
        # "5G", "3D": part of a name, compared as a word instead.
        if not unit and not match["eng"] and re.match(r"[A-Za-z]", text[match.end("num"):]):
            continue
        value = _parse_digits(match["num"]) * _ENGLISH.get(match["eng"] or "", 1)
        unit = _CURRENCY.get(match["cur"] or "", unit)
        marks = [match["pre"], (match["yeo"] or "").strip(), match["dae"], match["post"]]
        qualifiers = tuple(sorted({_QUALIFIER[m] for m in marks if m in _QUALIFIER}))
        begin = match.start("cur") if match["cur"] else start
        if match["pre"] in _QUALIFIER:
            begin = match.start("pre")
        body = text[begin:end]
        found.append(Token("number", begin, begin + len(body.rstrip()), body.rstrip(),
                           (value.normalize(), unit, qualifiers)))
        taken.append((begin, end))
    for pattern, native in ((_NATIVE_RE, True), (_SINO_RE, False)):
        for match in pattern.finditer(text):
            if _overlaps(match.span(), taken):
                continue
            if native:
                value = Decimal((10 if match[1] else 0) + _NATIVE[match[2]])
                unit, marks = _UNITS.get(match[3], match[3]), ()
            else:
                value, unit = _parse_sino(match[2]), _UNITS.get(match[3], match[3])
                marks = ("수",) if match[1] else ()  # "수십만" is never an exact figure
            found.append(Token("number", *match.span(), match.group(),
                               (value.normalize(), unit, marks)))
            taken.append(match.span())
    return found


def _overlaps(span: tuple[int, int], taken: list[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in taken)


def figures(text: str) -> list[Token]:
    """Dates, times and numbers, in text order and never overlapping."""
    taken: list[tuple[int, int]] = []
    found = _dates(text, taken) + _times(text, taken)
    return sorted(found + _numbers(text, taken), key=lambda t: t.start)


# --- people and organisations -----------------------------------------------------

_SURNAMES = ("김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진지엄채원천"
             "방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용")
_COMPOUND = "남궁|황보|제갈|선우|독고|사공"
_GIVEN = rf"(?:(?:{_COMPOUND})[{HANGUL}]{{1,2}}|[{_SURNAMES}][{HANGUL}]{{1,2}})"


def people(text: str, lexicon: Lexicon) -> list[Token]:
    """Names next to a job title: "김가나 대표", "대표 김가나", "김 대표".

    ``value`` is ``(name, title)``; a one-syllable name is a surname only.
    Names without a title are not detected here (the word check covers them).
    """
    titles = "|".join(map(re.escape, lexicon.titles))
    end = rf"(?P<josa>{'|'.join(JOSA)}|측은|측이)?(?![{HANGUL}])"
    patterns = (
        rf"(?<![{HANGUL}])(?P<name>{_GIVEN})\s?(?:\(\d+\)\s?)?(?P<title>{titles}){end}",
        rf"(?<![{HANGUL}])(?P<name>[{_SURNAMES}])\s(?P<title>{titles}){end}",
        rf"(?P<title>{titles})\s(?P<name>[{_SURNAMES}][{HANGUL}]{{2}})(?:\(\d+\))?{end}",
        # "김가나 예시전자 대표": one organisation word between name and title
        rf"(?<![{HANGUL}])(?P<name>[{_SURNAMES}][{HANGUL}]{{2}})\s[{HANGUL}A-Za-z0-9]{{2,15}}\s"
        rf"(?P<title>{titles}){end}",
    )
    found: list[Token] = []
    taken: list[tuple[int, int]] = []
    for index, pattern in enumerate(patterns):
        for match in re.finditer(pattern, text):
            name = match["name"]
            if (_overlaps(match.span("name"), taken) or name in lexicon.not_people
                    or split_josa(name)[0] in lexicon.not_people
                    or (index == 3 and split_josa(name)[1] not in ("", "나", "로", "만"))
                    or (index == 1 and name in "전현")
                    or any(name.endswith(s) for s in lexicon.org_suffixes if len(s) > 1)):
                continue
            taken.append(match.span("name"))
            found.append(Token("person", *match.span("name"), name,
                               (name, match["title"]), match["josa"] or ""))
    return sorted(found, key=lambda t: t.start)


def organisations(text: str, lexicon: Lexicon, names: tuple[str, ...] = ()) -> list[Token]:
    """Known organisation names, then words ending in an organisation suffix."""
    found: list[Token] = []
    taken: list[tuple[int, int]] = []
    end = rf"(?P<josa>{'|'.join(JOSA)}|측)?(?![{HANGUL}A-Za-z0-9])"
    patterns = []
    if names:
        listed = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
        patterns.append(rf"(?<![{HANGUL}A-Za-z0-9])(?P<name>{listed}){end}")
    suffixes = "|".join(map(re.escape, lexicon.org_suffixes))
    patterns.append(rf"(?<![{HANGUL}A-Za-z0-9])(?P<name>[{HANGUL}A-Za-z0-9·&]{{2,15}}?(?:{suffixes})){end}")
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            name = match["name"]
            if _overlaps(match.span("name"), taken) or name in lexicon.not_orgs:
                continue
            taken.append(match.span("name"))
            found.append(Token("org", *match.span("name"), name, (name,), match["josa"] or ""))
    return sorted(found, key=lambda t: t.start)


# --- sentences and words -------------------------------------------------------------

_ABBREVIATIONS = ("mr.", "mrs.", "ms.", "dr.", "prof.", "inc.", "corp.", "ltd.", "co.", "u.s.", "u.k.",
                  "st.", "no.", "vs.", "jan.", "feb.", "mar.", "apr.", "jun.", "jul.", "aug.",
                  "sep.", "sept.", "oct.", "nov.", "dec.")


def sentences(text: str) -> list[tuple[int, int]]:
    """Sentence offsets. Never splits inside a double quote or a dotted date."""
    inside = [(t.start, t.end) for t in quotes(text) if t.value == ("double",)]
    bounds, start = [], 0
    for match in re.finditer(r"[.!?。…]+[\"”’')\]]*(?=\s|$)|\n+", text):
        cut = match.end()
        if any(a < match.start() < b for a, b in inside):
            continue
        before = text[start:cut]
        if before.endswith(".") and (
                (re.search(r"\d\.$", before) and re.match(r"\s\d", text[cut:]))
                or re.search(r"\d{4}\.\s?\d{1,2}\.\s?\d{1,2}\.$", before)
                or before.split()[-1:] and before.split()[-1].lower() in _ABBREVIATIONS):
            continue
        bounds.append((start, cut))
        start = cut
    bounds.append((start, len(text)))
    result = []
    for a, b in bounds:
        chunk = text[a:b]
        if chunk.strip():
            a += len(chunk) - len(chunk.lstrip())
            result.append((a, a + len(chunk.strip())))
    return result


_AFTER_FIGURE = re.compile(rf"(?:{'|'.join(JOSA)}|씩|이[다며고었]\S*|였다|인|간|째)")


def words(text: str) -> list[tuple[str, str, int, int]]:
    """``(stem, josa, start, end)`` for each word outside figures."""
    masked, ends = list(text), set()
    for token in figures(text):
        masked[token.start:token.end] = " " * (token.end - token.start)
        ends.add(token.end)
    found = []
    for match in re.finditer(rf"[{HANGUL}A-Za-z0-9·&]+", "".join(masked)):
        if match.start() in ends and _AFTER_FIGURE.fullmatch(match.group()):
            continue
        stem, josa = split_josa(match.group())
        found.append((stem, josa, match.start(), match.end()))
    return found


def is_korean(text: str) -> bool:
    letters = re.findall(rf"[{HANGUL}]|[A-Za-z]", text)
    korean = sum(1 for c in letters if not c.isascii())
    # A Hangul syllable carries about as much text as two Latin letters.
    return bool(letters) and korean * 2 >= len(letters) - korean
