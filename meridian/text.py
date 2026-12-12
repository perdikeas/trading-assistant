"""Text helpers for grouping headlines into stories."""

from __future__ import annotations

import re

# Outlets that other feeds credit at the end of a headline ("... - FT").
_OUTLETS = (
    "FT", "Financial Times", "Reuters", "Bloomberg", "WSJ", "Wall Street Journal", "Politico",
    "Business Insider", "CNBC", "Axios", "AP", "AFP", "Nikkei", "Dow Jones", "MNI",
    "Handelsblatt", "Les Echos", "Kyodo", "Yonhap", "Sky News", "BBC", "CNN", "Fox Business",
    "NYT", "New York Times", "Washington Post", "WaPo", "Guardian", "The Information",
    "Semafor", "Punchbowl", "TASS", "RIA", "Xinhua", "Al Jazeera", "Barron's", "MarketWatch",
    "Bild", "Der Spiegel", "Le Monde", "Il Sole 24 Ore", "Jiji", "Caixin", "SCMP",
)
_PREFIX = re.compile(r"^\s*(?:FinancialJuice|FJ)\s*:\s*", re.I)
_SUFFIX = re.compile(
    r"\s+[-–—]\s+(?:" + "|".join(re.escape(o) for o in _OUTLETS) + r")\.?"
    r"(?:\s+\$[A-Z]{1,6})*\s*$")

_STOP = frozenset("""
a an the and or of to in on for at by with from as is are was were be been being has have had
it its this that these those after before over under into than then but not no new says said say
will would could may might can up down out about amid vs via per us u.s. week year month day today
what how why who when where which while more most less very just also still now amid against
through during between ahead again report reports
""".split())

_WORD = re.compile(r"[a-z][a-z'\-]+|\d+(?:[.,]\d+)?%?")

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?"
_VALUE = re.compile(
    r"(?P<cur>[$€£¥])?\s?(?P<num>" + _NUM + r")\s?"
    r"(?P<unit>%|pct\b|bps?\b|basis points?\b|k\b|m\b|mn\b|mln\b|bn\b|bln\b|billion\b|"
    r"million\b|tn\b|trillion\b)?",
    re.I)
_UNITS = {"pct": "%", "bps": "bp", "basis point": "bp", "basis points": "bp", "mn": "m",
          "mln": "m", "million": "m", "bln": "bn", "billion": "bn", "trillion": "tn"}


def strip_attribution(title: str) -> str:
    """Remove "FinancialJuice:" prefixes and "- FT" style credits."""
    return _SUFFIX.sub("", _PREFIX.sub("", title or "")).strip()


def tokens(title: str) -> set[str]:
    """Content words (crudely stemmed to 5 letters) and numbers."""
    text = strip_attribution(title).lower().replace("’", "'").replace("‘", "'")
    out = set()
    for w in _WORD.findall(text):
        if w[0].isdigit():
            out.add(w.replace(",", "."))
            continue
        w = w.strip("'-")
        if w.endswith("'s"):
            w = w[:-2]
        if len(w) < 2 or w in _STOP:
            continue
        out.add(w[:5])
    return out


def _norm_number(raw: str) -> str:
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw):
        raw = raw.replace(",", "")  # thousands separators
    else:
        raw = raw.replace(",", ".")  # decimal comma
    if "." in raw:
        raw = raw.rstrip("0").rstrip(".")
    return raw


def value_numbers(title: str) -> set[str]:
    """Numbers that state a value (percentages, basis points, prices, amounts),
    normalised. Plain counts, years and names like "G20" are ignored."""
    found = set()
    for m in _VALUE.finditer(strip_attribution(title)):
        start = m.start("num")
        if start > 0 and m.string[start - 1].isalpha():
            continue  # part of a name such as G20 or S&P500
        num, unit, cur = m.group("num"), (m.group("unit") or "").lower(), m.group("cur")
        unit = _UNITS.get(unit, unit)
        is_decimal = "." in num or ("," in num and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", num))
        if not (unit or cur or is_decimal):
            continue
        found.add(_norm_number(num) + unit)
    return found


def numbers_conflict(a: str, b: str) -> bool:
    """True if both headlines state values and share none of them
    ("CPI 2.9%" vs "CPI 3.1%"): never merge those."""
    va, vb = value_numbers(a), value_numbers(b)
    return bool(va and vb and not (va & vb))
