"""Official end-of-day government bond yields (free, no key), for yields with
no free intraday ticker. Each source is read by its own small parser; any
value that can't be read is dropped, never guessed. Verified 2026-12-13.

No free, current, keyless daily source: Switzerland (the SNB data portal
has not been updated since 2025), Australia and New Zealand (the RBA and RBNZ
refuse automated readers), France and Italy. Those come as official monthly
averages (OECD and ECB), labelled monthly, and their spreads are monthly too.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

import httpx

Series = list[tuple[date, float]]
MAX_BODY = 2_000_000
LOW, HIGH = -5.0, 30.0  # a government yield outside this (percent) is a parsing error

# instrument id -> why it has no free source at all (shown instead of a value)
UNAVAILABLE: dict[str, str] = {}


class YieldError(Exception):
    pass


def _value(raw: str) -> float | None:
    try:
        v = float(str(raw).strip().replace(",", "."))
    except ValueError:
        return None
    return v if LOW < v < HIGH else None


def _date(raw: str, fmt: str) -> date | None:
    try:
        return datetime.strptime(str(raw).strip(), fmt).date()
    except ValueError:
        return None


def _add(out: dict[str, dict[date, float]], iid: str, d: date | None, v: float | None) -> None:
    if d is not None and v is not None:
        out.setdefault(iid, {})[d] = v


def _sorted(out: dict[str, dict[date, float]]) -> dict[str, Series]:
    return {iid: sorted(vals.items()) for iid, vals in out.items() if vals}


def _rows(text: str, delimiter: str = ","):
    """CSV rows; a broken reply (e.g. an over-long field) ends the rows, never raises."""
    try:
        yield from csv.reader(io.StringIO(text.lstrip("﻿")), delimiter=delimiter)
    except csv.Error:
        return


TREASURY_COLUMNS = {"3 Mo": "us3m", "2 Yr": "us2y", "5 Yr": "us5y", "10 Yr": "us10y",
                    "20 Yr": "us20y", "30 Yr": "us30y"}


def parse_treasury(text: str) -> dict[str, Series]:
    """US Treasury daily par yield curve CSV."""
    out: dict[str, dict[date, float]] = {}
    cols: dict[int, str] = {}
    for row in _rows(text):
        if row and row[0] == "Date":
            cols = {i: TREASURY_COLUMNS[c] for i, c in enumerate(row) if c in TREASURY_COLUMNS}
            continue
        if not cols or not row:
            continue
        d = _date(row[0], "%m/%d/%Y")
        for i, iid in cols.items():
            if i < len(row):
                _add(out, iid, d, _value(row[i]))
    return _sorted(out)


def parse_valet(text: str) -> dict[str, Series]:
    """Bank of Canada Valet JSON, 10-year benchmark bond yield."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):  # RecursionError: absurdly nested reply
        return {}
    obs = data.get("observations") if isinstance(data, dict) else None
    out: dict[str, dict[date, float]] = {}
    for o in obs if isinstance(obs, list) else []:
        if not isinstance(o, dict):
            continue
        cell = o.get("BD.CDN.10YR.DQ.YLD")
        v = _value(cell.get("v", "")) if isinstance(cell, dict) else None
        _add(out, "ca10y", _date(o.get("d", ""), "%Y-%m-%d"), v)
    return _sorted(out)


def parse_bundesbank(text: str) -> dict[str, Series]:
    """Bundesbank SDMX CSV (semicolons, decimal commas, "." = no value)."""
    out: dict[str, dict[date, float]] = {}
    for row in _rows(text, ";"):
        if len(row) >= 2:
            _add(out, "de10y", _date(row[0], "%Y-%m-%d"), _value(row[1]))
    return _sorted(out)


def parse_boe(text: str) -> dict[str, Series]:
    """Bank of England database CSV, 10-year nominal par yield (IUDMNZC)."""
    out: dict[str, dict[date, float]] = {}
    for row in _rows(text):
        if len(row) >= 2:
            _add(out, "uk10y", _date(row[0], "%d %b %Y"), _value(row[1]))
    return _sorted(out)


def parse_mof(text: str) -> dict[str, Series]:
    """Japanese Ministry of Finance JGB yields, current month CSV."""
    out: dict[str, dict[date, float]] = {}
    col = None
    for row in _rows(text):
        if row and row[0] == "Date":
            col = row.index("10Y") if "10Y" in row else None
            continue
        if col is not None and len(row) > col:
            _add(out, "jp10y", _date(row[0], "%Y/%m/%d"), _value(row[col]))
    return _sorted(out)


ECB_AREAS = {"FR": "fr10y", "IT": "it10y", "DE": "de10y_m"}


def parse_ecb_irs(text: str) -> dict[str, Series]:
    """ECB long-term interest rates (monthly averages), CSV data."""
    out: dict[str, dict[date, float]] = {}
    try:
        for row in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
            iid = ECB_AREAS.get(row.get("REF_AREA") or "")
            period = _date(row.get("TIME_PERIOD") or "", "%Y-%m")
            if iid:
                _add(out, iid, period, _value(row.get("OBS_VALUE") or ""))
    except csv.Error:
        return {}
    return _sorted(out)


OECD_AREAS = {"CHE": "ch10y", "AUS": "au10y", "NZL": "nz10y"}


def parse_oecd(text: str) -> dict[str, Series]:
    """OECD long-term interest rates (10-year government bonds, monthly
    averages), SDMX CSV."""
    out: dict[str, dict[date, float]] = {}
    try:
        for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
            iid = OECD_AREAS.get(row.get("REF_AREA") or "")
            if iid and (row.get("MEASURE") or "IRLT") == "IRLT":
                _add(out, iid, _date(row.get("TIME_PERIOD") or "", "%Y-%m"), _value(row.get("OBS_VALUE") or ""))
    except (csv.Error, RecursionError):
        return {}
    return _sorted(out)


def _months_back(d: date, n: int) -> str:
    m = d.year * 12 + d.month - 1 - n
    return f"{m // 12}-{m % 12 + 1:02d}"


@dataclass(frozen=True)
class YieldSource:
    id: str
    outlet: str
    kind: str  # eod | monthly
    provides: tuple[str, ...]
    url: Callable[[date], str]
    parse: Callable[[str], dict[str, Series]]
    home: str


SOURCES = [
    YieldSource("ust", "US Treasury", "eod", tuple(TREASURY_COLUMNS.values()),
                lambda d: ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                           f"daily-treasury-rates.csv/{d.year}/all?type=daily_treasury_yield_curve"
                           f"&field_tdr_date_value={d.year}&page&_format=csv"),
                parse_treasury, "https://home.treasury.gov"),
    YieldSource("boc", "Bank of Canada", "eod", ("ca10y",),
                lambda d: "https://www.bankofcanada.ca/valet/observations/BD.CDN.10YR.DQ.YLD/json?recent=30",
                parse_valet, "https://www.bankofcanada.ca/valet/"),
    YieldSource("bundesbank", "Bundesbank", "eod", ("de10y",),
                lambda d: ("https://api.statistiken.bundesbank.de/rest/data/BBSIS/"
                           "D.I.ZAR.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A?format=csv&lastNObservations=30"),
                parse_bundesbank, "https://api.statistiken.bundesbank.de"),
    YieldSource("boe", "Bank of England", "eod", ("uk10y",),
                lambda d: ("https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp"
                           f"?csv.x=yes&Datefrom={(d - timedelta(days=45)):%d/%b/%Y}&Dateto=now"
                           "&SeriesCodes=IUDMNZC&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N"),
                parse_boe, "https://www.bankofengland.co.uk/boeapps/database/"),
    YieldSource("mof", "Japan MoF", "eod", ("jp10y",),
                lambda d: "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv",
                parse_mof, "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/"),
    YieldSource("ecb", "ECB", "monthly", tuple(ECB_AREAS.values()),
                lambda d: ("https://data-api.ecb.europa.eu/service/data/IRS/M.DE+FR+IT.L.L40.CI.0000.EUR.N.Z"
                           "?format=csvdata&lastNObservations=6"),
                parse_ecb_irs, "https://data.ecb.europa.eu"),
    YieldSource("oecd", "OECD", "monthly", tuple(OECD_AREAS.values()),
                lambda d: ("https://sdmx.oecd.org/public/rest/data/OECD.SDD.STES,DSD_STES@DF_FINMARK,4.0/"
                           f"CHE+AUS+NZL.M.IRLT.PA.....?startPeriod={_months_back(d, 8)}&format=csvfile"),
                parse_oecd, "https://data-explorer.oecd.org"),
]


async def fetch_source(client: httpx.AsyncClient, src: YieldSource, today: date) -> dict[str, Series]:
    try:
        resp = await client.get(src.url(today), timeout=30.0)
    except httpx.HTTPError as exc:
        raise YieldError(f"{src.outlet}: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise YieldError(f"{src.outlet}: HTTP {resp.status_code}")
    if len(resp.content) > MAX_BODY:
        raise YieldError(f"{src.outlet}: reply too large")
    series = src.parse(resp.text)
    if not series:
        raise YieldError(f"{src.outlet}: no values in the reply")
    return series
