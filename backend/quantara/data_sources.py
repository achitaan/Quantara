"""Free, key-less public data connectors for research citations.

Each function returns a JSON-safe dict with structured fields, an ``as_of`` UTC timestamp and a
``sources`` list of ``{title, url, snippet, provider}`` so an answer can cite real URLs and dates.
Missing fields are ``None``; nothing is estimated or invented here.
"""

from __future__ import annotations

import csv
import io
import math
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any

import httpx

TIMEOUT = 10.0
USER_AGENT = "QuantaraResearch/1.0 (local-research-workspace)"
TICKER_CACHE_SECONDS = 3600.0

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
ARXIV_API_URL = "https://export.arxiv.org/api/query"

DEFAULT_FORMS = ["10-K", "10-Q", "8-K"]

FRED_PRESETS: dict[str, str] = {
    "DGS10": "10-Year Treasury Constant Maturity Rate",
    "DGS2": "2-Year Treasury Constant Maturity Rate",
    "T10Y2Y": "10-Year Minus 2-Year Treasury Constant Maturity Spread",
    "FEDFUNDS": "Federal Funds Effective Rate",
    "CPIAUCSL": "Consumer Price Index for All Urban Consumers: All Items",
    "VIXCLS": "CBOE Volatility Index (VIX)",
    "UNRATE": "Unemployment Rate",
}

_SYMBOL = re.compile(r"^[A-Z0-9.\-]{1,15}$")
_SERIES = re.compile(r"^[A-Z0-9_]{1,32}$")
_FORM = re.compile(r"^[A-Z0-9][A-Z0-9\-/ ]{0,19}$")
_CATEGORY = re.compile(r"^[A-Za-z][A-Za-z0-9.\-]{0,31}$")
_ATOM = "{http://www.w3.org/2005/Atom}"

_ticker_lock = threading.Lock()
_ticker_cache: dict[str, Any] = {"at": 0.0, "map": None}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _symbol(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("symbol must be text")
    symbol = value.strip().upper()
    if not _SYMBOL.fullmatch(symbol):
        raise ValueError("symbol must be 1-15 characters from A-Z, 0-9, '.' and '-'")
    return symbol


def _clamp(value: Any, low: int, high: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{name} must be a number")
    return max(low, min(high, int(value)))


def _number(value: Any) -> float | None:
    """A finite float, or None for anything missing, non-numeric, NaN or infinite."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _text(value: Any, limit: int | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        return None
    if limit is not None and len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def _get(url: str, *, params: dict[str, Any] | None = None, accept: str = "*/*") -> Any:
    """GET with the shared timeout and User-Agent. Client errors (4xx) become ValueError."""
    response = httpx.get(
        url,
        params=params,
        headers={"User-Agent": USER_AGENT, "Accept": accept},
        timeout=TIMEOUT,
        follow_redirects=True,
    )
    status = getattr(response, "status_code", 200)
    if isinstance(status, int) and 400 <= status < 500:
        raise ValueError(f"{url} rejected the request (HTTP {status})")
    response.raise_for_status()
    return response


def _source(title: str, url: str, snippet: str, provider: str) -> dict[str, str]:
    return {"title": title, "url": url, "snippet": snippet, "provider": provider}


# --------------------------------------------------------------------------------------- SEC


def _ticker_map() -> dict[str, dict[str, Any]]:
    with _ticker_lock:
        cached = _ticker_cache["map"]
        if cached is not None and time.monotonic() - _ticker_cache["at"] < TICKER_CACHE_SECONDS:
            return cached
    payload = _get(SEC_TICKERS_URL, accept="application/json").json()
    rows = payload.values() if isinstance(payload, dict) else payload
    mapping: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = row.get("ticker")
        cik = row.get("cik_str")
        if isinstance(ticker, str) and isinstance(cik, int | str) and str(cik).isdigit():
            mapping.setdefault(
                ticker.upper(), {"cik": str(cik).zfill(10), "title": row.get("title")}
            )
    with _ticker_lock:
        _ticker_cache["map"] = mapping
        _ticker_cache["at"] = time.monotonic()
    return mapping


def sec_filings(
    symbol: str, forms: list[str] | None = None, limit: int = 8
) -> dict[str, Any]:
    """Recent SEC EDGAR filings for a ticker, with direct document URLs."""
    symbol = _symbol(symbol)
    if forms is None:
        wanted = list(DEFAULT_FORMS)
    else:
        if isinstance(forms, str) or not isinstance(forms, list | tuple):
            raise ValueError("forms must be a list of form names")
        wanted = []
        for form in forms:
            name = form.strip().upper() if isinstance(form, str) else ""
            if not _FORM.fullmatch(name):
                raise ValueError(f"invalid form name: {form!r}")
            if name not in wanted:
                wanted.append(name)
        if not wanted:
            wanted = list(DEFAULT_FORMS)
    limit = _clamp(limit, 1, 20, "limit")

    entry = _ticker_map().get(symbol)
    if entry is None:
        raise ValueError(f"ticker {symbol} was not found in the SEC company list")
    cik = entry["cik"]

    submissions = _get(
        SEC_SUBMISSIONS_URL.format(cik=cik), accept="application/json"
    ).json()
    if not isinstance(submissions, dict):
        raise ValueError("unexpected SEC submissions response")
    company = _text(submissions.get("name")) or _text(entry.get("title")) or symbol
    recent = (submissions.get("filings") or {}).get("recent") or {}

    def column(name: str) -> list[Any]:
        values = recent.get(name)
        return values if isinstance(values, list) else []

    forms_col = column("form")
    filings: list[dict[str, Any]] = []
    for index, form in enumerate(forms_col):
        if len(filings) >= limit:
            break
        if not isinstance(form, str) or form.upper() not in wanted:
            continue

        def pick(name: str, index: int = index) -> str | None:
            values = column(name)
            return _text(values[index]) if index < len(values) else None

        accession = pick("accessionNumber")
        if not accession:
            continue
        document = pick("primaryDocument")
        folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
        filings.append(
            {
                "form": form,
                "filing_date": pick("filingDate"),
                "report_date": pick("reportDate"),
                "accession_number": accession,
                "primary_document": document,
                "description": pick("primaryDocDescription"),
                "url": f"{folder}/{document}" if document else f"{folder}/",
            }
        )

    sources = [
        _source(
            f"{company} {item['form']} filed {item['filing_date'] or 'unknown date'}",
            item["url"],
            "SEC EDGAR "
            + " ".join(
                part
                for part in (
                    item["form"],
                    f"filed {item['filing_date']}" if item["filing_date"] else None,
                    f"for period {item['report_date']}" if item["report_date"] else None,
                    f"- {item['description']}" if item["description"] else None,
                )
                if part
            ),
            "sec-edgar",
        )
        for item in filings
    ]
    return {
        "symbol": symbol,
        "cik": cik,
        "company_name": company,
        "filings": filings,
        "as_of": _now(),
        "sources": sources,
    }


# -------------------------------------------------------------------------------------- FRED


def fred_series(series_id: str, observations: int = 12) -> dict[str, Any]:
    """Latest observations of a FRED series from the public CSV (no API key)."""
    if not isinstance(series_id, str):
        raise ValueError("series_id must be text")
    series_id = series_id.strip().upper()
    if not _SERIES.fullmatch(series_id):
        raise ValueError("series_id must be 1-32 characters from A-Z, 0-9 and '_'")
    observations = _clamp(observations, 1, 120, "observations")

    text = _get(FRED_CSV_URL, params={"id": series_id}, accept="text/csv").text
    points: list[dict[str, Any]] = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 2:
            continue
        date, raw = row[0].strip(), row[1].strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or raw in {"", "."}:
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if math.isfinite(value):
            points.append({"date": date, "value": value})
    if not points:
        raise ValueError(f"FRED series {series_id} returned no numeric observations")

    window = points[-observations:]
    latest = window[-1]
    previous = window[-2]["value"] if len(window) > 1 else None
    change = latest["value"] - previous if previous is not None else None
    change_pct = (
        change / abs(previous) * 100.0 if change is not None and previous not in (None, 0) else None
    )
    values = [point["value"] for point in window]
    title = FRED_PRESETS.get(series_id, series_id)
    url = f"https://fred.stlouisfed.org/series/{series_id}"
    snippet = f"{title}: {latest['value']:g} on {latest['date']}"
    if change is not None:
        snippet += f" ({change:+g} vs {window[-2]['date']})"
    return {
        "series_id": series_id,
        "title": title,
        "latest_date": latest["date"],
        "latest_value": latest["value"],
        "previous_value": previous,
        "change_1obs": change,
        "change_pct_1obs": change_pct,
        "min_in_window": min(values),
        "max_in_window": max(values),
        "observations": window,
        "as_of": _now(),
        "sources": [_source(f"FRED: {title}", url, snippet, "fred")],
    }


# ------------------------------------------------------------------------------------- arXiv


def _entry_text(entry: ET.Element, tag: str) -> str | None:
    node = entry.find(f"{_ATOM}{tag}")
    return _text(node.text) if node is not None and node.text else None


def arxiv_papers(query: str, category: str | None = "q-fin", limit: int = 5) -> dict[str, Any]:
    """Search arXiv (Atom API) and return paper metadata with abs-page URLs."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must not be empty")
    query = " ".join(query.split())
    if len(query) > 300:
        raise ValueError("query must be at most 300 characters")
    if category is not None:
        if not isinstance(category, str):
            raise ValueError("category must be text or None")
        category = category.strip() or None
        if category is not None and not _CATEGORY.fullmatch(category):
            raise ValueError("invalid arXiv category")
    limit = _clamp(limit, 1, 10, "limit")

    terms = f'all:"{query.replace(chr(34), " ")}"'
    search = f"cat:{category} AND {terms}" if category else terms
    body = _get(
        ARXIV_API_URL,
        params={
            "search_query": search,
            "start": 0,
            "max_results": limit,
            "sortBy": "relevance",
        },
        accept="application/atom+xml",
    ).text
    # ElementTree expands internal entities, so refuse documents that declare any.
    if re.search(r"<!(DOCTYPE|ENTITY)", body, re.IGNORECASE):
        raise ValueError("arXiv response contained an unsafe XML declaration")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as error:
        raise ValueError(f"arXiv returned unreadable XML: {error}") from error

    papers: list[dict[str, Any]] = []
    for entry in root.findall(f"{_ATOM}entry"):
        if len(papers) >= limit:
            break
        raw_id = _entry_text(entry, "id")
        title = _entry_text(entry, "title")
        if not raw_id or not title:
            continue
        url = None
        for link in entry.findall(f"{_ATOM}link"):
            href = link.get("href")
            if href and link.get("rel", "alternate") == "alternate" and link.get("type") in (
                None,
                "text/html",
            ):
                url = href
                break
        url = re.sub(r"^http://", "https://", url or raw_id)
        if not url.startswith("https://"):
            continue
        authors = [
            name
            for author in entry.findall(f"{_ATOM}author")
            if (name := _text(author.findtext(f"{_ATOM}name")))
        ]
        papers.append(
            {
                "id": raw_id.rsplit("/abs/", 1)[-1],
                "title": title,
                "authors": authors[:4],
                "published": _entry_text(entry, "published"),
                "summary": _text(entry.findtext(f"{_ATOM}summary"), 360),
                "url": url,
                "categories": [c.get("term") for c in entry.findall(f"{_ATOM}category") if c.get("term")],
            }
        )

    sources = [
        _source(
            paper["title"],
            paper["url"],
            f"arXiv {paper['id']}"
            + (f", published {paper['published'][:10]}" if paper["published"] else "")
            + (f": {paper['summary']}" if paper["summary"] else ""),
            "arxiv",
        )
        for paper in papers
    ]
    return {
        "query": query,
        "category": category,
        "papers": papers,
        "as_of": _now(),
        "sources": sources,
    }


# ------------------------------------------------------------------------------------ Yahoo

_YAHOO_NUMBERS = {
    "market_cap": "marketCap",
    "trailing_pe": "trailingPE",
    "forward_pe": "forwardPE",
    "price_to_book": "priceToBook",
    "dividend_yield": "dividendYield",
    "beta": "beta",
    "fifty_two_week_high": "fiftyTwoWeekHigh",
    "fifty_two_week_low": "fiftyTwoWeekLow",
    "profit_margins": "profitMargins",
    "revenue_growth": "revenueGrowth",
}


def yahoo_fundamentals(symbol: str) -> dict[str, Any]:
    """Headline fundamentals from Yahoo Finance via yfinance; absent fields are None."""
    symbol = _symbol(symbol)
    import yfinance as yf

    try:
        info = yf.Ticker(symbol).info
    except Exception as error:  # yfinance raises many unrelated types on network or parse errors
        raise ValueError(f"Yahoo Finance returned no data for {symbol}: {error}") from error
    if not isinstance(info, dict):
        info = {}

    price = _number(info.get("currentPrice"))
    if price is None:
        price = _number(info.get("regularMarketPrice"))
    fundamentals: dict[str, Any] = {
        "name": _text(info.get("longName")) or _text(info.get("shortName")),
        "sector": _text(info.get("sector")),
        "industry": _text(info.get("industry")),
        "currency": _text(info.get("currency")),
    }
    for key, source_key in _YAHOO_NUMBERS.items():
        fundamentals[key] = _number(info.get(source_key))
    fundamentals["current_price"] = price
    fundamentals["summary"] = _text(info.get("longBusinessSummary"), 400)
    if all(value is None for value in fundamentals.values()):
        raise ValueError(f"Yahoo Finance has no fundamentals for {symbol}")

    name = fundamentals["name"] or symbol
    parts = [f"{label} {fundamentals[key]:g}" for label, key in (
        ("price", "current_price"),
        ("trailing P/E", "trailing_pe"),
        ("market cap", "market_cap"),
    ) if fundamentals[key] is not None]
    snippet = f"{name}: " + ", ".join(parts) if parts else f"{name}: fundamentals snapshot"
    return {
        "symbol": symbol,
        "fundamentals": fundamentals,
        "as_of": _now(),
        "sources": [
            _source(
                f"Yahoo Finance: {name} ({symbol})",
                f"https://finance.yahoo.com/quote/{symbol}",
                snippet,
                "yahoo-finance",
            )
        ],
    }
