"""Strict mode for "why it matters" directions: code, not the model, decides
which way an instrument should move.

A direction needs a surprise stated in the headline itself: actual vs
forecast numbers, or explicit words ("higher than expected", "beats
forecasts", "unexpectedly cuts"). The headline is read into a Reading
(event, economy, surprise) and a small fixed rule table turns that into the
textbook first reaction of the tagged instruments.

Anything unclear gives no direction: speculation or comment ("could",
"Fed's Zorn: ..."), results in line, several economies or events in one
headline, a headline that itself states the opposite move, an event the
table does not cover. Missing a direction is acceptable; a wrong one is not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .direction import _ASSETS, _SPLIT, PAIRS, claims, implied

# --- what a headline is about ----------------------------------------------------------

EVENTS = {  # order matters only for readability; several found -> no direction
    "inflation": r"\b(cpi|hicp|pce|inflation|consumer prices?)\b",
    "unemployment": r"\b(unemployment|jobless)\b",
    "jobs": r"\b(payrolls?|nfp|jobs|employment|hiring|adp)\b",
    "growth": r"\b(gdp|retail sales|pmi|ism)\b",
    "oil_inventories": r"\b(crude|oil)\b(\s+\S+){0,2}?\s+(inventor(y|ies)|stocks?|stockpiles?)\b",
    "oil_output": r"\bopec\b|\b(oil|crude)\s+(output|production|supply)\b",
    # covered by no rule: their presence makes a headline "not covered" or ambiguous
    "other": (r"\b(ppi|producer prices?|housing|home sales|consumer confidence|sentiment|ifo|zew|"
              r"earnings|revenue|profit|exports?|imports?|trade balance|auction|tariffs?)\b"),
}
BANKS = (r"\b(fed|fomc|federal reserve|ecb|european central bank|boe|bank of england|boj|"
         r"bank of japan|snb|swiss national bank|boc|bank of canada|rba|reserve bank of australia|"
         r"rbnz|reserve bank of new zealand)\b")
_RATE_WORDS = (r"\b(rate decision|rates?|cash rate|bank rate|ocr|hikes?|hiked|cuts?|raises?|"
               r"raised|lowers?|lowered|holds?|keeps?|leaves?)\b")

ECONOMY_WORDS = {
    "US": r"\bu\.s\.|\bunited states\b|\bfed\b|\bfomc\b|\bfederal reserve\b",
    "EZ": (r"\beuro ?zone\b|\beuro area\b|\becb\b|\beuropean central bank\b|\bgerman(y)?\b|"
           r"\bbundesbank\b"),
    "UK": r"\bu\.k\.|\bbritain\b|\bbritish\b|\bunited kingdom\b|\bboe\b|\bbank of england\b",
    "JP": r"\bjapan('s)?\b|\bjapanese\b|\bboj\b|\bbank of japan\b|\btokyo\b",
    "CH": r"\bswiss\b|\bswitzerland\b|\bsnb\b",
    "CA": r"\bcanada('s)?\b|\bcanadian\b|\bboc\b|\bbank of canada\b",
    "AU": r"\baustralia('s)?\b|\baustralian\b|\brba\b|\baussie\b",
    "NZ": r"\bnew zealand\b|\brbnz\b",
    "CN": r"\bchina('s)?\b|\bchinese\b|\bpboc\b",
    "OTHER": (r"\b(france|french|italy|italian|spain|spanish|india|indian|korea|korean|brazil|"
              r"mexico|mexican|sweden|swedish|norway|norwegian|turkey|turkish|russia|russian|saudi|"
              r"south africa|singapore|hong kong|taiwan|poland|polish)\b"),
}
CODES = {"US": "US", "USA": "US", "EZ": "EZ", "EU": "EZ", "DE": "EZ", "UK": "UK", "GB": "UK",
         "JP": "JP", "CH": "CH", "CA": "CA", "AU": "AU", "NZ": "NZ", "CN": "CN"}
_CODE = re.compile(r"\b(" + "|".join(CODES) + r")\b")  # upper case, on the original text

# economy -> (currency, yield ids, stock index ids)
MARKETS = {
    "US": ("USD", {"us3m", "us2y", "us5y", "us10y", "us20y", "us30y"}, {"us500", "us100", "us30", "rty"}),
    "EZ": ("EUR", {"de10y"}, {"ger40", "eu50"}),
    "UK": ("GBP", {"uk10y"}, {"uk100"}),
    "JP": ("JPY", {"jp10y"}, {"jpn225"}),
    "CH": ("CHF", {"ch10y"}, {"smi"}),
    "CA": ("CAD", {"ca10y"}, set()),
    "AU": ("AUD", {"au10y"}, {"asx200"}),
    "NZ": ("NZD", {"nz10y"}, set()),
}
OIL = ("wti", "brent")

# (event) -> moves for a surprise "above" (a higher number, or a higher rate than
# expected); a surprise "below" flips them. Textbook first reactions only.
RULES = {
    "inflation": {"CCY": 1, "YIELDS": 1, "STOCKS": -1},
    "rate_decision": {"CCY": 1, "YIELDS": 1, "STOCKS": -1},
    "jobs": {"CCY": 1, "YIELDS": 1},
    "growth": {"CCY": 1, "YIELDS": 1},
    "unemployment": {"CCY": -1, "YIELDS": -1},  # more unemployment = weaker economy
    "oil_inventories": {"OIL": -1},  # more oil in storage
    "oil_output": {"OIL": -1},  # more oil pumped
}
NAMES = {"US": "US", "EZ": "Eurozone", "UK": "UK", "JP": "Japan", "CH": "Swiss", "CA": "Canada",
         "AU": "Australia", "NZ": "New Zealand", "CN": "China"}
NOUNS = {"inflation": "inflation", "jobs": "jobs data", "unemployment": "unemployment",
         "growth": "activity data"}

# --- words ---------------------------------------------------------------------------------

UP = set("""rise rises rose risen rising jump jumps jumped surge surges surged climb climbs climbed
accelerate accelerates accelerated increase increases increased grow grows grew growing expand
expands expanded gain gains gained add adds added build builds built hike hikes hiked raise
raises raised lift lifts lifted soar soars soared rebound rebounds rebounded spike spikes
spiked""".split())
DOWN = set("""fall falls fell fallen falling drop drops dropped decline declines declined slow slows
slowed ease eases eased cool cools cooled contract contracts contracted contraction shrink
shrinks shrank shrunk slump slumps slumped plunge plunges plunged lose loses lost cut cuts
cutting lower lowers lowered reduce reduces reduced draw draws drew slide slides slid dip dips
dipped decelerate decelerates decelerated tumble tumbles tumbled sink sinks sank""".split())
NEUTRAL = set("""hold holds held keep keeps kept leave leaves left maintain maintains maintained
stay stays stayed remain remains remained unchanged steady pause pauses paused""".split())

EXP = (r"(expectations?|expected|forecasts?|estimates?|consensus|predictions?|anticipated|"
       r"projections?|f'casts?|est\.?|exp\.?)")
_GAP = r"(?:\s+\S+){0,3}?\s+"
_LEVEL = re.compile(rf"\b(higher|above|hotter|greater|firmer|lower|below|cooler|softer)\b(?:\s+than)?{_GAP}{EXP}(?!\w)")
_QUALITY = re.compile(rf"\b(better|stronger|worse|weaker)\s+than{_GAP}{EXP}(?!\w)"
                      rf"|\b(beats?|beating|misses|miss|missed|missing|disappoints?|disappointed)\b{_GAP}{EXP}(?!\w)"
                      rf"|\b(beats?|beating|misses|miss|missed|missing|disappoints?|disappointed)\s+{EXP}(?!\w)")
_TOPS = re.compile(rf"\b(tops?|topped|exceeds?|exceeded|surpass(?:es|ed)?|outpaces?|outpaced)\b(?:{_GAP}|\s+){EXP}(?!\w)"
                   rf"|\b(short of|undershoots?|undershot){_GAP}{EXP}(?!\w)|\b(short of|undershoots?|undershot)\s+{EXP}(?!\w)")
_MORE = re.compile(rf"\b(more|less|bigger|larger|smaller|faster|slower|deeper)\s+than(?:\s+\S+){{0,2}}?\s+{EXP}(?!\w)")
_BARE = re.compile(r"\b(beats?|beating|miss(?:es|ed|ing)?|disappoint\w*|tops?|topped|"
                   r"exceed\w*|surpass\w*|outpac\w*|short of|undershoot\w*|undershot)\b")
_SURPRISE = re.compile(r"\b(unexpectedly|surprisingly|unexpected|surprise[sd]?|surprising)\b")

LEVEL_SIGN = {"higher": 1, "above": 1, "hotter": 1, "greater": 1, "firmer": 1,
              "lower": -1, "below": -1, "cooler": -1, "softer": -1}
MORE_SIGN = {"more": 1, "bigger": 1, "larger": 1, "faster": 1, "deeper": 1,
             "less": -1, "smaller": -1, "slower": -1}

_GUARD = re.compile(r"\?|\b(could|may|might|would|should|will|possible|possibly|likely|seen|poll|"
                    r"preview|expects?|expected to|set to|on track|risks?|warns?|says?|said|if|not|"
                    r"no|never|neither|nor|hardly|scarcely|fails?|failed|inflation expectations|"
                    r"last (week|month|quarter|year)|due|ahead)\b|"
                    r"n't\b|\b\w+'s \w+:")
_MONTH_MAY = re.compile(r"\b(in|for|of|since|from|during|until|by|through|late|early|mid) may\b|"
                        r"\bmay (\d|data|figures?|reading|print)")
# guidance, timing or market pricing, not a result: "ECB unexpectedly delays rate cut"
_NOT_A_RESULT = re.compile(r"\b(delay\w*|postpon\w*|signal\w*|hint\w*|flags?|flagged|scrap\w*|"
                           r"paus\w*|split\w*|consider\w*|debat\w*|weigh\w*|discuss\w*|"
                           r"opens? the door|rules? out|pushe?s? back|bets?|odds|pric(es|ed|ing) in)\b")
_SPEAKER = re.compile(r"([^:]*):\s")  # a label before ": " that names no event is a speaker
_INLINE = re.compile(r"\b(as expected|in line|inline|match(es|ed|ing)?|as forecast|as anticipated|"
                     r"meets? expectations|met expectations)\b")

# --- numbers ---------------------------------------------------------------------------------

_NUM = r"(?<![\w.])([-+−]?\d[\d,]*(?:\.\d+)?)\s?(%|k|m|mln|b|bn|bln|bps?|basis points)?(?![\w])"
_PERIOD = r"(?:\s*(?:y/y|m/m|q/q|yoy|mom|qoq|annuali[sz]ed|saar))?"
_FWORD = r"(?:forecast|fcst|f'cast|expected|exp\.?|est\.?|estimate|consensus)"
_COMPARE = [
    re.compile(rf"\bactual\s*{_NUM}\s*\(?\s*{_FWORD}\s*:?\s*{_NUM}"),
    re.compile(rf"{_NUM}{_PERIOD}(?:\s+[a-z/]+){{0,3}}?\s*,?\s*(?:vs\.?|versus)\s+(?:an?\s+)?{_NUM}\s+{_FWORD}"),
    re.compile(rf"{_NUM}{_PERIOD}(?:\s+[a-z/]+){{0,3}}?\s*,?\s*(?:vs\.?|versus)\s+(?:the\s+)?{_FWORD}\s+{_NUM}"),
    re.compile(rf"{_NUM}{_PERIOD}\s*\(\s*{_FWORD}\s*:?\s*{_NUM}"),
]
SCALE = {None: 1, "k": 1e3, "m": 1e6, "mln": 1e6, "b": 1e9, "bn": 1e9, "bln": 1e9}


def _kind(unit: str | None) -> str:
    if unit == "%":
        return "pct"
    if unit in ("bp", "bps", "basis points"):
        return "bp"
    return "count" if unit else "plain"


def _value(num: str, unit: str | None) -> float:
    return float(num.replace(",", "").replace("−", "-")) * SCALE.get(unit, 1)


_THOUSANDS = re.compile(r"[-+−]?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
# a change named by a fall word ("falls 0.5%", "a 0.5% drop", "draw 2.1M"): an
# unsigned number may mean -0.5 or 0.5, so the comparison has no clear sign
_FALL_WORDS = DOWN | {"loss", "losses", "decrease", "decreases", "decreased", "deficit", "outflow",
                      "down", "negative", "minus"}


_OTHER_NUMBER = re.compile(r"\b(yields?|treasur(y|ies)|bunds?|gilts?|jgbs?|\d+-?(year|yr)|average|"
                           r"revised|revision|prior|previous)\b")


def _unclear(text: str, m: re.Match) -> bool:
    """The compared number is not the release's own level: a change after a
    fall word, an expected "draw", or a number of something else ("10-year
    yield 4.5% vs 4.2% expected", "prior revised 3.3% vs ...")."""
    before = _tokens(text[:m.start(1)])[-3:]
    if _OTHER_NUMBER.search(" ".join(before)):
        return True
    after = _tokens(text[m.end():])[:1]
    if any(w in _FALL_WORDS for w in after):  # "vs 1.5M expected draw"
        return True
    if m.group(1)[0] in "-+−":
        return False
    between = _tokens(text[m.end(2) if m.group(2) else m.end(1):m.start(3)])
    if any(w in _FALL_WORDS for w in between):
        return True
    if before and before[-1] in ("to", "at"):  # "falls to 4.1%": a level, not a change
        return False
    # "GDP contraction of 0.5%", "shrinks an annualised 0.5%", "down 0.5%"
    return any(w in _FALL_WORDS for w in before if w != "by")


# any "number vs number" or "number (number": one more of these than labelled
# comparisons means a second figure ("CPI 3.4% vs 3.5% expected, core 3.6% vs 3.5%")
_ANY_PAIR = re.compile(rf"{_NUM}{_PERIOD}\s*,?\s*(?:(?:vs\.?|versus)\s+(?:an?\s+|the\s+)?|\(\s*)"
                       rf"(?:{_FWORD}\s*:?\s*)?{_NUM}")


def _comparisons(text: str) -> list[tuple[int, str]]:
    """(sign of actual - forecast, unit kind) for each comparison found."""
    out = []
    for pat in _COMPARE:
        for m in pat.finditer(text):
            a, ua, f, uf = m.group(1), m.group(2), m.group(3), m.group(4)
            ka, kf = _kind(ua), _kind(uf)
            if ka != kf and "plain" not in (ka, kf) or {ka, kf} == {"plain", "bp"}:
                out.append((0, "mismatch"))
                continue
            if any("," in n and not _THOUSANDS.fullmatch(n) for n in (a, f)):
                out.append((0, "mismatch"))  # "1,9%": a decimal comma, or a typo
                continue
            va, vf = _value(a, ua), _value(f, uf)
            if ka != kf and va and vf and not 0.1 <= abs(va / vf) <= 10:
                out.append((0, "mismatch"))  # "4.2% vs 4,100": not the same thing
                continue
            kind = "bp" if "bp" in (ka, kf) else ka if ka != "plain" else kf
            if kind != "bp" and _unclear(text, m):
                out.append((0, "mismatch"))
                continue
            diff = va - vf
            out.append(((diff > 0) - (diff < 0), kind))
    if out and len(_ANY_PAIR.findall(text)) > len(out):
        out.append((0, "mismatch"))  # an unlabelled second figure: which one counts is unclear
    kinds = {k for _, k in out} - {"plain", "mismatch"}
    if len(kinds) > 1:  # "PCE 2.5% vs 2.7% expected; claims 220K vs 230K": two releases
        out.append((0, "mismatch"))
    return out


def compare(text: str) -> str | None:
    """"above", "below", "inline" from actual vs forecast numbers, "conflict"
    when they disagree, None when there are none (or the units differ)."""
    found = _comparisons(_normalise(text))
    if not found or any(k == "mismatch" for _, k in found):
        return None
    signs = {s for s, _ in found}
    if len(signs) > 1:
        return "conflict"
    return {1: "above", -1: "below", 0: "inline"}[signs.pop()]


# --- reading a headline ----------------------------------------------------------------------

@dataclass(frozen=True)
class Reading:
    event: str
    economy: str | None  # None for oil events (global)
    surprise: str  # "above" | "below"
    basis: str  # "numbers" | "words"


def _normalise(text: str) -> str:
    t = text.lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", t)  # higher-than-expected -> higher than expected
    return re.sub(r"\s+", " ", t).strip()


def _tokens(text: str) -> list[str]:
    return [w.strip(".,;:!()'\"") for w in text.split()]


def _verb_sign(tokens: list[str]) -> int | None:
    """+1 / -1 for the first up or down verb in tokens; None for a neutral
    verb (holds, keeps) or none."""
    for w in tokens:
        if w in NEUTRAL:
            return None
        if w in UP:
            return 1
        if w in DOWN:
            return -1
    return None


_ASSET_NAME = re.compile(r"\b(" + "|".join(re.escape(n) for n, _ in _ASSETS) + r")\b")
_CLAUSE_END = re.compile(r"[,;]|→|->|\b(after|as|despite|following|on|amid|while|post|before|when|"
                         r"and|but|though|although)\b")


def _clause(t: str, start: int, end: int) -> tuple[int, int]:
    """Bounds of the clause around t[start:end]."""
    lo = max((m.end() for m in _CLAUSE_END.finditer(t, 0, start)), default=0)
    nxt = _CLAUSE_END.search(t, end)
    return lo, nxt.start() if nxt else len(t)


def _names_event(text: str, event: str) -> bool:
    if event == "rate_decision":
        return bool(re.search(BANKS, text) or re.search(r"\b(rates?|hikes?|cuts?)\b", text))
    return bool(re.search(EVENTS[event], text))


def _about_other(t: str, m: re.Match, event: str) -> bool:
    """The surprise sits in a clause with its own subject that is not the
    release: "Fed cuts rates; dissent higher than expected", "US CPI rises,
    energy prices lower than expected"."""
    lo, hi = _clause(t, m.start(), m.end())
    if _names_event(t[lo:hi], event):
        return False
    return any(w for w in _tokens(t[lo:m.start()]))


def _about_market(t: str, m: re.Match, event: str) -> bool:
    """The surprise sits in a clause about a market, not the release: "Oil
    unexpectedly jumps as US jobless claims fall", "Gold rises more than expected"."""
    lo, hi = _clause(t, m.start(), m.end())
    clause = t[lo:hi]
    return bool(_ASSET_NAME.search(clause)) and not _names_event(clause, event)


def _word_signs(t: str, event: str) -> list[int | None]:
    """+1 (above) / -1 (below) for each stated surprise; None when one is
    stated but its direction can't be told."""
    out: list[int | None] = []
    for pat in (_LEVEL, _QUALITY, _TOPS, _MORE):
        for m in pat.finditer(t):
            if not _about_market(t, m, event) and _about_other(t, m, event):
                out.append(None)  # a surprise in something else: sign unclear
    for m in _LEVEL.finditer(t):
        if not _about_market(t, m, event):
            out.append(LEVEL_SIGN[m.group(1)])
    for m in _QUALITY.finditer(t):
        if _about_market(t, m, event):
            continue
        word = next(g for g in m.groups()[:-1] if g and g not in ("than",))
        good = 1 if word.startswith(("better", "stronger", "beat")) else -1
        if event in ("jobs", "growth"):
            out.append(good)
        elif event == "unemployment":
            out.append(-good)
        elif event == "inflation" and not word.startswith(("better", "worse")):
            # "CPI beats forecast", "stronger inflation": a higher number; but
            # "inflation falls, beating expectations" has no clear sign
            verb = _verb_sign([w for w in _tokens(t) if w in UP | DOWN])
            out.append(None if verb is not None and verb != good else good)
        else:  # "better inflation" or "a weaker rate decision" has no clear sign
            out.append(None)
    tops = list(_TOPS.finditer(t))
    for m in tops:
        if not _about_market(t, m, event):
            out.append(1 if m.group(1) else -1)
    if len(_BARE.findall(t)) > len(list(_QUALITY.finditer(t))) + len(tops):
        out.append(None)  # "..., but German GDP misses": a verdict with no expectation named
    for m in _MORE.finditer(t):
        if _about_market(t, m, event):
            continue
        before = _verb_sign(list(reversed(_tokens(t[:m.start()])[-5:])))
        after = _verb_sign(_tokens(t[m.end():])[:3])
        if before is not None and after is not None and before != after:
            verb = None  # "Kiwi rises after RBNZ delivers bigger-than-expected rate cut"
        else:
            verb = before if before is not None else after
        out.append(None if verb is None else verb * MORE_SIGN[m.group(1)])
    for m in _SURPRISE.finditer(t):
        lo, hi = _clause(t, m.start(), m.end())
        if not _names_event(t[lo:hi], event):  # "Oil unexpectedly jumps as US claims fall"
            continue
        verb = _verb_sign(_tokens(t[m.end():hi])[:4])
        if verb is None and m.group(1) in ("unexpectedly", "surprisingly"):
            verb = _verb_sign(list(reversed(_tokens(t[lo:m.start()])[-3:])))
        if verb is not None:
            out.append(verb)
    return out


_BARE_LEVEL = re.compile(r"\b(higher|lower|hotter|cooler|softer|firmer|above|below|stronger|weaker|"
                         r"better|worse)\b")


def _contrast(t: str) -> bool:
    """A comparison word left after the stated surprises are removed, in a
    clause about no market: "US core PCE higher than expected but headline
    lower" has two results, and which one counts is unclear."""
    for pat in (_LEVEL, _QUALITY, _TOPS, _MORE):
        t = pat.sub(" ; ", t)
    for part in _CONNECTOR.split(t):
        for clause in _SPLIT.split(part):
            if _BARE_LEVEL.search(clause) and not _ASSET_NAME.search(clause):
                return True
    return False


def _economies(original: str, t: str) -> set[str]:
    found = {CODES[c] for c in _CODE.findall(original)}
    found |= {e for e, p in ECONOMY_WORDS.items() if re.search(p, t)}
    return found


def _events(t: str) -> set[str]:
    found = {e for e, p in EVENTS.items() if re.search(p, t)}
    if re.search(BANKS, t) and re.search(_RATE_WORDS, t):
        found.add("rate_decision")
    if "oil_inventories" in found:
        found.discard("growth")  # "crude stocks" is not about stocks
    return found


def read(headline: str) -> tuple[Reading | None, str]:
    """(Reading, "ok") or (None, why there is no direction)."""
    t = _normalise(headline)
    if _GUARD.search(_MONTH_MAY.sub("month", t)):
        return None, "speculation or comment"
    if _NOT_A_RESULT.search(t):
        return None, "speculation or comment"
    speaker = _SPEAKER.match(t)
    if speaker and not _events(speaker.group(1)):
        return None, "speculation or comment"  # "Fed Chair Zorn: inflation higher than expected"
    if _INLINE.search(t):
        return None, "in line with expectations"
    events = _events(t)
    covered = events - {"other"}
    if not covered:
        return None, "no covered event"
    if len(events) > 1:
        return None, "several events"
    event = covered.pop()
    econ = _economies(headline, t)
    economy = None
    if not event.startswith("oil"):
        if len(econ) > 1:
            return None, "several economies"
        if not econ or econ == {"OTHER"}:
            return None, "no economy"
        economy = econ.pop()
    elif len(econ - {"OTHER"}) == 1:
        economy = next(iter(econ - {"OTHER"}))
    numbers = compare(t)
    if numbers == "inline":
        return None, "in line with expectations"
    signs: list[int | None] = []
    basis = "words"
    if numbers in ("above", "below"):
        basis = "numbers"
        sign = 1 if numbers == "above" else -1
        if any(k == "bp" for _, k in _comparisons(t)):  # a size, not a level: needs hike or cut
            # every up/down word must agree: in "Dollar falls after Fed raises rates by
            # 50bp vs 25bp expected" the first verb is the dollar's, not the Fed's
            verbs = {1 if w in UP else -1 for w in _tokens(t) if w in UP | DOWN}
            sign = sign * verbs.pop() if len(verbs) == 1 else None
        signs.append(sign)
    elif numbers == "conflict":
        return None, "conflicting surprises"
    signs += _word_signs(t, event)
    if not signs or signs == [None]:
        return None, "no stated surprise"
    if None in signs or len(set(signs)) > 1 or _contrast(t):
        return None, "conflicting surprises"
    reading = Reading(event, economy, "above" if signs[0] > 0 else "below", basis)
    if _states_opposite(headline, reading):
        return None, "headline states the opposite move"
    return reading, "ok"


def _asset_moves(r: Reading) -> dict[str, int]:
    """Rule moves for currencies, yields, stocks, oil (+1 up, -1 down)."""
    sign = 1 if r.surprise == "above" else -1
    out = {}
    for asset, way in RULES[r.event].items():
        if asset == "CCY":
            if r.economy in MARKETS:
                out[MARKETS[r.economy][0]] = way * sign
        else:
            out[asset] = way * sign
    return out


def _states_opposite(headline: str, r: Reading) -> bool:
    """The headline itself says a currency or yields moved against the rule
    ("Euro jumps after ECB unexpectedly cuts"): the market knows more."""
    expected = _asset_moves(r)
    if "YIELDS" in expected:
        expected["BONDS"] = -expected["YIELDS"]
    home = MARKETS.get(r.economy or "", (None,))[0]
    text = _normalise(headline)
    for pat in (_LEVEL, _QUALITY, _TOPS, _MORE):  # "lower than expected" is the data, not a market
        text = pat.sub(" ", text)
    text = _PAIR_NAME.sub(lambda m: m.group(1) + m.group(2), text)
    found = set()
    for part in _CONNECTOR.split(text):  # "Sterling rises after UK inflation unexpectedly falls"
        for clause in _SPLIT.split(part):
            for iid, way in claims(clause, _PAIR_IDS):
                if iid == "GOLD" or iid in ("OIL", "STOCKS") and _STORAGE.search(clause):
                    continue  # "crude stocks rise", "oil output falls": not prices
                found |= implied(iid, "", way) if iid in _PAIR_IDS else {(iid, way)}
    for asset, way in found:
        sign = 1 if way == "up" else -1
        if asset in expected and expected[asset] != sign:
            return True
        # another currency moving the same way as the home one: which way the
        # pair goes is unclear ("US CPI above expectations; yen strengthens")
        if asset in _CURRENCIES and asset != home and home in expected and expected[home] == sign:
            return True
    return False


_PAIR_IDS = set(PAIRS) | {"dxy"}
_CURRENCIES = {c for pair in PAIRS.values() for c in pair}
_PAIR_NAME = re.compile(r"\b(" + "|".join(sorted(_CURRENCIES)).lower() + r")\s?[/-]?\s?("
                        + "|".join(sorted(_CURRENCIES)).lower() + r")\b")
_STORAGE = re.compile(r"\b(inventor\w*|stockpiles?|output|production|supply|draws?|builds?|"
                      r"crude stocks|oil stocks|gasoline|distillates?|cushing)\b")
_CONNECTOR = re.compile(r"\b(after|as|despite|following|on|amid|while|post|before|when)\b")


NON_BLOCKING = {"no stated surprise", "no covered event", "no economy"}


def read_story(titles: list[str]) -> tuple[Reading | None, str]:
    """One reading for a story's headlines. Headlines with nothing to say are
    ignored; any other problem, or two headlines that disagree, blocks it."""
    readings, first_reason = [], None
    for title in titles:
        r, reason = read(title)
        if r is None:
            if reason not in NON_BLOCKING:
                return None, reason
            first_reason = first_reason or reason
            continue
        readings.append(r)
    if not readings:
        return None, first_reason or "no stated surprise"
    keys = {(r.event, r.economy, r.surprise) for r in readings}
    if len(keys) > 1:
        return None, "headlines disagree"
    basis = "numbers" if any(r.basis == "numbers" for r in readings) else "words"
    r = Reading(readings[0].event, readings[0].economy, readings[0].surprise, basis)
    if any(_states_opposite(title, r) for title in titles):  # "Dollar slides after US data"
        return None, "headline states the opposite move"
    return r, "ok"


def moves(reading: Reading | None, ids: list[str]) -> dict[str, str]:
    """{instrument id: "up" | "down"} for the tagged ids the rule covers, in tag order."""
    if reading is None:
        return {}
    assets = _asset_moves(reading)
    ccy, ylds, idx = MARKETS.get(reading.economy or "", (None, set(), set()))
    out = {}
    for iid in ids:
        way = None
        if iid in PAIRS and ccy in assets:
            base, quote = PAIRS[iid]
            way = assets[ccy] if base == ccy else -assets[ccy] if quote == ccy else None
        elif iid == "dxy" and ccy == "USD" and ccy in assets:
            way = assets[ccy]
        elif iid in ylds and "YIELDS" in assets:
            way = assets["YIELDS"]
        elif iid in idx and "STOCKS" in assets:
            way = assets["STOCKS"]
        elif iid in OIL and "OIL" in assets:
            way = assets["OIL"]
        if way:
            out[iid] = "up" if way > 0 else "down"
    return out


def describe(r: Reading) -> str:
    """Short plain text of the reading, e.g. "US inflation above expectations"."""
    if r.event == "rate_decision":
        tone = "hawkish" if r.surprise == "above" else "dovish"
        return f"{NAMES.get(r.economy, r.economy)} rate decision more {tone} than expected"
    if r.event == "oil_inventories":
        return f"Crude inventories {r.surprise} expectations"
    if r.event == "oil_output":
        return f"Oil output {r.surprise} expectations"
    return f"{NAMES.get(r.economy, r.economy)} {NOUNS[r.event]} {r.surprise} expectations"
