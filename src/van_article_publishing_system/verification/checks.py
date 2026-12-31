"""Issue #21: compare a draft with the source text, sentence by sentence.

Rules of this module
* It only receives the draft, the source and word lists; it does not know which
  provider wrote the draft.
* A sentence is ``normal`` only if it repeats a cited source sentence or passes
  every check. Whatever cannot be confirmed is ``needs_review``; a contradiction
  is ``error``. ``normal`` means "no mismatch found", not "true".
"""
from __future__ import annotations

import difflib
import re

from .config import Lexicon
from .conversions import CITIES, annotated_number_units, unverified_annotation
from .entities import organisations, people, same_person, without_legal_form
from .extract import (
    HANGUL, JOSA, OBJECT, SUBJECT, TARGET, Token, figures, is_korean, quotes, sentences, squash,
    unbalanced_quotes, words,
)
from .models import FIELDS, Claim, Draft, Finding, Report, SourceDocument
from .names import NameDictionary, check_notation

FIELD_LABELS = {"title": "제목", "lead": "리드", "body": "본문", "summary": "요약"}
MAX_CITED_SPANS = 5
_MARKUP = re.compile(r"https?://|www\.|<\s*/?\s*[A-Za-z!]|\]\(|javascript:", re.I)
_HIDDEN = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\x00-\x08\x0b-\x1f\x7f]")
_NEGATION = re.compile(r"않|못하|못했|못한|없|아니|(?<![가-힣])안\s")
# Verb endings only. A bare "는" is not enough: it is also the particle of a name.
_PREDICATE = re.compile(r"(?:다|다고|[하되있없받]는|한|된|할|될|해|돼|해서|[하되]며|[하되했됐]고|[하되]면|[하되]지|함|됨)$")

_PAST = re.compile(r"[했됐었았였렸졌쳤갔왔났섰웠혔겼꼈뒀냈]")
_ADNOMINAL_PAST = re.compile(r"[한된던난운]$")
# Openings that only make sense right after the sentence they refer to
REFERS_BACK = re.compile(r"(?:그는|그가|그의|그녀[는가의]|그들[은이의]|이들[은이의]|이는|이에|이를|이로써|"
                         r"이 (?:회사|사업|제품|기관|단체|업체|사건|사고)|해당)(?=[\s,가-힣])")


# Everything the word and figure checks can read, plus neutral punctuation. Any other
# character (漢字, ①, ▲, ?, emoji) is invisible to them and must come from the source.
_UNREAD = re.compile(rf"[^{HANGUL}A-Za-z0-9\s.,·&%'\"“”‘’()\[\]:;~…/-]")
_SIGNED = re.compile(rf"(?<![{HANGUL}A-Za-z0-9])([-−–+▲△▼▽])\s?(\d[\d,.]*\d|\d)")


def _signed(text: str) -> set[tuple[str, str]]:
    return {("-" if sign in "−–" else sign, number) for sign, number in _SIGNED.findall(text)}


def injection_matches(text: str, lexicon: Lexicon) -> list[re.Match]:
    return [m for p in lexicon.injection for m in re.finditer(p, text, re.I)]


def verify_draft(draft: Draft, document: SourceDocument, lexicon: Lexicon,
                 names: NameDictionary) -> Report:
    names = names.for_document(document, lexicon)
    findings = check_notation(draft, document, lexicon, names)
    for warning in document.warnings:
        findings.append(Finding("source_incomplete", "needs_review", warning))
    if not document.body.strip():
        findings.append(Finding("source_empty", "needs_review", "원문 본문이 없어 대조할 수 없습니다."))
    for part in ("title", "body"):
        text = document.part(part)
        hits = [m.start() for m in injection_matches(text, lexicon)]
        for a, b in sentences(text) if hits else ():
            if not any(a <= h < b for h in hits):
                continue
            findings.append(Finding(
                "prompt_injection_suspected", "needs_review",
                "원문에 지시문으로 의심되는 문장이 있습니다. 원문과 초안을 직접 확인하세요.",
                text=text[a:b], evidence=text[a:b]))
    for field in FIELDS:
        if not draft.text(field).strip():
            findings.append(Finding("missing_field", "needs_review",
                                    f"{FIELD_LABELS[field]}이(가) 비어 있습니다.", field=field))
    checker = _Checker(document, lexicon, names, draft)
    for index, claim in enumerate(draft.claims):
        findings += checker.check(index, claim)
    return Report(tuple(findings), len(draft.claims))


class _Checker:
    def __init__(self, document: SourceDocument, lexicon: Lexicon, names: NameDictionary,
                 draft: Draft):
        self.document, self.lexicon, self.names, self.draft = document, lexicon, names, draft
        self.org_names = names.names("organisation")
        raw = f"{document.title}\n{document.body}"
        normalized = names.normalize(raw)[0]
        self.whole = raw if raw == normalized else f"{raw}\n{normalized}"
        candidates = people(self.whole, lexicon)
        self.people = [p for p in candidates if p.certain]
        # Names with a role word are looked for again in other sentences, still uncertain.
        self.context = tuple(p for p in candidates if p.certain or p.value[1])
        self.orgs = organisations(self.whole, lexicon, self.org_names)
        self.figures = figures(raw)
        self.quotes = [q for q in quotes(raw) if q.value == ("double",)]
        self.source_sentences = [raw[a:b] for a, b in sentences(raw)]
        self.body_ranges = sentences(document.body)

    # -- one sentence ----------------------------------------------------------

    def check(self, index: int, claim: Claim) -> list[Finding]:
        base = self.draft.offset(index)
        found: list[Finding] = []

        def add(code, severity, message, token: Token | None = None, evidence="", suggestion=""):
            start, end = (token.start, token.end) if token else (0, len(claim.text))
            found.append(Finding(code, severity, message, claim.field, index, base + start,
                                 base + end, claim.text[start:end], evidence, suggestion))

        cited = [s for s in claim.spans if s.valid_for(self.document)]
        if claim.unknown_sources or len(cited) != len(claim.spans):
            add("invalid_citation", "needs_review", "원문에 없는 근거를 인용했습니다: "
                + (", ".join(claim.unknown_sources) or "위치 불일치"))
        if not cited:
            add("no_citation", "needs_review", "연결된 원문 근거가 없습니다.")
        if len(cited) > MAX_CITED_SPANS:
            add("too_many_citations", "needs_review",
                f"근거 문장이 {MAX_CITED_SPANS}개를 넘어 대조 결과를 신뢰하기 어렵습니다.")
        if _MARKUP.search(claim.text) or _HIDDEN.search(claim.text):
            add("markup_or_link", "needs_review", "링크·태그·숨은 문자가 포함되어 있습니다.")
        if not is_korean(claim.text):
            add("not_korean", "needs_review", "한국어 문장이 아닙니다. 번역이 필요합니다.")
        if any(injection_matches(t, self.lexicon) for t in (claim.text, *(s.text for s in cited))):
            add("instruction_in_draft", "needs_review", "지시문으로 의심되는 문장을 근거로 사용했습니다.")
        if unbalanced_quotes(claim.text):
            add("unbalanced_quote", "needs_review", "따옴표의 짝이 맞지 않아 인용문을 확인할 수 없습니다.")

        if REFERS_BACK.match(claim.text) and not self._follows_context(index, claim):
            add("context_lost", "needs_review",
                "앞 문장을 가리키는 표현입니다. 바로 앞 문장과 연결된 원문에서 지시 대상을 확인하세요.")

        texts = [s.text for s in cited]
        variants = texts + [n for t in texts if (n := self.names.normalize(t)[0]) != t]
        if squash(claim.text) in map(squash, variants):
            return found  # repeats the cited sentence, up to spacing and standard names

        korean = is_korean(claim.text)
        foreign = korean and bool(texts) and not is_korean(" ".join(texts))
        cited_text = "\n".join(variants)
        if unverified_annotation(claim.text, texts):
            add("unverified_annotation", "needs_review",
                "원문에서 확인되지 않는 수치나 병기입니다. 원문 표기를 복원하고 병기 근거를 확인하세요.")
        self._figures(claim, cited_text, add)
        self._names(claim, cited_text, foreign, add)
        self._quotes(index, claim, cited_text, foreign, add)
        self._capacity(claim, cited_text, add)
        # An extra Korean citation must not hide a translated source. Keep
        # the ordinary wording and single-source checks for mixed evidence.
        translated = [t for t in texts if korean and not is_korean(t) and re.search("[a-zA-Z]", t)]
        if foreign or translated:
            # Require a preceding subject cue, not an adjective like "reported losses".
            if (all(re.search(r"\w\s+(?:said|says|reported|announced|claimed)\b", t, re.I) for t in texts)
                    and not re.search(r"밝혔|말했|전했|보도했|발표했|주장했|설명했|따르면|다고\s*(?:했다|알렸다)", claim.text)):
                add("attribution_unclear", "needs_review",
                    "발언·보도 주체를 사건의 행위자로 바꾸거나 출처를 생략했는지 확인하세요.",
                    evidence=" / ".join(texts))
            uncertain = re.compile(r"\b(?:may|might|could|plan(?:s|ned|ning)?|estimat\w*|consider\w*|propos\w*)\b", re.I)
            if uncertain.search(" ".join(texts)) and re.search(r"확정|확실|결정했다|완료했다", claim.text):
                add("certainty_changed", "needs_review",
                    "원문의 가능성·계획을 확정된 사실로 바꾸지 않았는지 확인하세요.", evidence=" / ".join(texts))
            add("cross_language", "needs_review",
                "원문과 언어가 달라 문장 의미를 자동으로 대조할 수 없습니다.", evidence=" ".join(texts))
        if texts and not foreign:
            self._wording(claim, variants, add)
            if len(texts) > 1:
                self._single_source(claim, texts, add)
        return found

    def _follows_context(self, index: int, claim: Claim) -> bool:
        flow = [c for c in self.draft.claims[:index]
                if c.field == claim.field or (claim.field == "body" and c.field == "lead")]
        if not flow or len(claim.spans) != 1 or len(flow[-1].spans) != 1:
            return False
        current, previous = claim.spans[0], flow[-1].spans[0]
        if not all(s.part == "body" and s.valid_for(self.document) for s in (current, previous)):
            return False
        # Repeated sentences at different offsets can refer to different people.
        return any(before == (previous.start, previous.end) and after == (current.start, current.end)
                   for before, after in zip(self.body_ranges, self.body_ranges[1:]))

    # -- numbers, dates, times -----------------------------------------------------

    @staticmethod
    def _capacity(claim: Claim, cited: str, add) -> None:
        production = [(t.value, kind, _period(cited, t, tail)) for t, tail in _quantities(cited)
                      if (kind := _production_kind(cited[:t.start], tail))]
        if not production:
            return
        for token, tail in _quantities(claim.text):
            value, unit, _ = token.value
            matches = [(kind, p) for (n, u, _), kind, p in production
                       if value == n and (not unit or not u or unit == u)]
            periods = {p for kind, p in matches if kind == "capacity"}
            draft_kind = _production_kind(claim.text[:token.start], tail)
            if periods and draft_kind == "output":
                add("capacity_as_output", "needs_review",
                    "원문의 생산 능력을 실제 생산량으로 단정했는지 확인하세요.", token, evidence=cited)
            if matches and not periods and draft_kind == "capacity":
                add("output_as_capacity", "needs_review",
                    "원문의 생산 실적을 생산 능력으로 바꿨는지 확인하세요.", token, evidence=cited)
            if periods and _period(claim.text, token, tail) not in periods:
                add("capacity_period_changed", "needs_review",
                    "생산 능력의 기준 기간이 원문과 다르거나 빠졌습니다.", token, evidence=cited)

    def _figures(self, claim: Claim, cited: str, add) -> None:
        source = figures(cited)
        source_units = annotated_number_units(cited)
        draft_units = annotated_number_units(claim.text)
        for token in figures(claim.text):
            severity, code, message, match = _compare_figure(token, source)
            # The annotation checker detects additions. Also catch a retained
            # number stripped of its original ISO currency or distance unit.
            if severity == "normal" and token.kind == "number" and not token.value[1]:
                units = {source_units.get(s.start) for s in source if s.kind == "number" and s.value == token.value}
                if draft_units.get(token.start) not in units:
                    add("unit_unclear", "needs_review", "수치에 붙은 통화나 단위가 근거와 다릅니다.",
                        token, evidence=cited)
            if severity == "normal" and token.kind in ("date", "time"):
                equivalents = [s for s in source if s.kind == token.kind
                               and _RULES[token.kind](token.value, s.value) == _OK]
                bounds = {_bound(cited, s) for s in equivalents}
                if _bound(claim.text, token) not in bounds:
                    add("schedule_bound_changed", "needs_review",
                        "시작·종료 시점 또는 기한을 나타내는 표현이 다릅니다.", token, evidence=cited)
                if token.kind == "time" and _zone(claim.text, token) not in {_zone(cited, s) for s in equivalents}:
                    add("time_zone_changed", "needs_review",
                        "시각의 지역·시간대가 근거와 다릅니다.", token, evidence=cited)
            if token.kind == "date" and severity == "normal":
                # Same numbers alone don't establish what happened on which day.
                role = _date_role(claim.text, token)
                roles = {_date_role(cited, s) for s in equivalents}
                if role and role not in roles and roles - {None}:
                    add("date_role_changed", "needs_review",
                        "사건 일정과 발언·발표 날짜가 바뀌었는지 원문에서 확인하세요.", token, evidence=cited)
            if severity == "error":
                elsewhere = _compare_figure(token, self.figures)
                if elsewhere[0] != "error":
                    severity, code, match = "needs_review", "figure_outside_citation", elsewhere[3]
                    message = "원문에는 있으나 연결된 근거 문장에는 없습니다."
            if severity != "normal":
                if token.kind == "date":
                    message += " 게시 시각만으로 사건일이나 발언일을 보충할 수 없습니다."
                add(code, severity, f"{message} (초안: {token.text})", token,
                    evidence=match.text if match else "")

    # -- people and organisations -------------------------------------------------------

    def _names(self, claim: Claim, cited: str, foreign: bool, add) -> None:
        missing = "needs_review" if foreign else "error"
        known = {p.value[0] for p in self.people}
        for token in self._people_in(claim.text):
            name, title = token.value
            if not token.certain and len(name) > 1:  # looks like a name, but nothing proves it
                if not self._mentions(self.whole, name):
                    add("person_unconfirmed", "needs_review",
                        f"인명일 수 있는 말이 원문에 없습니다: {name}", token)
                continue
            if len(name) == 1:
                if not any(same_person(p.value[0], name) and _same_title(p.value[1], title)
                           for p in self.people):
                    add("person_unconfirmed", "needs_review",
                        f"원문에서 '{name} {title}'에 해당하는 인물을 찾지 못했습니다.", token)
                continue
            # "김가" must not match "김가나" just because 나 can be a particle.
            if name not in known and (self._part_of_name(name) or not self._mentions(self.whole, name)):
                close = difflib.get_close_matches(name, sorted(known), 1, 0.5)
                add("person_not_in_source", missing, f"원문에 없는 인명입니다: {name}", token,
                    evidence=close[0] if close else "")
                continue
            titles = {p.value[1] for p in self.people if same_person(p.value[0], name) and p.value[1]}
            if title and titles and not any(_same_title(t, title) for t in titles):
                add("title_mismatch", "error",
                    f"원문의 직함과 다릅니다: {name} {title}", token,
                    evidence=", ".join(f"{name} {t}" for t in sorted(titles)))
            elif not self._mentions(cited, name):
                add("name_outside_citation", "needs_review",
                    f"연결된 근거 문장에 없는 인명입니다: {name}", token)
        for match in self.names.find(claim.text, self.names.names("person")):
            entries = self.names.lookup(match["name"])
            forms = {f for e in entries for f in (e.canonical, *e.aliases)}
            if not any(self._mentions(self.whole, f) for f in forms):
                add("person_not_in_source", missing,
                    f"표기 사전에 있는 인물이지만 원문에 없습니다: {match['name']}",
                    Token("person", *match.span("name"), match["name"]))
        for token in organisations(claim.text, self.lexicon, self.org_names):
            core = without_legal_form(token.text, self.lexicon)
            forms = {token.text}
            for entry in self.names.lookup(token.text) or self.names.lookup(core):
                forms |= {entry.canonical, *entry.aliases}
            # "Acme Corp." is "Acme Corporation", but not "Acme Bank"
            forms |= {o.text for o in self.orgs if core != token.text
                      and without_legal_form(o.text, self.lexicon).casefold() == core.casefold()}
            if not any(self._mentions(self.whole, f) for f in forms):
                add("org_not_in_source", missing, f"원문에 없는 기관명입니다: {token.text}", token)
            elif not any(self._mentions(cited, f) for f in forms):
                add("name_outside_citation", "needs_review",
                    f"연결된 근거 문장에 없는 기관명입니다: {token.text}", token)

    def _people_in(self, text: str) -> list[Token]:
        return people(text, self.lexicon, self.context)

    def _part_of_name(self, text: str) -> bool:
        return len(text) > 1 and any(p.value[0] != text and p.value[0].startswith(text)
                                     for p in self.people)

    def _mentions(self, text: str, name: str) -> bool:
        """Whole-name match: "김가" is not found in "김가나"."""
        after = "|".join((*JOSA, "측", *map(re.escape, self.lexicon.titles)))
        return bool(re.search(rf"(?<![{HANGUL}A-Za-z0-9]){re.escape(name)}"
                              rf"(?:(?:{after})(?![A-Za-z0-9])|(?![{HANGUL}A-Za-z0-9]))", text, re.I))

    # -- quotations -----------------------------------------------------------------------

    def _quotes(self, index: int, claim: Claim, cited: str, foreign: bool, add) -> None:
        plain = squash(cited)
        for quote in quotes(claim.text):
            wanted = _quote_key(quote.text)
            if quote.value == ("single",):
                if wanted not in plain:
                    add("emphasis_not_in_source", "needs_review",
                        "작은따옴표 안의 표현이 근거 문장에 없습니다.", quote)
                continue
            exact = [q for q in self.quotes if _quote_key(q.text) == wanted]
            if exact:
                if wanted not in plain:
                    add("quote_outside_citation", "needs_review",
                        "인용문이 연결된 근거 문장 밖에 있습니다.", quote, exact[0].text)
                self._speaker(index, claim, quote, wanted, add)
                continue
            partial = [q for q in self.quotes if wanted and wanted in _quote_key(q.text)]
            if partial:
                add("quote_shortened", "needs_review",
                    "인용문 일부만 사용했습니다. 뜻이 달라지지 않는지 확인하세요.", quote, partial[0].text)
                self._speaker(index, claim, quote, wanted, add)
            elif wanted and wanted in squash(self.whole):
                add("quote_not_quoted", "needs_review",
                    "원문에서는 직접 인용이 아닌 문장을 인용문으로 바꿨습니다.", quote)
            else:
                close = max(self.quotes, default=None, key=lambda q: difflib.SequenceMatcher(
                    None, _quote_key(q.text), wanted).ratio())
                add("quote_altered", "needs_review" if foreign else "error",
                    "원문의 인용문과 일치하지 않습니다.", quote, close.text if close else "")

    def _speaker(self, index: int, claim: Claim, quote: Token, wanted: str, add) -> None:
        before = [c.text for c in self.draft.claims[:index] if c.field == claim.field]
        said, unsure = self._find_speaker([*before, claim.text], len(before), quote.start)
        for i, sentence in enumerate(self.source_sentences):
            match = next((q for q in quotes(sentence) if wanted in _quote_key(q.text)), None)
            if match is None:
                continue
            real, inferred = self._find_speaker(self.source_sentences, i, match.start)
            if said is None:
                if real:
                    add("speaker_unconfirmed", "needs_review",
                        "초안에서 원문의 발언 주체를 확인할 수 없습니다.", quote, sentence)
                return
            if real is None:
                add("speaker_unconfirmed", "needs_review",
                    f"원문에서 이 발언을 한 사람을 확인하지 못했습니다 (초안: {said}).", quote, sentence)
            elif not same_person(real, said):
                add("speaker_mismatch", "needs_review" if inferred or unsure else "error",
                    f"발언자가 다릅니다. 초안: {said}, 원문: {real}", quote, sentence)
            return

    def _find_speaker(self, texts: list[str], i: int, position: int) -> tuple[str | None, bool]:
        """Nearest person acting as subject. The flag is True when that is only a guess:
        the name is uncertain or was carried over from an earlier sentence."""
        inside = [(q.start, q.end) for q in quotes(texts[i])]
        found = [p for p in self._people_in(texts[i])
                 if not any(a <= p.start < b for a, b in inside)]
        # Dictionary spellings can fall outside the Korean surname heuristics.
        # Compare the same identity on both sides without rewriting the quotation.
        for match in self.names.matches(texts[i]):
            if any(a <= match.start() < b for a, b in inside) or match["name"] in self.names.ambiguous:
                continue
            entry, = self.names.lookup(match["name"])
            if entry.kind != "person" or not self.names.supported(entry, match, [texts[i]]):
                continue
            found = [p for p in found if not match.start() <= p.start < match.end()]
            found.append(Token("person", *match.span("name"), match["name"],
                               (entry.canonical, ""), match["josa"] or ""))
        found.sort(key=lambda p: p.start)
        subjects = [p for p in found if _is_subject(p.josa)] or found
        if subjects:
            earlier = [p for p in subjects if p.start < position]
            speaker = earlier[-1] if earlier else subjects[0]
            return speaker.value[0], not speaker.certain
        for text in reversed(texts[max(0, i - 2):i]):
            if earlier := [p for p in self._people_in(text) if p.certain and _is_subject(p.josa)]:
                return earlier[-1].value[0], True
        return None, True

    # -- wording: unsupported words, roles, polarity, hedges ------------------------------------

    def _wording(self, claim: Claim, cited: list[str], add) -> None:
        text, joined = claim.text, "\n".join(cited)
        source_words = words(joined)
        whole = [(stem + josa).casefold() for stem, josa, _, _ in source_words]
        ignore = self.lexicon.function_words
        legal = self.lexicon.english.legal_suffixes  # Corp. / Corporation: see _names
        claim_words = [w for w in words(text) if w[0].casefold() not in legal and w[0].casefold() not in ignore
                       and w[0] + w[1] not in ignore]
        novel = [w for w in claim_words if not _supported(w[0].casefold(), w[1], whole)
                 or self._part_of_name(w[0]) and w[0].casefold() not in whole]
        if novel:
            add("unsupported_content", "needs_review",
                "근거 문장에서 확인되지 않는 표현: " + ", ".join(w[0] for w in novel),
                Token("word", novel[0][2], novel[-1][3], ""), joined)

        # "10억원에서 20억원으로" must not become "20억원에서 10억원으로".
        order = [t.value[:2] for t in figures(joined) if t.kind == "number"]
        places = [order.index(t.value[:2]) for t in figures(text)
                  if t.kind == "number" and t.value[:2] in order]
        if places != sorted(places):
            add("figure_order_changed", "needs_review",
                "수치의 순서가 근거 문장과 다릅니다. 기준값과 결과값이 바뀌지 않았는지 확인하세요.",
                evidence=joined)

        if unread := [c for c in dict.fromkeys(_UNREAD.findall(text)) if c not in joined]:
            add("unreadable_character", "needs_review",
                "원문에 없고 자동으로 대조할 수 없는 문자·기호입니다: " + " ".join(unread), evidence=joined)
        # "-5%" for "5%", or "5%" for "▲5%"
        used, real = _signed(text), _signed(joined)
        plain = {t.text for t in figures(text) if t.kind == "number"}
        if used - real or any(re.search(rf"(?<!\d){re.escape(n)}(?!\d)", t)
                              for _, n in real - used for t in plain):
            add("sign_changed", "needs_review", "수치 앞의 부호(+, -, ▲ 등)가 근거 문장과 다릅니다.",
                evidence=joined)

        if not is_korean(text):  # English has no particles; word order carries the roles
            order = self._names_in_order(joined)
            places = [order.index(n) for n in self._names_in_order(text) if n in order]
            if places != sorted(places):
                add("name_order_changed", "needs_review",
                    "이름의 순서가 근거 문장과 다릅니다. 주체와 대상이 바뀌지 않았는지 확인하세요.",
                    evidence=joined)

        roles: dict[str, set[str]] = {}
        for stem, role in self._roles(joined):
            roles.setdefault(stem, set()).add(role)
        for stem, role in dict.fromkeys(self._roles(text)):
            if stem in roles and role not in roles[stem]:
                add("role_changed", "needs_review",
                    f"'{stem}'의 역할(주체·대상)이 근거 문장과 다릅니다.", evidence=joined)

        anchors = {a for t in figures(joined) if (a := self._anchor(joined, t.start))}
        if len(anchors) > 1:
            for token in figures(text):
                if token.kind != "number":
                    continue
                owner = self._anchor(text, token.start)
                real = {a for t in figures(joined) if t.kind == "number"
                        and t.value[:2] == token.value[:2] and (a := self._anchor(joined, t.start))}
                if owner and real and owner not in real:
                    add("figure_owner_changed", "needs_review",
                        f"수치 {token.text}의 주체가 근거 문장과 다릅니다. 초안: {owner}, "
                        f"원문: {', '.join(sorted(real))}", token, joined)

        for pair in self.lexicon.opposites:
            for used, real in (pair, pair[::-1]):
                if used in text and used not in joined and real in joined:
                    add("meaning_reversed", "error",
                        f"원문은 '{real}'인데 초안은 '{used}'입니다.", evidence=joined)
        best = max(cited, key=lambda c: difflib.SequenceMatcher(None, c, text).ratio())
        if bool(_NEGATION.search(text)) != bool(_NEGATION.search(best)):
            add("negation_changed", "needs_review", "부정 표현의 유무가 근거 문장과 다릅니다.",
                evidence=best)
        if ("확정" in text and "확정" not in best
                and any(h in best for h in ("계획", "추정", "검토", "예정", "가능성"))):
            add("certainty_changed", "needs_review", "원문의 유보된 내용을 확정으로 바꿨습니다.", evidence=best)
        if dropped := [h for h in self.lexicon.hedges if _has_hedge(best, h) and not _has_hedge(text, h)]:
            add("hedge_dropped", "needs_review",
                "근거 문장의 유보 표현이 빠졌습니다: " + ", ".join(dropped), evidence=best)

    def _single_source(self, claim: Claim, texts: list[str], add) -> None:
        """Merging sentences can give one person's words or figures to another."""
        ignore = self.lexicon.function_words
        needed = [w for w in words(claim.text) if w[0] not in ignore and w[0] + w[1] not in ignore]
        for text in texts:
            for variant in (text, self.names.normalize(text)[0]):
                whole = [(a + b).casefold() for a, b, _, _ in words(variant)]
                numbers = figures(variant)
                if (all(_supported(w[0].casefold(), w[1], whole) for w in needed)
                        and all(_compare_figure(t, numbers)[0] != "error" for t in figures(claim.text))):
                    return
        add("combined_sources", "needs_review",
            "여러 근거 문장을 합친 문장입니다. 주체와 내용의 연결을 확인하세요.", evidence=" / ".join(texts))

    def _roles(self, text: str) -> list[tuple[str, str]]:
        found = [(p.value[0], p.josa) for p in self._people_in(text)]
        found += [(stem, josa) for stem, josa, _, _ in words(text)
                  if stem not in self.lexicon.function_words]
        return [(stem, role) for stem, josa in found if (role := _role(josa))]

    def _names_in_order(self, text: str) -> list[str]:
        found = [*self._people_in(text), *organisations(text, self.lexicon, self.org_names)]
        return [t.text for t in sorted(found, key=lambda t: t.start)]

    def _anchor(self, text: str, position: int) -> str | None:
        """The name or subject noun that a figure most likely belongs to."""
        start = text.rfind("\n", 0, position) + 1
        named = [p for p in self._people_in(text) if p.certain] + organisations(text, self.lexicon, self.org_names)
        found = [(t.start, t.value[0]) for t in named]
        found += [(a, stem) for stem, josa, a, _ in words(text)
                  if josa in SUBJECT and stem not in self.lexicon.titles
                  and not any(t.start <= a < t.end for t in named)]
        return max((f for f in found if start <= f[0] < position), default=(0, None))[1]


# --- helpers ---------------------------------------------------------------------------


def _has_hedge(text: str, hedge: str) -> bool:
    # The boundary in "일 + 부터" neither supplies nor removes the scope word "일부".
    if hedge == "일부":
        return bool(re.search(r"일부(?!터|턴)", text))
    return hedge in text


def _is_subject(josa: str) -> bool:
    return josa in SUBJECT or josa in ("측은", "측이")


def _role(josa: str) -> str | None:
    if _is_subject(josa):
        return "subject"
    return "object" if josa in OBJECT else "target" if josa in TARGET else None


def _same_title(a: str, b: str) -> bool:
    return a.startswith(b) or b.startswith(a)  # 대표 / 대표이사, but not 부회장 / 회장


def _quote_key(text: str) -> str:
    return squash(text).strip(" .,")


def _supported(stem: str, josa: str, source: list[str]) -> bool:
    if stem.isascii():
        return any(w == stem or w.startswith(stem) and not w[len(stem):].isascii() for w in source)
    if any(stem in w for w in source):
        return True
    word = stem + josa  # verb endings such as "하는" look like particles
    noun = re.sub(r"(?:이다|이며|이고|이라고|이었다|였다|입니다)$", "", word)  # 예정이다 / 예정이며
    if noun != word and len(noun) >= 2 and any(noun in w for w in source):
        return True
    if len(word) >= 3 and _PREDICATE.search(word):  # 발표했다 / 발표한
        past = bool(_PAST.search(word))
        passive = bool(re.search("[받당]", word[2:]))  # 지원했다 / 지원받았다
        return any(w[:2] == word[:2] and _PREDICATE.search(w)
                   and passive == bool(re.search("[받당]", w[2:]))
                   and (not past or _PAST.search(w) or _ADNOMINAL_PAST.search(w)) for w in source)
    return False


def _compare_figure(token: Token, source: list[Token]) -> tuple[str, str, str, Token | None]:
    """Best outcome of comparing one draft figure with the source figures."""
    same = [s for s in source if s.kind == token.kind]
    outcome = ("error", f"{token.kind}_not_in_source", "원문에서 확인되지 않습니다.",
               min(same, key=lambda s: abs(s.value[0] - token.value[0]), default=None)
               if token.kind == "number" else (same[0] if same else None))
    for other in same:
        result = _RULES[token.kind](token.value, other.value)
        if result == ("normal", "", ""):
            return (*result, other)
        if result and (outcome[0] == "error" and (result[0] != "error"
                                                 or outcome[1].endswith("_not_in_source"))):
            outcome = (*result, other)
    return outcome


_OK = ("normal", "", "")


def _compare_number(a: tuple, b: tuple):
    (value, unit, marks), (real, real_unit, real_marks) = a, b
    if value == real:
        if unit == real_unit:
            return _OK if marks == real_marks else (
                "needs_review", "qualifier_changed", "약·이상·미만 같은 한정 표현이 원문과 다릅니다.")
        if not unit or not real_unit:
            return "needs_review", "unit_unclear", "단위를 확인할 수 없습니다."
        return "error", "unit_changed", "단위가 원문과 다릅니다."
    if "~" in marks and unit == real_unit and real and abs(value - real) / abs(real) <= 0.05:
        return "needs_review", "figure_rounded", "원문 수치를 어림값으로 바꿨습니다."
    return None


def _quantities(text: str):
    """Limit predicate matching to the clause before the next figure."""
    tokens = figures(text)
    for i, token in enumerate(tokens):
        if token.kind == "number":
            end = tokens[i + 1].start if i + 1 < len(tokens) else len(text)
            suffix = re.split(r"[,;.!?\n]", text[token.end:end], maxsplit=1)[0]
            yield token, suffix


_CAN_PRODUCE = re.compile(r"(?:\b(?:can|is able to)\s+(?:make|produce|manufacture)"
                          r"|\bproduction capacity\s+(?:of|is)|(?:생산|제조)\s*능력[은이]?)\s*$", re.I)
_CAPACITY = re.compile(r"(?:생산|제조)\s*(?:할\s*수|해\s*낼\s*수|(?:이\s*)?가능|능력)|만들\s*수")
_OUTPUT = re.compile(r"(?:생산|제조)\s*(?:한다|하며|하고|했|해(?!\s*낼\s*수)|(?:하는\s*)?중|$)|만든다|만들었다|만들고")


def _production_kind(prefix: str, tail: str) -> str | None:
    if _CAN_PRODUCE.search(prefix) or _CAPACITY.search(tail):
        return "capacity"
    if (_OUTPUT.search(tail) or re.search(r"(?:생산|제조)량[은이]\s*(?:하루\s*)?$", prefix)
            or re.search(r"\b(?:produced|manufactured)\s+$", prefix, re.I)):
        return "output"
    return None


_PERIODS = {"hour": "시간당|매시간", "day": "하루|매일|일일|일당", "week": "주당|매주|주간",
            "month": "월당|매월|월간|한 달에", "year": "연간|매년|해마다"}


def _period(text: str, token: Token, tail: str) -> str:
    """Keep a rate with its own quantity, not a later employment figure."""
    prefix = text[:token.start]
    for period, terms in _PERIODS.items():
        if (re.match(rf"\s*(?:[a-z]+\s+)?(?:per|an?|each)\s+{period}\b", tail, re.I)
                or re.match(rf"[을를]?\s*(?:{terms})(?:에|로)?\s+(?:생산|제조|만들)", tail)
                or re.search(rf"(?<![가-힣])(?:{terms})(?:에|로)?\s*(?:[가-힣]+\s+)?$", prefix)):
            return period
    return ""


def _bound(text: str, token: Token) -> str:
    match = re.match(r"\s*(부터|까지)", text[token.end:])
    if match:
        return match[1]
    english = re.search(r"\b(by|until|through|from)\s+$", text[:token.start], re.I)
    if english:
        return "부터" if english[1].lower() == "from" else "까지"
    return ""


_EN_CITIES = {zone.split("/")[-1].replace("_", " ").lower(): city for city, zone in CITIES.items()}
_ZONE_NAME = rf"({'|'.join((*CITIES, *_EN_CITIES))}|UTC(?:[+-]\d\d:\d\d)?)"
_LOCAL_ZONE = re.compile(rf"(?<!\w){_ZONE_NAME}\s*(?:현지\s*)?(?:시간|시각|time)?\s*$", re.I)
_AFTER_ZONE = re.compile(rf"(?:\s+|\s*\(\s*){_ZONE_NAME}(?![a-z0-9])", re.I)


def _zone(text: str, token: Token) -> str:
    match = _LOCAL_ZONE.search(text[:token.start]) or _AFTER_ZONE.match(text[token.end:])
    return _EN_CITIES.get(match[1].lower(), match[1].upper()) if match else ""


def _date_role(text: str, token: Token) -> str | None:
    """Only flag explicit conflicts. Never use the publication timestamp as evidence."""
    following = text[token.end:].lstrip()
    if re.match(r"(?:에\s*)?(?:밝혔|말했|전했|발표했|보도했|설명했|공지했)", following):
        return "statement"
    if re.match(r"부터|까지|(?:에\s*)?(?:개장|개관|개막|개최|시행|착공|마감|가동|시작)", following):
        return "event"
    return None


def _compare_date(a: tuple, b: tuple):
    shared = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
    if not shared or any(x != y for x, y in shared):
        return None
    if all(y is not None for x, y in zip(a, b) if x is not None):
        return _OK
    return "needs_review", "date_completed", "원문에 없는 연·월·일을 보충했습니다."


def _compare_time(a: tuple, b: tuple):
    if a[:2] == b[:2]:
        return _OK
    if a[1] == b[1] and a[0] % 12 == b[0] % 12 and not (a[2] and b[2]):
        return "needs_review", "time_half_unclear", "오전·오후를 확인할 수 없습니다."
    return None


_RULES = {"number": _compare_number, "date": _compare_date, "time": _compare_time}
