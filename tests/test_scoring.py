"""Importance score: parts, weights, topics, threshold. Pure logic."""

from datetime import datetime, timedelta, timezone

import pytest

from meridian import scoring as sc
from meridian.config import CONFIG_DIR

T0 = datetime(2026, 12, 11, 14, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def cfg():
    return sc.load_scoring(CONFIG_DIR / "scoring.yaml")


def facts(titles=("Zembla raises interest rates",), tiers=("official",), outlets=None,
          novelty=1.0, reactions=None):
    outlets = outlets or [("Z", T0)]
    return sc.StoryFacts(titles=tuple(titles), source_tiers=tuple(tiers), first_seen=T0,
                         outlet_times=tuple(outlets), novelty=novelty,
                         reactions=reactions or {})


# --- config ---------------------------------------------------------------------------

def test_repo_config_loads(cfg):
    assert sum(cfg.weights.values()) == pytest.approx(1.0)
    assert cfg.threshold == 60 and cfg.alert == 80


@pytest.mark.parametrize("yaml_text,err", [
    ("weights: {source: 0.5, topic: 0.4}\n", "add up"),
    ("weights: {source: 0.5, topic: 0.5, magic: 0.0}\n", "unknown weight"),
    ("colour: red\n", "unknown"),
    ("topics:\n  - {name: x, level: urgent, patterns: [a]}\n", "level"),
    ("topics:\n  - {name: x, level: high, patterns: ['(']}\n", "pattern"),
    ("threshold: 120\n", "threshold"),
])
def test_bad_config_rejected(tmp_path, yaml_text, err):
    p = tmp_path / "s.yaml"
    p.write_text(yaml_text, encoding="utf-8")
    with pytest.raises(ValueError, match=err):
        sc.load_scoring(p)


def test_missing_config_uses_defaults(tmp_path):
    c = sc.load_scoring(tmp_path / "none.yaml")
    assert c.threshold == 60 and c.topics == ()


# --- topics ------------------------------------------------------------------------------

@pytest.mark.parametrize("title,name,level", [
    ("Fed holds rates steady", "central_bank_policy", "high"),
    ("Fed's Zorn: inflation fight not over", "central_bank_policy", "high"),
    ("ECB's Zorn says rates are in a good place", "central_bank_policy", "high"),
    ("RBNZ's Zembla building reopens", "central_bank", "medium"),
    ("Monetary Policy Committee dates for 2027", "official_admin", "low"),
    ("Zembla central bank publishes policy assessment", "central_bank_policy", "high"),
    ("Federal Reserve opens a new visitor centre", "central_bank", "medium"),
    ("Federal Reserve Board issues enforcement actions with former Zembla Bank staff",
     "official_admin", "low"),
    ("Q. Zorn nominated for election to the Bank Council of the Swiss National Bank",
     "official_admin", "low"),
    ("(Research Paper) Nonlinear demand in Zembla", "official_admin", "low"),
    ("Minutes of the Securities Lending Committee meeting – Zembla", "official_admin", "low"),
    ("Minutes of the Court of Directors held on 1 March", "official_admin", "low"),
    ("Average Contract Interest Rates on Loans and Discounts (Oct.)", "official_admin", "low"),
    ("Minutes of the Federal Open Market Committee, October 27-28", "central_bank_policy", "high"),
    ("Bank Rate increased - Monetary Policy Summary and Minutes", "central_bank_policy", "high"),
    ("Here's what we're buying after the hawkish Fed", "preview_or_opinion", "low"),
    ("Why the largest Zembla car auction isn't worried", "preview_or_opinion", "low"),
    ("Zembla car auction hits record", None, "none"),  # not a bond auction
    ("Zembla 10-year auction tails", "fiscal_sovereign", "high"),
    ("US Treasury auction of 30-year bonds draws weak demand", "fiscal_sovereign", "high"),
    ("Zembla CPI rises 2.9% in November", "data_release", "high"),
    ("What to watch in this week's CPI", "preview_or_opinion", "low"),
    ("OPEC+ agrees to extend oil output cuts", "energy_supply", "high"),
    ("Zembla imposes new tariffs on steel", "trade_tariffs", "high"),
    ("Nvidia results beat estimates", "megacap_earnings", "medium"),
    ("Local bakery wins award", None, "none"),
    ("Federalist papers reprinted", None, "none"),  # 'fed' only as a word
    ("Warsaw tram line opens", None, "none"),  # 'war' only as a word
])
def test_topic(cfg, title, name, level):
    assert sc.topic(cfg, title) == (name, level)


def test_story_topic_is_the_best_over_its_headlines(cfg):
    assert sc.story_topic(cfg, ["Local bakery wins award", "Fed holds rates steady"]) == ("central_bank_policy", "high")
    assert sc.story_topic(cfg, []) == (None, "none")


# --- parts -----------------------------------------------------------------------------------

def test_source_part_uses_best_tier(cfg):
    assert sc.source_part(cfg, ("major", "official")) == 1.0
    assert sc.source_part(cfg, ("major",)) == 0.7
    assert sc.source_part(cfg, ("unknown",)) == 0.5
    assert sc.source_part(cfg, ()) == 0.5


def test_velocity_counts_distinct_outlets_in_window(cfg):
    outs = [("A", T0), ("B", T0 + timedelta(minutes=3)), ("B", T0 + timedelta(minutes=4)),
            ("C", T0 + timedelta(minutes=14)), ("D", T0 + timedelta(minutes=16))]
    # A, B, C inside 15 min -> 3 outlets -> (3-1)/(4-1)
    assert sc.velocity_part(cfg, T0, outs) == pytest.approx(2 / 3)
    assert sc.velocity_part(cfg, T0, [("A", T0)]) == 0.0
    many = [(o, T0) for o in "ABCDEFG"]
    assert sc.velocity_part(cfg, T0, many) == 1.0


def test_reaction_part_uses_biggest_move(cfg):
    assert sc.reaction_part(cfg, {}) == 0.0
    assert sc.reaction_part(cfg, {"gold": {5: 1.5, 30: 0.6}}) == pytest.approx(0.5)
    assert sc.reaction_part(cfg, {"gold": {5: 1.5}, "us10y": {30: 9.0}}) == 1.0


def test_novelty_from_similarity(cfg):
    assert sc.novelty_from_similarity(cfg, None) == 1.0
    assert sc.novelty_from_similarity(cfg, 0.3) == 1.0
    assert sc.novelty_from_similarity(cfg, 0.9) == 0.0
    assert sc.novelty_from_similarity(cfg, 0.675) == pytest.approx(0.5)


# --- total -----------------------------------------------------------------------------------

def test_central_bank_decision_from_official_source_passes(cfg):
    s = sc.score(cfg, facts())
    assert s.topic == "central_bank_policy"
    assert s.total >= cfg.threshold
    assert set(s.parts) == {"source", "topic", "novelty", "velocity", "reaction"}


def test_preview_from_one_outlet_stays_out(cfg):
    s = sc.score(cfg, facts(titles=("What to watch in this week's CPI",), tiers=("major",)))
    assert s.total < cfg.threshold


def test_unknown_topic_needs_a_market_reaction(cfg):
    quiet = sc.score(cfg, facts(titles=("Zembla minister resigns",), tiers=("major",)))
    loud = sc.score(cfg, facts(titles=("Zembla minister resigns",), tiers=("major",),
                               outlets=[(o, T0) for o in "ABCD"], reactions={"gold": {5: 6.0}}))
    assert quiet.total < cfg.threshold <= loud.total


def test_total_is_rounded_and_bounded(cfg):
    s = sc.score(cfg, facts(outlets=[(o, T0) for o in "ABCD"], reactions={"x": {5: 99.0}}))
    assert s.total == 100
    assert isinstance(s.total, int)


# Rule 6: real releases and decisions from major economies must never be low or
# unmatched. Titles are in the style of the official feeds (generic, not fetched).
@pytest.mark.parametrize("title", [
    "OCR increased by 25 basis points to 3%",
    "Official Cash Rate unchanged",
    "RBA holds cash rate at 3.60%",
    "Bank Rate maintained at 3.75%",
    "Bank of Canada raises the policy rate by 25 basis points",
    "Outlook for Economic Activity and Prices",
    "Minutes of the Federal Open Market Committee, October 27-28",
    "Federal Reserve issues FOMC statement",
    "ECB press conference: Lagarde says rates on hold",
    "Powell press conference: Fed sees two cuts",
    "Fed decision live updates: Fed cuts rates by quarter point",
    "Zembla nominated as next Fed chair",
    "Bank of Zembla names new governor",
    "Personal Income and Outlays, October",
    "U.S. International Trade in Goods and Services, October",
    "Corporate Goods Price Index (Nov.)",
    "The Employment Situation - November",
    "Consumer Price Index, November",
    "Labour Force Survey, November",
    "Producer Price Index, November",
    "Gross Domestic Product, Third Quarter",
    "UK economy shrinks 0.1%",
    "China trade surplus widens",
    "Australia employment change beats forecast",
    "Tankan survey shows improvement",
])
def test_real_releases_are_high(cfg, title):
    assert sc.topic(cfg, title)[1] == "high", title


@pytest.mark.parametrize("title", ["Zembla coin drops 5% in minutes", "Budget airline expands in Zembla"])
def test_broad_words_do_not_make_high(cfg, title):
    assert sc.topic(cfg, title)[1] != "high"


@pytest.mark.parametrize("title,level", [
    ("Gross Domestic Product for Guam, 2022", "low"),
    ("Gross Domestic Product by State and Personal Income by State, 3rd Quarter", "low"),
    ("Local Area Gross Domestic Product, 2018", "low"),
    ("GDP (Third Estimate), GDP by Industry, and Corporate Profits, 3rd Quarter", "high"),
    ("GDP, (Second Estimate) and Corporate Profits, 3rd Quarter", "high"),
])
def test_regional_gdp_is_low_national_gdp_is_high(cfg, title, level):
    assert sc.topic(cfg, title)[1] == level
