"""Instrument config and tagging (step 2). Headlines are invented."""

import numpy as np
import pytest

from meridian.config import CONFIG_DIR
from meridian.tagging import Instrument, Tagger, load_instruments

REPO_INSTRUMENTS = CONFIG_DIR / "instruments.yaml"


@pytest.fixture(scope="module")
def instruments():
    return load_instruments(REPO_INSTRUMENTS)


@pytest.fixture(scope="module")
def tagger(instruments):
    return Tagger(instruments)


def ids(tags):
    return set(tags)


# --- config ---------------------------------------------------------------------

def test_repo_instruments_valid(instruments):
    by_id = {i.id: i for i in instruments}
    assert len(by_id) == len(instruments)
    focus = {i.id for i in instruments if i.tier == "focus"}
    assert focus == {"us100", "us500", "ger40", "gold", "wti", "eurusd", "usdjpy", "usdchf", "us10y"}
    for i in instruments:
        assert i.description, i.id
        if i.tier == "linked":
            assert i.parents and all(p in by_id for p in i.parents), i.id


def write(tmp_path, text):
    p = tmp_path / "i.yaml"
    p.write_text(text, encoding="utf-8")
    return p


@pytest.mark.parametrize("text,err", [
    ("instruments:\n - {id: a, name: A, group: indices, tier: focus, description: d}\n"
     " - {id: a, name: B, group: indices, tier: focus, description: d}\n", "duplicate"),
    ("instruments:\n - {id: a, name: A, group: indices, tier: vip, description: d}\n", "tier"),
    ("instruments:\n - {id: a, name: A, group: other, tier: focus, description: d}\n", "group"),
    ("instruments:\n - {id: a, name: A, group: linked, tier: linked, description: d}\n", "parents"),
    ("instruments:\n - {id: a, name: A, group: linked, tier: linked, parents: [zz], description: d}\n", "unknown parent"),
    ("instruments:\n - {id: a, name: A, group: indices, tier: focus}\n", "description"),
    ("instruments:\n - {id: a, name: A, group: indices, tier: focus, description: d, colour: red}\n", "colour"),
])
def test_invalid_instruments_rejected(tmp_path, text, err):
    with pytest.raises(ValueError, match=err):
        load_instruments(write(tmp_path, text))


def test_empty_file(tmp_path):
    assert load_instruments(write(tmp_path, "")) == []


# --- keyword tagging ----------------------------------------------------------------

@pytest.mark.parametrize("title,must,must_not", [
    ("Fed holds rates steady, signals patience", {"us100", "us500", "eurusd", "us10y"}, {"gold"}),
    ("US CPI rises more than expected in November", {"us100", "us500", "us10y"}, set()),
    ("OPEC+ agrees to extend output cuts into next year", {"wti", "brent"}, set()),
    ("Gold climbs to record as dollar weakens", {"gold", "eurusd"}, set()),
    ("SNB leaves policy rate at zero", {"usdchf", "smi"}, set()),
    ("BoJ's Ueda hints at hike; yen jumps", {"usdjpy", "jpn225"}, set()),
    ("ECB's Lagarde says inflation fight is over", {"ger40", "eurusd", "eu50"}, set()),
    ("Exxon to buy shale producer in $10bn deal", {"oil_producers", "wti"}, set()),
    ("Nvidia to hold annual meeting in spring", {"ai_semis", "megacap_tech", "us100"}, set()),
    ("Chipmaker opens new campus. $NVDA", {"ai_semis", "megacap_tech"}, set()),
    ("German debt brake reform passes Bundestag", {"de10y", "ger40"}, set()),
])
def test_keyword_tags(tagger, title, must, must_not):
    tags = tagger.tag(title)
    assert must <= ids(tags), (title, tags)
    assert not (must_not & ids(tags)), (title, tags)
    assert all(m == "keyword" for m in tags.values())


@pytest.mark.parametrize("title,forbidden", [
    ("Investors fed up with slow growth", {"us100", "us500", "eurusd", "us10y"}),  # 'fed' lower case
    ("Warsaw stock exchange opens new hall", {"us100", "us10y"}),  # 'war' / 'Warsh' boundaries
    ("Said the mayor of a small town", {"btc"}),  # 'SEC' must be uppercase whole word
    ("Bpifrance backs startup", {"uk100", "oil_producers"}),  # 'BP' whole word only
    ("Meta-analysis shows benefits of sleep", set()),  # hyphen follows: still a word 'Meta'
])
def test_keyword_boundaries(tagger, title, forbidden):
    assert not (forbidden & ids(tagger.tag(title))), tagger.tag(title)


def test_untagged_story(tagger):
    assert tagger.tag("Local bakery wins regional bread award") == {}


def test_attribution_is_ignored(tagger):
    # "FT" / "FinancialJuice" are not instruments; tagging uses the cleaned title
    assert tagger.tag("FinancialJuice: Local bakery wins award - FT") == {}


# --- embedding fallback -------------------------------------------------------------

class FakeEmbedder:
    """Maps known texts to fixed vectors; everything else to a far-away vector."""

    def __init__(self, table):
        self.table = table

    def encode(self, texts):
        return np.stack([self.table.get(t, np.array([0.0, 0.0, 1.0], dtype=np.float32))
                         for t in texts])


def test_embedding_fallback_only_when_no_keyword(tmp_path):
    p = write(tmp_path, """instruments:
 - {id: gold, name: Gold, group: commodities, tier: focus, keywords: [gold], description: precious metal}
 - {id: oil, name: Oil, group: commodities, tier: focus, keywords: [crude], description: energy}
 - {id: miners, name: Miners, group: linked, tier: linked, parents: [gold], keywords: [], description: miners}
""")
    inst = load_instruments(p)
    e = FakeEmbedder({
        "precious metal": np.array([1.0, 0.0, 0.0], dtype=np.float32),
        "energy": np.array([0.0, 1.0, 0.0], dtype=np.float32),
        "miners": np.array([1.0, 0.0, 0.0], dtype=np.float32),
    })
    t = Tagger(inst, embedder=e, embed_threshold=0.45, embed_max=2)
    v_gold = np.array([0.9, 0.1, 0.0], dtype=np.float32)
    v_gold /= np.linalg.norm(v_gold)
    # no keyword: fallback tags the closest non-linked instrument only
    assert t.tag("Bullion demand soars", vector=v_gold) == {"gold": "embedding"}
    # keyword present: no fallback even with a vector
    assert t.tag("Crude jumps", vector=v_gold) == {"oil": "keyword"}
    # far vector: nothing
    far = np.array([0.0, 0.0, 1.0], dtype=np.float32)
    assert t.tag("Something else", vector=far) == {}
    # no vector given: keyword only
    assert t.tag("Bullion demand soars") == {}


def test_instrument_dataclass_defaults():
    i = Instrument(id="x", name="X", group="indices", tier="context", description="d")
    assert i.keywords == () and i.keywords_cs == () and i.parents == () and i.tickers == ()
