"""Central-bank feeds (RBNZ first): guidance on rates, yields, inflation or
CPI stays high; research papers and admin items that only mention monetary
policy go low. Titles are real RBNZ / BoE / Fed titles or close to them."""

import pytest

from meridian import scoring as sc
from meridian.config import CONFIG_DIR


@pytest.fixture(scope="module")
def cfg():
    return sc.load_scoring(CONFIG_DIR / "scoring.yaml")


GUIDANCE = [  # high: decisions and guidance on rates, inflation, CPI
    "OCR increased by 25 basis points to 3%",
    "OCR held at 2.75%",
    "OCR 5.50% - Official Cash Rate remains unchanged",
    "OCR on hold at 2.25% with inflation expected to fall",
    "RBNZ Governor outlines inflation outlook amid uneven recovery",
    "Speech by Paul Conway: Finding signal in the inflation noise",
    "Tariffs and uncertainty likely to dampen medium-term inflation pressures",
    "RBNZ Governor Anna Breman: Monetary policy must focus on the future",
    "RBNZ Governor speaks on Monetary Policy",
    "Navigating monetary policy through the unknown",
    "The road back to 2% inflation",
    "Monetary Policy Statement November 2026",
    "Fed holds rates steady, signals two cuts next year",
    "Minutes of the Monetary Policy Committee meeting",
    "Bank of England keeps Bank Rate at 4%",
    "RBA minutes: board considered a rate hike",
]

ADMIN_OR_RESEARCH = [  # low: schedules, appointments, process, research papers
    "Monetary Policy announcement and Financial Stability Report dates for late 2025 and 2026",
    "Monetary policy decision dates and financial stability report dates 2026/27",
    "Updates to the October Monetary Policy Review and November Financial Stability Report",
    "Expanded April Monetary Policy Review and change to focus of Business NZ speech",
    "New Monetary Policy Committee member appointed",
    "Recruitment of new External Member to the Monetary Policy Committee",
    "Enhanced Monetary Policy Committee transparency changes announced",
    "Finding neutral: estimates of New Zealand’s nominal neutral interest rate",
    "Transmission of monetary policy to financial conditions",
    "Transmission accomplished? Monetary policy pass-through to bank funding costs and mortgage rate",
    "How well do different measures of price-setting behaviour explain non-tradables inflation?",
    "How important are global market shocks for explaining NZGB-swap spreads?",
    "Financial market reaction to monetary policy surprises",
    "Monetary policy affects some parts of the economy differently",
]


@pytest.mark.parametrize("title", GUIDANCE)
def test_guidance_stays_high(cfg, title):
    assert sc.topic(cfg, title)[1] == "high", title


@pytest.mark.parametrize("title", ADMIN_OR_RESEARCH)
def test_admin_and_research_go_low(cfg, title):
    assert sc.topic(cfg, title)[1] == "low", title


@pytest.mark.parametrize("title", [  # releases and real news must never be hidden by these rules
    "US CPI rises 0.3% in November, core 3.1%",
    "Fed's Waller: estimates of neutral rate argue for more cuts",
    "ECB's Lagarde: transmission of policy is working, rates to stay high",
    "RBNZ appoints new Governor",
    "Powell: committee members see two cuts in 2027",
])
def test_real_news_is_not_caught(cfg, title):
    assert sc.topic(cfg, title)[1] != "low", title
