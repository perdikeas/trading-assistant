"""Fixed market conventions: what a move of an instrument means for
currencies and asset classes (USD/CAD up = Canadian dollar weaker; a yield up
= bond prices down), and which asset moves a piece of text states.

Used to reject text that states a direction no checked rule backs (a model's
channel text "→ weaker euro" when no direction was decided), and to notice a
headline that itself reports the opposite of the textbook move.
"""

from __future__ import annotations

import re

# Currency pairs: (base, quote). Up = base stronger, quote weaker.
PAIRS = {
    "eurusd": ("EUR", "USD"), "gbpusd": ("GBP", "USD"), "usdjpy": ("USD", "JPY"),
    "usdchf": ("USD", "CHF"), "usdcad": ("USD", "CAD"), "audusd": ("AUD", "USD"),
    "nzdusd": ("NZD", "USD"), "eurchf": ("EUR", "CHF"),
}
USD_INDEX = {"dxy"}
OIL = {"wti", "brent"}
GOLD = {"gold"}

# Longer names first, so "canadian dollar" is not read as "dollar".
_ASSETS = [
    ("dollar index", "USD"), ("canadian dollar", "CAD"), ("australian dollar", "AUD"),
    ("aussie dollar", "AUD"),
    ("new zealand dollar", "NZD"), ("swiss franc", "CHF"), ("bond prices", "BONDS"),
    ("loonie", "CAD"), ("aussie", "AUD"), ("kiwi", "NZD"), ("greenback", "USD"),
    ("dollar", "USD"), ("usd", "USD"), ("euro", "EUR"), ("eur", "EUR"), ("yen", "JPY"),
    ("jpy", "JPY"), ("franc", "CHF"), ("chf", "CHF"), ("sterling", "GBP"), ("pound", "GBP"),
    ("gbp", "GBP"), ("cad", "CAD"), ("aud", "AUD"), ("nzd", "NZD"),
    ("yields", "YIELDS"), ("yield", "YIELDS"), ("bonds", "BONDS"), ("treasuries", "BONDS"),
    ("oil", "OIL"), ("crude", "OIL"), ("gold", "GOLD"),
    ("stocks", "STOCKS"), ("equities", "STOCKS"), ("shares", "STOCKS"),
    # names a headline uses for a market (review: "US CPI higher than expected;
    # S&P 500 rallies" must count as a stated move)
    ("buck", "USD"), ("cable", "GBP"), ("gilts", "BONDS"), ("bunds", "BONDS"), ("jgbs", "BONDS"),
    ("wall street", "STOCKS"), ("s&p 500", "STOCKS"), ("s&p", "STOCKS"), ("nasdaq", "STOCKS"),
    ("dow", "STOCKS"), ("nikkei", "STOCKS"), ("ftse", "STOCKS"), ("dax", "STOCKS"),
    ("stoxx", "STOCKS"), ("asx", "STOCKS"), ("tsx", "STOCKS"),
]
_UP = re.compile(r"\b(stronger|strengthens?|strengthen(ing|ed)|firmer|rall(y|ies|ied)|gain(s|ed)?|"
                 r"rises?|rising|rose|higher|up|jump(s|ed)?|surge(s|d)?|appreciat\w*|support for|"
                 r"boost(s|ed)?|lifts?|lifted|climb(s|ed)?|soar(s|ed)?|spike(s|d)?|advance(s|d)?|"
                 r"rebound(s|ed)?|recover(s|ed)?)\b")
_DOWN = re.compile(r"\b(weaker|weakens?|weaken(ing|ed)|softer|falls?|falling|fell|lower|down|"
                   r"slides?|slid|slips?|slipped|drops?|dropped|plunge(s|d)?|depreciat\w*|pressure on|"
                   r"hit to|sinks?|sank|tumble(s|d)?|slump(s|ed)?|sag(s|ged)?|retreat(s|ed)?|"
                   r"dips?|dipped|declin(e|es|ed)|eases?|eased|loses?|lost)\b")
_SPLIT = re.compile(r"→|->|,|;|\band\b")
OPPOSITE = {"up": "down", "down": "up"}


def implied(iid: str, group: str, move: str) -> set[tuple[str, str]]:
    """What a move of one instrument means for currencies and asset classes."""
    other = OPPOSITE[move]
    out = {(iid, move)}
    if iid in PAIRS:
        base, quote = PAIRS[iid]
        out |= {(base, move), (quote, other)}
    elif iid in USD_INDEX:
        out.add(("USD", move))
    elif group == "yields":
        out |= {("YIELDS", move), ("BONDS", other)}
    elif iid in OIL:
        out.add(("OIL", move))
    elif iid in GOLD:
        out.add(("GOLD", move))
    elif group == "indices":
        out.add(("STOCKS", move))
    return out


def claims(text: str, ids: set[str] = frozenset()) -> set[tuple[str, str]]:
    """(asset, up/down) stated in a line, one per clause with one asset and
    one clear direction."""
    out = set()
    for clause in _SPLIT.split(text.lower()):
        rest = f" {clause} "
        found = []
        for iid in ids:
            if re.search(rf"\b{re.escape(iid)}\b", rest):
                found.append(iid)
                rest = re.sub(rf"\b{re.escape(iid)}\b", " ", rest)
        for name, asset in _ASSETS:
            pattern = rf"\b{re.escape(name)}\b"
            if re.search(pattern, rest):
                found.append(asset)
                rest = re.sub(pattern, " ", rest)
        up, down = bool(_UP.search(rest)), bool(_DOWN.search(rest))
        if len(set(found)) == 1 and up != down:
            out.add((found[0], "up" if up else "down"))
    return out


def unsupported(channel: str, moves: dict[str, str], groups: dict[str, str]) -> str | None:
    """A direction stated in the channel that no agreed move backs, e.g.
    "higher yields" when no yield instrument is in the line: the channel
    text must not say more than the checked directions do."""
    backed = set()
    for iid, move in moves.items():
        backed |= implied(iid, groups.get(iid, ""), move)
    for asset, way in sorted(claims(channel, set(moves))):
        if (asset, way) not in backed:
            return f"{asset} {way} not backed by a checked direction"
    return None
