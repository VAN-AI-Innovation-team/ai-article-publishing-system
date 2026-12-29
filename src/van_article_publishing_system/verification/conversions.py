"""Offline, opt-in reader annotations. Never accept a computed value from a client."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import SourceDocument, Span


class ConversionError(ValueError):
    """A reason to leave the source expression alone."""


# Each supported source unit has just one compatible metric target.
UNITS = {
    "mi": ("km", "1.609344"), "마일": ("km", "1.609344"),
    "ft": ("m", "0.3048"), "피트": ("m", "0.3048"),
    "inches": ("cm", "2.54"), "인치": ("cm", "2.54"),
    "lb": ("kg", "0.45359237"), "파운드(lb)": ("kg", "0.45359237"),
    "ft²": ("㎡", "0.09290304"), "제곱피트": ("㎡", "0.09290304"),
    "acre": ("㎡", "4046.8564224"), "에이커": ("㎡", "4046.8564224"),
    "ha": ("㎡", "10000"), "헥타르": ("㎡", "10000"),
}
CURRENCIES = {"USD": "USD", "US$": "USD", "미 달러": "USD", "미국 달러": "USD",
              "EUR": "EUR", "유로": "EUR", "JPY": "JPY", "일본 엔": "JPY",
              "GBP": "GBP", "CNY": "CNY", "CAD": "CAD", "AUD": "AUD"}
SCALES = {"": 1, "천": 1000, "만": 10000, "백만": 10**6, "천만": 10**7, "억": 10**8, "조": 10**12,
          "thousand": 1000, "million": 10**6, "billion": 10**9, "trillion": 10**12}
ROUNDINGS = ("1", "10", "100", "1000", "10000", "1000000", "100000000")
PURPOSES = ("독자 행동", "마감", "사건 순서")
CITIES = {"뉴욕": "America/New_York", "런던": "Europe/London", "파리": "Europe/Paris",
          "로스앤젤레스": "America/Los_Angeles", "시드니": "Australia/Sydney",
          "도쿄": "Asia/Tokyo", "베를린": "Europe/Berlin", "시카고": "America/Chicago"}


def _options(values):
    return "|".join(map(re.escape, sorted(values, key=len, reverse=True)))


_NUMBER = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,5}|[1-9][0-9]{0,17}|0)(?:\.[0-9]{1,9})?"
_SCALE = rf"(?: *(?:{_options(set(SCALES) - {''})}))?"
_CURRENCY = _options([*CURRENCIES, "$", "¥", "달러", "엔", "파운드"])
_MONEY = rf"(?:(?P<prefix>{_CURRENCY}) *(?P<amount>{_NUMBER})(?P<scale>{_SCALE})|" \
         rf"(?P<value>{_NUMBER})(?P<mult>{_SCALE}) *(?P<suffix>{_CURRENCY}))"
_UNIT = rf"(?P<low>{_NUMBER})(?: *[~∼–-] *(?P<high>{_NUMBER}))? *(?P<unit>{_options(UNITS)})"
_CLOCK = (r"(?P<hour>[0-9]{1,2}):(?P<minute>[0-9]{2})|"
          r"(?P<half>오전|오후) *(?P<h12>[0-9]{1,2})시(?: *(?P<m12>[0-9]{1,2})분)?")
_TOKEN = re.compile(rf"(?<![\w.,:/$¥+−~-])(?:{_CLOCK}|{_UNIT}|{_MONEY})(?![A-Za-z0-9²³/:]|[.,]\d)")
_DATE = re.compile(r"(?<!\d)(?:[0-9]{4}년 *[0-9]{1,2}월 *[0-9]{1,2}일|[0-9]{4}-[0-9]{2}-[0-9]{2})(?!\d)")
_ZONE = re.compile(rf"(?<![A-Za-z])(?:UTC(?:[+-][0-9]{{2}}:[0-9]{{2}})?|{_options(CITIES)})(?![A-Za-z0-9:])")
_WON = re.compile(r"₩|KRW|[0-9][0-9,. ]*[십백천만억조]* *원")
_QUOTE = re.compile("[\"'“”‘’「」『』«»„‹›]")
_PARENTHETICAL = re.compile(r"[(（][^()（）\n]*\d[^()（）\n]*[)）]")
_PARTICLE = re.compile(
    r"(?:[은는이가을를의과와로에씩도]|까지|부터|에서|으로|로는|에는|에도|으로는|"
    r"이다|다|이며|이고|입니다|였다|이었다|이다가|이라고|라고|인|짜리)(?![가-힣])")


def annotated_number_units(text: str) -> dict[int, str]:
    """Units outside the ordinary figure dictionary, keyed by numeric offset."""
    result = {}
    for match in _TOKEN.finditer(text):
        unit = match["unit"] or match["prefix"] or match["suffix"]
        if match["unit"] or unit in CURRENCIES:
            for group in ("low", "high", "amount", "value"):
                if match[group]:
                    result[match.start(group)] = unit
    return result


def unverified_annotation(text: str, sources: list[str]) -> bool:
    """The ordinary checker cannot distinguish some ISO currencies and imperial units.

    Require literal source support, including multiplicity, even for translations.
    An editor-generated suffix is verified separately and never enters this path.
    """
    def tokens(sentence):
        # Ambiguous '$' / '달러' translations already go through the numeric checker.
        yield from (m.group() for m in _TOKEN.finditer(sentence)
                    if m["unit"] or (m["prefix"] or m["suffix"]) in CURRENCIES)
        yield from _PARENTHETICAL.findall(sentence)

    return bool(Counter(tokens(text)) - Counter(t for source in sources for t in tokens(source)))


@dataclass(frozen=True)
class Choice:
    source: Span
    start: int  # in the unannotated draft body
    kind: str
    sentence: str
    problem: str = ""


def _problem(kind, match, sentence):
    left, right = sentence[:match.start()].rstrip(), sentence[match.end():].lstrip()
    if (_QUOTE.search(sentence) or re.search(r"[-+−–~∼/×$¥€£▲▼]$", left)
            or kind != "time" and re.search(r"\d *[십백천만억조]*$|최대$|최소$|마이너스$|시속$", left)
            or re.match(r"[-+−–~∼/×%0-9(（]|당|제곱|이상|이하|미만|초과|반|간|초", right)):
        return "직접인용·복합 수치·한정 조건은 원문 그대로 두세요."
    # Do not split compound nouns (마일리지) or convert one endpoint of a
    # range written with two units. A supported range is a single token.
    if (re.match(r"[가-힣]", sentence[match.end():]) and not _PARTICLE.match(right)
            or re.match(r"(?:부터|에서|to\b) *[0-9]", right, re.I)
            or re.search(r"(?:부터|에서|\bto)$", left, re.I) and re.search(r"\d", left)):
        return "수치의 경계나 범위가 불명확해 일부만 환산할 수 없습니다."
    if kind == "money":
        if (match["prefix"] or match["suffix"]) not in CURRENCIES:
            return "통화가 불명확합니다. 달러·엔·파운드·기호만으로 통화를 추정하지 않습니다."
        if re.match(r"[십백천만억조]|million|billion|trillion|달러|유로|엔|[A-Z]|[a-z]+\b", right):
            return "통화 또는 배율을 하나로 확인할 수 없습니다."
    if kind == "unit" and re.match(r"²|³|제곱|평방|per\b|mph|속", right):
        return "속도·복합 단위는 지원하지 않습니다."
    return ""


def choices(document: SourceDocument, body: str, claims: list[dict]) -> list[Choice]:
    """Bind each complete expression to one citation and one specific draft position."""
    result, cursor = [], 0
    for claim in claims:
        if claim["field"] != "body":
            continue
        text = claim["text"]
        pos = body.find(text, cursor)
        if pos < 0 or body[cursor:pos].strip():
            raise ConversionError("본문과 대조 문장 위치가 일치하지 않습니다.")
        cursor = pos + len(text)
        if claim["unknown_sources"] or len(claim["spans"]) != 1:
            continue
        span = Span(**claim["spans"][0])
        if not span.valid_for(document):
            raise ConversionError("원문 구간을 확인할 수 없습니다.")
        source_matches = list(_TOKEN.finditer(span.text))
        for m in _TOKEN.finditer(text):
            paired = [s for s in source_matches if s.group() == m.group()]
            if not paired:
                continue
            s = paired[0]
            kind = "time" if s["hour"] or s["half"] else "unit" if s["unit"] else "money"
            problem = _problem(kind, s, span.text) or _problem(kind, m, text)
            if len(paired) != 1 or text.count(m.group()) != 1:
                problem = "같은 값이 여러 번 나와 원문 구간을 특정할 수 없습니다."
            if (len(_QUOTE.findall(body[:pos])) % 2
                    or len(_QUOTE.findall(document.part(span.part)[:span.start])) % 2):
                problem = "직접인용 안에는 병기할 수 없습니다."
            if kind == "money" and _WON.search(span.text):
                problem = "원문 제공 원화 금액이 있어 편집 환산을 덧붙이지 않습니다."
            source = Span(span.part, span.start + s.start(), span.start + s.end(), s.group())
            if not problem and kind != "money":
                try:
                    if kind == "unit":
                        calculate(Choice(source, pos + m.start(), kind, span.text), {})
                    elif _time(m, text) != _time(s, span.text):
                        problem = "원문과 초안의 날짜 또는 시간대가 다릅니다."
                except ConversionError as exc:
                    problem = str(exc)
            result.append(Choice(source, pos + m.start(), kind, span.text, problem))
    if claims and body[cursor:].strip():
        raise ConversionError("본문 끝에 대조하지 않은 내용이 있습니다.")
    return result


def _time(match, sentence):
    dates, zones = _DATE.findall(sentence), _ZONE.findall(sentence)
    context = sentence.replace(match.group(), "", 1)
    if len(dates) != 1 or len(zones) != 1 or re.search(
            r"오전|오후|낮|밤|새벽|저녁|내일|다음 날|(?<![A-Za-z])(?:AM|PM|[A-Z]{2,4}T)(?![A-Za-z])",
            context, re.IGNORECASE):
        raise ConversionError("현지 기준일과 도시 또는 UTC 오프셋, 24시간제 시각을 확인하세요.")
    zone = zones[0]
    try:
        if zone in CITIES and not re.search(
                rf"(?:{zone} *(?:현지 *(?:시간|시각)? *)?{re.escape(match.group())}"
                rf"|{re.escape(match.group())} *{zone} *(?:시간|시각))", sentence):
            raise ConversionError("도시가 해당 시각의 기준인지 확인하세요.")
        if re.search(r"한국 *시[간각]|서울|GMT|표준시|일광절약|서머타임", sentence):
            raise ConversionError("시각 기준이 중복되어 시간대를 확정할 수 없습니다.")
        if re.search(r"\d{1,2}:\d{2}", context.replace(zone, "", 1)):
            raise ConversionError("같은 문장에 시각이 여러 개이므로 시간대를 다시 확인하세요.")
        if match["half"]:
            hour, minute = int(match["h12"]), int(match["m12"] or 0)
            if not 1 <= hour <= 12:
                raise ConversionError("오전·오후는 1~12시로 확인하세요.")
            hour = hour % 12 + (12 if match["half"] == "오후" else 0)
        else:
            hour, minute = int(match["hour"]), int(match["minute"])
        wall = datetime(*map(int, re.findall(r"\d+", dates[0])), hour, minute)
        if zone in CITIES:
            tz = ZoneInfo(CITIES[zone])
        else:
            if re.search(r"UTC\s*[+\-−]", sentence) and zone == "UTC":
                raise ConversionError("UTC 오프셋은 UTC±HH:MM 형식으로 확인하세요.")
            minutes = 0 if zone == "UTC" else int(zone[4:6]) * 60 + int(zone[7:])
            if minutes > 840 or (zone != "UTC" and int(zone[7:]) >= 60) or zone == "UTC-00:00":
                raise ConversionError("유효한 UTC 오프셋이 필요합니다.")
            tz = timezone(timedelta(minutes=-minutes if zone.startswith("UTC-") else minutes))
        instants = {wall.replace(tzinfo=tz, fold=f).astimezone(timezone.utc) for f in (0, 1)}
        valid = [dt for dt in instants if dt.astimezone(tz).replace(tzinfo=None) == wall]
        if len(valid) != 1:
            raise ConversionError("시계 변경으로 중복되거나 존재하지 않는 현지 시각입니다.")
        local = valid[0].astimezone(tz)
        seoul = valid[0].astimezone(ZoneInfo("Asia/Seoul"))
    except ConversionError:
        raise
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        raise ConversionError("현지 날짜·시각 또는 시간대 자료를 확인하세요.") from None
    return {"local": local.isoformat(), "zone": CITIES.get(zone, zone), "kst": seoul.isoformat(),
            "display": f"한국시간 {seoul.year}년 {seoul.month}월 {seoul.day}일 {seoul:%H:%M}"}


def _number(token):
    return Decimal(token.replace(",", ""))


def _money(m, inputs):
    currency = CURRENCIES[m["prefix"] or m["suffix"]]
    scale = SCALES[(m["scale"] or m["mult"] or "").strip()]
    amount = _number(m["amount"] or m["value"])
    rate, day, source, rounding = (inputs.get(k, "") for k in ("rate", "date", "provider", "rounding"))
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,12})?", rate) or Decimal(rate) <= 0:
        raise ConversionError(f"{currency} 1단위당 양수인 원화 환율을 적어 주세요.")
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except ValueError:
        raise ConversionError("실제 환율 기준일을 YYYY-MM-DD로 확인하세요.") from None
    if not source.strip() or len(source) > 200 or rounding not in ROUNDINGS:
        raise ConversionError("환율 출처와 원화 반올림 단위를 확인하세요.")
    exact = amount * scale * Decimal(rate)
    won = exact.quantize(Decimal(rounding).normalize(), rounding=ROUND_HALF_UP)
    if not won:
        raise ConversionError("0원으로 표시됩니다. 원금과 반올림 단위를 확인하세요.")
    return {"currency": currency, "amount": str(amount), "scale": scale, "exact": str(exact),
            "method": "ROUND_HALF_UP", "display": f"약 {won:,.0f}원"}


def _units(m):
    target, factor = UNITS[m["unit"]]
    numbers = [_number(v) for v in (m["low"], m["high"]) if v]
    if len(numbers) == 2 and numbers[0] >= numbers[1]:
        raise ConversionError("범위의 하한과 상한을 확인하세요.")
    exact = [n * Decimal(factor) for n in numbers]
    # Retain each endpoint's significant digits, including trailing decimal zeroes.
    rounded = [v.quantize(Decimal(1).scaleb(v.adjusted() - len(n.as_tuple().digits) + 1),
                          rounding=ROUND_HALF_UP) if n else n for n, v in zip(numbers, exact)]
    if len(rounded) == 2 and rounded[0] >= rounded[1]:
        raise ConversionError("반올림하면 범위를 보존할 수 없어 원문만 표시합니다.")
    display = "~".join(f"{n:,f}" for n in rounded)
    return {"unit": m["unit"], "target": target, "factor": factor, "method": "ROUND_HALF_UP",
            "exact": [str(n) for n in exact], "display": f"약 {display}{target}"}


def calculate(choice: Choice, inputs: dict) -> dict:
    if choice.problem:
        raise ConversionError(choice.problem)
    match = _TOKEN.fullmatch(choice.source.text)
    with localcontext() as context:
        context.prec = 80  # bounds above allow at most 27 + 13 + 24 digits before rounding
        if choice.kind == "money":
            return _money(match, inputs)
        if choice.kind == "unit":
            return _units(match)
        if inputs.get("purpose") not in PURPOSES:
            raise ConversionError("독자 행동·마감·사건 순서에 중요한 경우만 한국시각을 병기하세요.")
        return _time(match, choice.sentence)


def render(body: str, options: list[Choice], records: list[dict]) -> str:
    """Recompute from the current document. Insert only the server's display strings."""
    by_start = {option.start: option for option in options}
    previous = len(body)
    for row in sorted(records, key=lambda r: r["start"], reverse=True):
        choice = by_start.get(row["start"])
        if (not choice or asdict(choice.source) != row["source"] or choice.kind != row["kind"]
                or not row["reason"].strip() or not row["actor"] or not row["at"]):
            raise ConversionError("병기의 원문 위치 또는 판단 근거가 바뀌었습니다.")
        result = calculate(choice, row["inputs"])
        end = choice.start + len(choice.source.text)
        if result != row["result"] or end > previous:
            raise ConversionError("병기값이나 범위가 재계산 결과와 다릅니다.")
        body = body[:end] + "(" + result["display"] + ")" + body[end:]
        previous = choice.start
    return body


def validate(document: SourceDocument, body: str, revision: int, report: dict) -> None:
    """Only a verified projection of this revision's checked base may reach readers."""
    if "conversion" not in report:
        return
    data = report["conversion"]
    options = choices(document, data["base"], report["claims"])
    if (data["revision"] != revision or not data["rows"]
            or render(data["base"], options, data["rows"]) != body):
        raise ConversionError("현재 버전의 본문과 병기 근거가 다릅니다.")
