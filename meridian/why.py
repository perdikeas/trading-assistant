"""The "why it matters" line: one short interpretation per signal story,
written with a free local model through Ollama (never a paid or remote API).

Strict mode: directions must be right, so the model never decides them.

1. Code reads the headlines (meridian.surprise): a direction needs a
   surprise stated in the headline (actual vs forecast numbers, or words like
   "higher than expected" / "unexpectedly cuts"). A fixed rule table turns
   (event, economy, surprise) into the textbook first reaction.
2. The model only fills a form (event, economy, surprise), asked twice with
   different wording. Directions are shown only when both forms match what
   the code read; the line is then written by code ("US inflation above
   expectations → us10y up, eurusd down.").
3. Otherwise the line is the model's short channel text with no direction
   at all ("Less oil supply"); one that states a direction is rejected.
4. The final line has at most 20 words, no number (in digits or words) and
   no link that is not in the headlines.

Anything that fails is not shown; the reason is stored and logged. On the
page, a direction the market contradicted is removed later (meridian.db).
"""

from __future__ import annotations

import dataclasses
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import yaml

from . import surprise
from .direction import unsupported

MAX_HEADLINES = 3  # headlines of a story given to the model
MAX_TITLE = 300  # characters per headline in the prompt
MAX_INSTRUMENTS = 4  # focus first (tags come sorted by tier)
MAX_CHANNEL_WORDS = 12
MAX_CHARS = 160
LOOPBACK = ("127.0.0.1", "localhost", "::1")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class WhyError(Exception):
    pass


def _positive(value, name: str, kind=(int, float)) -> None:
    if isinstance(value, bool) or not isinstance(value, kind) or value <= 0:
        raise ValueError(f"{name} must be a positive number (got {value!r})")


@dataclass(frozen=True)
class WhyConfig:
    url: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:7b"
    timeout: float = 120.0  # seconds; the first call loads the model, slow on a CPU
    max_words: int = 20

    def __post_init__(self) -> None:
        # Local only: the line must never be sent to a remote or paid service.
        try:
            u = urlsplit(self.url)
            host = u.hostname
            u.port  # noqa: B018 - raises on a bad port
        except ValueError:
            raise ValueError(f"why.url {self.url!r} is not a valid URL") from None
        if (u.scheme != "http" or host not in LOOPBACK or u.username or u.password
                or u.query or u.fragment or u.path not in ("", "/")):
            raise ValueError("why.url must be a local Ollama (http://127.0.0.1:11434)")
        if not isinstance(self.model, str) or not self.model:
            raise ValueError("why.model must be a model name")
        _positive(self.timeout, "why.timeout")
        _positive(self.max_words, "why.max_words", int)


@dataclass(frozen=True)
class AlertConfig:
    enabled: bool = True
    quiet_start: str = "23:00"  # Europe/Zurich
    quiet_end: str = "07:00"
    max_age_minutes: int = 60  # never alert on a story older than this

    def __post_init__(self) -> None:
        for v in (self.quiet_start, self.quiet_end):
            if not isinstance(v, str) or not _HHMM.fullmatch(v):
                raise ValueError(f"alerts: quiet hours must be HH:MM (got {v!r})")
        if not isinstance(self.enabled, bool):
            raise ValueError("alerts.enabled must be true or false")
        _positive(self.max_age_minutes, "alerts.max_age_minutes", int)


def load_assistant_config(path: Path) -> tuple[WhyConfig, AlertConfig]:
    if not path.is_file():
        return WhyConfig(), AlertConfig()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    unknown = set(data) - {"why", "alerts"}
    if unknown:
        raise ValueError(f"{path.name}: unknown keys {sorted(unknown)}")
    out = []
    for key, cls in (("why", WhyConfig), ("alerts", AlertConfig)):
        section = data.get(key) or {}
        bad = set(section) - {f.name for f in dataclasses.fields(cls)}
        if bad:
            raise ValueError(f"{path.name}: unknown keys in {key}: {sorted(bad)}")
        out.append(cls(**section))
    return out[0], out[1]


# --- prompts ------------------------------------------------------------------------

EVENTS = ("inflation", "jobs", "unemployment", "growth", "rate_decision", "oil_inventories",
          "oil_output", "other")
ECONOMIES = ("US", "EZ", "UK", "JP", "CH", "CA", "AU", "NZ", "CN", "none")

PROMPT_FORM = """You read market news and fill in a form. Answer with JSON only, with exactly these keys:
{{"event": "...", "economy": "...", "surprise": "...", "channel": "..."}}

event: what the news reports. "inflation" (CPI, PCE, HICP, consumer prices), "jobs" (payrolls,
employment change), "unemployment" (unemployment rate, jobless claims), "growth" (GDP, retail
sales, PMI, ISM), "rate_decision" (a central bank set its interest rate), "oil_inventories"
(crude stocks), "oil_output" (OPEC or oil production), or "other".
economy: whose data or central bank. "US", "EZ" (eurozone or Germany), "UK", "JP", "CH", "CA",
"AU", "NZ", "CN", or "none".
surprise: only from what the news itself says about expectations (forecast, consensus, estimates).
"above" = the number, or the interest rate, came out higher than expected; "below" = lower than
expected; "none" = the news does not compare with expectations, says "as expected", or is only
an opinion or a preview.
channel: why it matters, cause → effect, at most 10 words, no instrument names, no market
directions.

News: US CPI YY Actual 3.1% (Forecast 2.9%, Previous 3.0%)
JSON: {{"event": "inflation", "economy": "US", "surprise": "above", "channel": "Hotter inflation → more Fed tightening priced"}}

News: RBA raises cash rate
JSON: {{"event": "rate_decision", "economy": "AU", "surprise": "none", "channel": "Tighter Australian monetary policy"}}

News: US jobless claims fall unexpectedly
JSON: {{"event": "unemployment", "economy": "US", "surprise": "below", "channel": "Fewer layoffs → firmer labour market"}}

News: OPEC+ agrees deeper output cuts
JSON: {{"event": "oil_output", "economy": "none", "surprise": "none", "channel": "Less oil supply"}}

News: {news}
JSON:"""

PROMPT_CHECK = """Three questions about the news below. Answer with JSON only:
{{"surprise": "...", "economy": "...", "event": "..."}}

1. surprise: does the news itself say the result came in higher ("above") or lower ("below")
than expected, forecast or consensus? For a central bank, "above" means a higher interest rate
than expected (a surprise hike, a bigger hike or a smaller cut) and "below" a lower one (a
surprise cut, a bigger cut or a smaller hike). In line, no comparison given, an opinion, a
preview or a forecast: "none".
2. economy: one of US, EZ (eurozone or Germany), UK, JP, CH, CA, AU, NZ, CN, none.
3. event: one of inflation, jobs, unemployment (also jobless claims), growth (GDP, retail sales,
PMI), rate_decision, oil_inventories, oil_output, other.

News: {news}
JSON:"""


def shown_inputs(titles: list[str], tags: list[tuple[str, str]]) -> tuple[list[str], list[tuple[str, str]]]:
    """The headlines and instruments used for the line."""
    return [t[:MAX_TITLE] for t in titles[:MAX_HEADLINES]], list(tags[:MAX_INSTRUMENTS])


def build_prompt(titles: list[str]) -> str:
    t, _ = shown_inputs(titles, [])
    return PROMPT_FORM.format(news=" / ".join(t))


def build_check_prompt(titles: list[str]) -> str:
    t, _ = shown_inputs(titles, [])
    return PROMPT_CHECK.format(news=" / ".join(t))


# --- reading the model's JSON ----------------------------------------------------------

def parse_json(text: str) -> dict | None:
    """The first {...} object in a reply, or None."""
    start, end = (text or "").find("{"), (text or "").rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


_ECONOMY_ALIASES = {"DE": "EZ", "GERMANY": "EZ", "EUROZONE": "EZ", "EU": "EZ", "EA": "EZ", "GB": "UK"}


def form(data) -> tuple[str, str | None, str] | None:
    """(event, economy, surprise) from a model answer, or None if it is not a
    valid form. Economy "none" is None."""
    if not isinstance(data, dict):
        return None
    event = str(data.get("event", "")).strip().lower()
    economy = str(data.get("economy", "")).strip().upper()
    economy = _ECONOMY_ALIASES.get(economy, economy)
    surp = str(data.get("surprise", "")).strip().lower()
    if event not in EVENTS or economy not in {e.upper() for e in ECONOMIES} or surp not in (
            "above", "below", "none"):
        return None
    return event, (None if economy == "NONE" else economy), surp


def matches(f: tuple[str, str | None, str] | None, r: surprise.Reading) -> bool:
    """The model's form says what the code read (economy ignored for oil)."""
    if f is None:
        return False
    event, economy, surp = f
    return (event == r.event and surp == r.surprise
            and (r.event.startswith("oil") or economy == r.economy))


# --- checking the final line ---------------------------------------------------------------

_PREFIX = re.compile(r"^(why it matters|interpretation|line|answer|channel)\s*:\s*", re.I)
_NUMBER = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")
_NUMBER_WORDS = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion|trillion|"
    r"half|double|triple|quarter)\b", re.I)
_LINK = re.compile(r"https?://|www\.|@|\b[\w-]+\.(com|org|net|io|co|ch|de|uk|info|xyz|ly|me)\b", re.I)
_UNSURE = re.compile(r"(none|unsure|unclear|n/?a|no clear channel)\W*", re.I)


def _signed_numbers(text: str) -> set[tuple[str, str]]:
    """(sign, number) pairs; sign is "-", "+" or ""; thousands commas removed."""
    out = set()
    for m in _NUMBER.finditer(text):
        before = text[max(m.start() - 2, 0):m.start()]
        sign = ""
        # a sign counts only when it stands alone ("-0.2%"), not in "10-year" or "Q-3"
        if before[-1:] in ("-", "−", "+") and not before[:-1].strip(" ").isalnum():
            sign = "-" if before[-1] in "-−" else "+"
        out.add((sign, m.group(1).replace(",", "")))
    return out


def _without_tags(text: str, tags: list[tuple[str, str]]) -> str:
    """The line without instrument ids and names (their digits are not values)."""
    for iid, name in sorted(tags, key=lambda t: -max(len(t[0]), len(t[1]))):
        for word in (name, iid):
            if word:
                text = re.sub(re.escape(word), " ", text, flags=re.I)
    return text


def clean(raw: str) -> str:
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    line = lines[0].replace("**", "").replace("->", "→").strip()
    return _PREFIX.sub("", line).strip().strip('"“”\'`').strip()


def check_line(raw: str, titles: list[str], tags: list[tuple[str, str]],
               max_words: int = 20) -> tuple[str | None, str | None]:
    """(line, None) if the text can be shown, else (None, reason)."""
    line = clean(raw)
    words = [w for w in line.split() if any(ch.isalnum() for ch in w)]
    if not words:
        return None, "empty"
    if _UNSURE.fullmatch(line):
        return None, "model unsure"
    if len(words) > max_words:
        return None, f"{len(words)} words (max {max_words})"
    if len(line) > MAX_CHARS:
        return None, f"{len(line)} characters (max {MAX_CHARS})"
    heads = " ".join(titles)
    if _LINK.search(line) and not _LINK.search(heads):
        return None, "contains a link"
    if any(unicodedata.category(ch) == "No" for ch in line):
        return None, "number-like character"
    head_words = {w.lower() for w in _NUMBER_WORDS.findall(heads)}
    for w in _NUMBER_WORDS.findall(line):
        if w.lower() not in head_words:
            return None, f"number word '{w.lower()}' not in the headline"
    allowed = _signed_numbers(heads)
    unsigned = {n for _, n in allowed}
    positive = {n for s, n in allowed if s != "-"}
    negative = {n for s, n in allowed if s == "-"}
    for sign, n in sorted(_signed_numbers(_without_tags(line, tags)), key=lambda x: line.find(x[1])):
        ok = (n in negative) if sign == "-" else (n in positive) if sign == "+" else (n in unsigned)
        if not ok:
            return None, f"number {sign}{n} not in the headline"
    return line, None


@dataclass(frozen=True)
class WhyResult:
    text: str | None  # the shown text without directions; None: nothing shown
    moves: dict[str, str] = field(default_factory=dict)  # {instrument id: up/down}, code-decided
    status: str = "ok"

    @property
    def line(self) -> str | None:
        return join_line(self.text, self.moves)


def join_line(text: str | None, moves: dict[str, str]) -> str | None:
    if not text:
        return None
    if not moves:
        return text
    return text.rstrip(" .→") + " → " + ", ".join(f"{i} {m}" for i, m in moves.items()) + "."


def compose(first_text: str, check_text: str, titles: list[str],
            tags: list[tuple[str, str]], max_words: int = 20) -> WhyResult:
    """The shown line from the two model answers and the code's reading."""
    every_title = [t[:MAX_TITLE] for t in titles]  # any headline may block a direction
    titles, tags = shown_inputs(titles, tags)
    first, second = parse_json(first_text), parse_json(check_text)
    if first is None or second is None:
        return WhyResult(None, {}, "rejected: reply not JSON")
    reading, reason = surprise.read_story(every_title)
    code_moves = surprise.moves(reading, [i for i, _ in tags])
    if reading is not None and code_moves:
        if matches(form(first), reading) and matches(form(second), reading):
            text = surprise.describe(reading)
            line, why_not = check_line(join_line(text, code_moves), titles, tags, max_words)
            if line is not None:
                return WhyResult(text, code_moves, "ok")
            reason = why_not  # pragma: no cover - code text has no numbers or links
        else:
            reason = "model form does not match the headline"
    elif reading is not None:
        reason = "no tagged instrument the rule covers"
    channel = clean(str(first.get("channel", "")))
    if not channel or _UNSURE.fullmatch(channel) or re.search(r"\bNONE\b|\bunsure\b", channel, re.I):
        return WhyResult(None, {}, "rejected: model unsure")
    if len(channel.split()) > MAX_CHANNEL_WORDS:
        return WhyResult(None, {}, f"rejected: channel too long ({len(channel.split())} words)")
    extra = unsupported(channel, {}, {})
    if extra:  # no direction was checked, so the text may not state one
        return WhyResult(None, {}, f"rejected: {extra}")
    line, why_not = check_line(channel, titles, tags, max_words)
    if line is None:
        return WhyResult(None, {}, f"rejected: {why_not}")
    return WhyResult(line, {}, f"ok: no direction ({reason})")


# --- Ollama -------------------------------------------------------------------------------

async def generate(client: httpx.AsyncClient, cfg: WhyConfig, prompt: str, as_json: bool = False) -> str:
    """The model's raw reply. Raises WhyError with a short reason."""
    body = {"model": cfg.model, "prompt": prompt, "stream": False,
            "options": {"temperature": 0.0, "num_predict": 120}}
    if as_json:
        body["format"] = "json"
    try:
        resp = await client.post(cfg.url.rstrip("/") + "/api/generate", json=body,
                                 timeout=cfg.timeout)
    except httpx.TimeoutException:
        raise WhyError(f"Ollama timed out after {cfg.timeout:.0f} s") from None
    except httpx.ConnectError:
        raise WhyError(f"Ollama not reachable at {cfg.url} (is it running?)") from None
    except httpx.HTTPError as exc:
        raise WhyError(f"Ollama: {type(exc).__name__}") from None
    if resp.status_code != 200:
        detail = ""
        try:
            detail = str(resp.json().get("error", ""))[:100]
        except (ValueError, AttributeError):
            pass
        raise WhyError(f"Ollama HTTP {resp.status_code}" + (f": {detail}" if detail else ""))
    try:
        data = resp.json()
    except ValueError:
        raise WhyError("Ollama reply not JSON") from None
    text = data.get("response") if isinstance(data, dict) else None
    if not isinstance(text, str):
        raise WhyError("Ollama reply has no text")
    return text


async def write_line(client: httpx.AsyncClient, cfg: WhyConfig, titles: list[str],
                     tags: list[tuple[str, str]]) -> WhyResult:
    """Ask twice (form + channel, then the form again in other words) and
    compose the line. Raises WhyError if Ollama can't be used."""
    first = await generate(client, cfg, build_prompt(titles), as_json=True)
    second = await generate(client, cfg, build_check_prompt(titles), as_json=True)
    return compose(first, second, titles, tags, cfg.max_words)
