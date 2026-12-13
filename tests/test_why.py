"""The "why it matters" line: prompt, checking the model's reply, the Ollama
client. Pure logic plus a mocked HTTP transport; headlines are invented."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from meridian import why

from .conftest import REAL_GENERATE


# --- checking the reply -----------------------------------------------------------

HEAD = ["Zembla CPI rises 3.1% in November, above 2.9% forecast"]
TAGS = [("us10y", "US 10Y yield"), ("us100", "Nasdaq 100")]


@pytest.mark.parametrize("raw,line", [
    ("Hotter CPI → higher yields → pressure on US100.", "Hotter CPI → higher yields → pressure on US100."),
    ('  "Hotter CPI → higher yields."  ', "Hotter CPI → higher yields."),
    ("Why it matters: Hotter CPI → higher yields.", "Hotter CPI → higher yields."),
    ("Hotter CPI -> higher yields\nSecond line ignored", "Hotter CPI → higher yields"),
    ("**Hotter CPI → higher yields**", "Hotter CPI → higher yields"),
    ("CPI 3.1% above 2.9% → higher US10Y yields.", "CPI 3.1% above 2.9% → higher US10Y yields."),
])
def test_clean_accepts(raw, line):
    assert why.check_line(raw, HEAD, TAGS) == (line, None)


@pytest.mark.parametrize("raw,reason", [
    ("", "empty"),
    ("   \n  ", "empty"),
    ("CPI at 3.4% → higher yields.", "number 3.4 not in the headline"),
    ("Expect a 50bp hike → stronger USD.", "number 50 not in the headline"),
    (" ".join(["word"] * 21), "21 words (max 20)"),
])
def test_clean_rejects(raw, reason):
    line, why_not = why.check_line(raw, HEAD, TAGS)
    assert line is None and why_not == reason


def test_numbers_in_tags_are_allowed_and_commas_normalised():
    heads = ["Zembla adds 30,000 jobs"]
    assert why.check_line("30000 jobs → firmer US10Y.", heads, [("us10y", "US 10Y")])[0]
    assert why.check_line("30,000 jobs → firmer US10Y.", heads, [("us10y", "US 10Y")])[0]
    assert why.check_line("Firmer jobs → US100 lower.", heads, [("us100", "Nasdaq 100")])[0]


def test_prompts_contain_headlines_and_the_form_but_no_instruments():
    for p in (why.build_prompt(HEAD + ["Zembla inflation beats forecast"]),
              why.build_check_prompt(HEAD + ["Zembla inflation beats forecast"])):
        assert "Zembla CPI rises 3.1%" in p and "Zembla inflation beats forecast" in p
        assert '"surprise"' in p and '"economy"' in p and '"event"' in p
        assert "us10y" not in p and p.rstrip().endswith("JSON:")
    assert '"channel"' in why.build_prompt(HEAD)
    assert '"channel"' not in why.build_check_prompt(HEAD)
    assert why.build_check_prompt(HEAD).startswith("Three questions about the news")


def test_prompt_limits_headlines_and_length():
    many = [f"Zembla headline {i} " + "x" * 400 for i in range(10)]
    p = why.build_prompt(many)
    assert p.count("Zembla headline") == why.MAX_HEADLINES
    assert "x" * 301 not in p


# --- config --------------------------------------------------------------------------

def test_config_defaults_and_loopback_only(tmp_path):
    cfg = why.WhyConfig()
    assert cfg.url == "http://127.0.0.1:11434" and cfg.model
    for url in ("http://localhost:11434", "http://[::1]:11434", "http://127.0.0.1:1"):
        why.WhyConfig(url=url)
    for url in ("http://192.168.1.5:11434", "https://ollama.example.com", "ftp://127.0.0.1",
                "http://127.0.0.1.evil.example:11434", "http://user@127.0.0.1:11434"):
        with pytest.raises(ValueError):
            why.WhyConfig(url=url)


# --- Ollama client ----------------------------------------------------------------

def run(coro):
    return asyncio.run(coro)


async def ask(handler, cfg=None):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        return await REAL_GENERATE(c, cfg or why.WhyConfig(), "prompt")


def test_generate_posts_to_ollama():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"response": "Hotter CPI → higher yields."})
    assert run(ask(handler)) == "Hotter CPI → higher yields."
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "http://127.0.0.1:11434/api/generate"
    assert body["stream"] is False and body["model"] == why.WhyConfig().model
    assert body["options"]["temperature"] <= 0.3


@pytest.mark.parametrize("handler,msg", [
    (lambda r: httpx.Response(404, json={"error": "model 'x' not found"}), "HTTP 404"),
    (lambda r: httpx.Response(200, content=b"not json"), "not JSON"),
    (lambda r: httpx.Response(200, json={"nope": 1}), "no text"),
    (lambda r: httpx.Response(200, json={"response": 5}), "no text"),
])
def test_generate_failures(handler, msg):
    with pytest.raises(why.WhyError, match=msg):
        run(ask(handler))


def test_generate_unreachable_says_so():
    def handler(req):
        raise httpx.ConnectError("refused")
    with pytest.raises(why.WhyError, match="Ollama not reachable"):
        run(ask(handler))

    def slow(req):
        raise httpx.ReadTimeout("slow")
    with pytest.raises(why.WhyError, match="timed out"):
        run(ask(slow))


def test_load_config(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("why:\n  model: zembla:1b\nalerts:\n  quiet_start: '22:00'\n")
    w, a = why.load_assistant_config(p)
    assert w.model == "zembla:1b" and a.quiet_start == "22:00"
    assert why.load_assistant_config(tmp_path / "missing.yaml") == (why.WhyConfig(), why.AlertConfig())
    p.write_text("why:\n  colour: red\n")
    with pytest.raises(ValueError, match="unknown"):
        why.load_assistant_config(p)
    p.write_text("alerts:\n  quiet_start: '25:00'\n")
    with pytest.raises(ValueError, match="HH:MM"):
        why.load_assistant_config(p)


@pytest.mark.parametrize("raw", ["NONE", "None.", "Unsure", "unclear", "N/A"])
def test_model_unsure_is_not_shown(raw):
    assert why.check_line(raw, HEAD, TAGS) == (None, "model unsure")


# --- two answers, agreement and the final line --------------------------------------------

HOT = ["US CPI hotter than expected"]
T3 = [("us10y", "US 10Y yield"), ("us100", "Nasdaq 100"), ("eurusd", "EUR/USD")]
HOT_FORM = {"event": "inflation", "economy": "US", "surprise": "above"}


def answers(channel, form, check):
    return json.dumps(dict(form, channel=channel)), json.dumps(check)


def test_directions_come_from_code_when_both_forms_match():
    r = why.compose(*answers("Ignored channel → weaker euro", HOT_FORM, HOT_FORM), HOT, T3)
    assert r == why.WhyResult("US inflation above expectations",
                              {"us10y": "up", "us100": "down", "eurusd": "down"}, "ok")
    assert r.line == "US inflation above expectations → us10y up, us100 down, eurusd down."


@pytest.mark.parametrize("form,check", [
    (dict(HOT_FORM, surprise="below"), HOT_FORM),
    (HOT_FORM, dict(HOT_FORM, surprise="none")),
    (HOT_FORM, dict(HOT_FORM, economy="EZ")),
    (HOT_FORM, dict(HOT_FORM, event="growth")),
    (HOT_FORM, {"event": "inflation"}),
    (dict(HOT_FORM, surprise="hot"), HOT_FORM),
])
def test_any_form_disagreement_drops_the_directions(form, check):
    r = why.compose(*answers("Hotter inflation → more tightening priced", form, check), HOT, T3)
    assert r == why.WhyResult("Hotter inflation → more tightening priced", {},
                              "ok: no direction (model form does not match the headline)")
    assert r.line == r.text


def test_form_normalisation_and_oil_ignores_economy():
    assert why.form({"event": " Inflation ", "economy": "de", "surprise": "ABOVE"}) == ("inflation", "EZ", "above")
    assert why.form({"event": "inflation", "economy": "none", "surprise": "none"}) == ("inflation", None, "none")
    assert why.form(["x"]) is None
    oil = {"event": "oil_inventories", "economy": "none", "surprise": "above"}
    r = why.compose(*answers("x", oil, oil), ["US crude inventories rise more than expected"],
                    [("wti", "WTI crude")])
    assert r.moves == {"wti": "down"} and r.text == "Crude inventories above expectations"


def test_no_stated_surprise_gives_channel_only_and_the_reason():
    none = {"event": "rate_decision", "economy": "AU", "surprise": "above"}  # model wrong: no matter
    r = why.compose(*answers("Tighter Australian policy", none, none), ["RBA raises cash rate"],
                    [("audusd", "AUD/USD")])
    assert r == why.WhyResult("Tighter Australian policy", {}, "ok: no direction (no stated surprise)")


def test_surprise_without_a_covered_instrument_says_so():
    r = why.compose(*answers("Hotter inflation", HOT_FORM, HOT_FORM), HOT, [("gold", "Gold")])
    assert r.status == "ok: no direction (no tagged instrument the rule covers)" and r.moves == {}


def test_instruments_beyond_the_shown_four_get_no_direction():
    tags = [("gold", "Gold"), ("wti", "WTI"), ("btc", "Bitcoin"), ("eth", "Ether"), ("us10y", "US 10Y")]
    r = why.compose(*answers("Hotter inflation", HOT_FORM, HOT_FORM), HOT, tags)
    assert r.moves == {}


@pytest.mark.parametrize("first,second,status", [
    ("not json", "{}", "rejected: reply not JSON"),
    (json.dumps({"channel": "x"}), "nope", "rejected: reply not JSON"),
    (json.dumps(["list"]), "{}", "rejected: reply not JSON"),
    (*answers("NONE", {}, {}), "rejected: model unsure"),
    (*answers("unclear channel; NONE", {}, {}), "rejected: model unsure"),
    (*answers("", {}, {}), "rejected: model unsure"),
    (*answers(" ".join(["w"] * 13), {}, {}), "rejected: channel too long (13 words)"),
    (*answers("Hotter inflation → lower yields", {}, {}),
     "rejected: YIELDS down not backed by a checked direction"),
    (*answers("Rate cut → weaker euro", {}, {}), "rejected: EUR down not backed by a checked direction"),
    (*answers("Fifty basis point hike priced", {}, {}),
     "rejected: number word 'fifty' not in the headline"),
])
def test_compose_rejects(first, second, status):
    assert why.compose(first, second, ["Fed raises interest rates"], T3) == why.WhyResult(None, {}, status)


def test_a_rejected_line_has_no_line():
    assert why.WhyResult(None).line is None
    assert why.join_line("x", {}) == "x"


def test_parse_json_finds_the_object_in_extra_text():
    assert why.parse_json('Sure: {"a": 1} done') == {"a": 1}
    assert why.parse_json("{broken") is None and why.parse_json("") is None


@pytest.mark.parametrize("line,reason", [
    ("Rates rise → see https://zembla.example", "contains a link"),
    ("Rates rise → www.zembla.example", "contains a link"),
    ("Rates rise → evil.io news", "contains a link"),
    ("Rates rise → ask @zembla", "contains a link"),
    ("Half point hike → yields up", "number word 'half' not in the headline"),
    ("CPI -3.1% → yields down", "number -3.1 not in the headline"),
    ("Rates ½ higher", "number-like character"),
    ("→".join(["x"] * 100), "199 characters (max 160)"),
])
def test_check_line_rejects_links_number_words_signs_and_long_text(line, reason):
    assert why.check_line(line, ["Zembla CPI rises 3.1%"], TAGS) == (None, reason)


def test_signed_numbers_must_match_the_headline():
    heads = ["Zembla GDP -0.2% in Q3"]
    assert why.check_line("GDP -0.2% → yields down", heads, TAGS)[0]
    assert why.check_line("GDP 0.2% contraction → yields down", heads, TAGS)[0]
    assert why.check_line("GDP +0.2% → yields up", heads, TAGS) == (None, "number +0.2 not in the headline")
    assert why.check_line("Number word three", ["Zembla three-way talks"], TAGS)[0]


def test_write_line_asks_twice_and_composes():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        if body["prompt"].startswith("Three questions"):
            return httpx.Response(200, json={"response": json.dumps(HOT_FORM)})
        return httpx.Response(200, json={"response": json.dumps(dict(HOT_FORM, channel="Hotter inflation"))})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await why.write_line(c, why.WhyConfig(), HOT, T3[:1])

    import meridian.why as w
    real = w.generate
    w.generate = REAL_GENERATE
    try:
        assert run(go()).line == "US inflation above expectations → us10y up."
    finally:
        w.generate = real
    assert len(seen) == 2 and all(b["format"] == "json" for b in seen)
    assert seen[0]["options"]["temperature"] == 0.0


@pytest.mark.parametrize("kw", [{"timeout": 0}, {"timeout": "fast"}, {"max_words": 2.5},
                                {"model": ""}, {"url": "http://127.0.0.1:11434/api"},
                                {"url": "http://127.0.0.1:11434?x=1"}, {"url": "http://127.0.0.1:11434#a"}])
def test_why_config_rejects_bad_values(kw):
    with pytest.raises(ValueError):
        why.WhyConfig(**kw)


@pytest.mark.parametrize("kw", [{"max_age_minutes": "60"}, {"max_age_minutes": 0}, {"enabled": "yes"}])
def test_alert_config_rejects_bad_values(kw):
    with pytest.raises(ValueError):
        why.AlertConfig(**kw)
