import json
import math

import pytest

from quantara import data_sources as ds


class FakeResponse:
    def __init__(self, *, payload=None, text="", status=200):
        self._payload = payload
        self.text = text
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture(autouse=True)
def fresh_cache():
    ds._ticker_cache.update({"at": 0.0, "map": None})
    yield
    ds._ticker_cache.update({"at": 0.0, "map": None})


def install(monkeypatch, handler):
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return handler(url, kwargs)

    monkeypatch.setattr(ds.httpx, "get", fake_get)
    return calls


def check_output(result):
    json.dumps(result, allow_nan=False)
    assert result["as_of"].endswith("+00:00")
    assert result["sources"]
    for source in result["sources"]:
        assert set(source) == {"title", "url", "snippet", "provider"}
        assert source["url"].startswith("https://")
        assert all(isinstance(value, str) and value for value in source.values())


# ---------------------------------------------------------------------------------- SEC

TICKERS = {
    "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    "1": {"cik_str": 789019, "ticker": "MSFT", "title": "MICROSOFT CORP"},
}
SUBMISSIONS = {
    "name": "Apple Inc.",
    "filings": {
        "recent": {
            "form": ["8-K", "4", "10-Q", "10-K", "10-Q"],
            "filingDate": ["2026-02-01", "2026-01-20", "2025-11-01", "2025-10-30", "2025-08-01"],
            "reportDate": ["2026-01-30", "", "2025-09-27", "2025-09-27", "2025-06-28"],
            "accessionNumber": [
                "0000320193-26-000010",
                "0000320193-26-000009",
                "0000320193-25-000099",
                "0000320193-25-000098",
                "0000320193-25-000070",
            ],
            "primaryDocument": ["a8k.htm", "form4.xml", "a10q.htm", "a10k.htm", ""],
            "primaryDocDescription": ["8-K", "Form 4", "10-Q", "10-K", "10-Q"],
        }
    },
}


def sec_handler(url, kwargs):
    if url == ds.SEC_TICKERS_URL:
        return FakeResponse(payload=TICKERS)
    if url == "https://data.sec.gov/submissions/CIK0000320193.json":
        return FakeResponse(payload=SUBMISSIONS)
    raise AssertionError(url)


def test_sec_filings_resolves_filters_and_builds_urls(monkeypatch):
    calls = install(monkeypatch, sec_handler)
    result = ds.sec_filings(" aapl ")
    check_output(result)
    assert (result["symbol"], result["cik"], result["company_name"]) == (
        "AAPL",
        "0000320193",
        "Apple Inc.",
    )
    assert [f["form"] for f in result["filings"]] == ["8-K", "10-Q", "10-K", "10-Q"]
    first = result["filings"][0]
    assert first["url"] == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019326000010/a8k.htm"
    )
    assert first["accession_number"] == "0000320193-26-000010"
    assert first["filing_date"] == "2026-02-01"
    assert first["report_date"] == "2026-01-30"
    # A missing primary document falls back to the filing folder and an empty date stays None.
    assert result["filings"][-1]["url"].endswith("/000032019325000070/")
    assert all("sec.gov" in s["url"] for s in result["sources"])
    for _, kwargs in calls:
        assert kwargs["timeout"] == 10.0
        assert "QuantaraResearch/1.0" in kwargs["headers"]["User-Agent"]


def test_sec_filings_form_filter_and_limit(monkeypatch):
    install(monkeypatch, sec_handler)
    only_k = ds.sec_filings("AAPL", forms=["10-k"])
    assert [f["form"] for f in only_k["filings"]] == ["10-K"]
    limited = ds.sec_filings("AAPL", limit=2)
    assert len(limited["filings"]) == 2
    assert len(ds.sec_filings("AAPL", limit=999)["filings"]) == 4
    assert len(ds.sec_filings("AAPL", limit=-5)["filings"]) == 1


def test_sec_ticker_list_is_cached(monkeypatch):
    calls = install(monkeypatch, sec_handler)
    ds.sec_filings("AAPL")
    ds.sec_filings("AAPL")
    assert [url for url, _ in calls].count(ds.SEC_TICKERS_URL) == 1
    # Past the cache lifetime the list is fetched again.
    ds._ticker_cache["at"] -= ds.TICKER_CACHE_SECONDS + 1
    ds.sec_filings("AAPL")
    assert [url for url, _ in calls].count(ds.SEC_TICKERS_URL) == 2


def test_sec_filings_rejects_bad_input(monkeypatch):
    install(monkeypatch, sec_handler)
    with pytest.raises(ValueError, match="not found"):
        ds.sec_filings("ZZZZ")
    for bad in ("", "has space", "A" * 16, "bad$", None):
        with pytest.raises(ValueError):
            ds.sec_filings(bad)
    with pytest.raises(ValueError):
        ds.sec_filings("AAPL", forms=["10-K; drop"])
    with pytest.raises(ValueError):
        ds.sec_filings("AAPL", forms="10-K")


# --------------------------------------------------------------------------------- FRED

CSV = "observation_date,DGS10\n2026-01-01,4.00\n2026-01-02,.\n2026-01-05,4.10\n2026-01-06,4.25\n"


def fred_handler(url, kwargs):
    assert url == ds.FRED_CSV_URL
    if kwargs["params"]["id"] == "NOPE":
        return FakeResponse(status=400)
    return FakeResponse(text=CSV)


def test_fred_series_skips_missing_and_computes_deltas(monkeypatch):
    calls = install(monkeypatch, fred_handler)
    result = ds.fred_series("dgs10", observations=12)
    check_output(result)
    assert calls[0][1]["params"] == {"id": "DGS10"}
    assert result["series_id"] == "DGS10"
    assert result["title"] == ds.FRED_PRESETS["DGS10"]
    assert [p["date"] for p in result["observations"]] == [
        "2026-01-01",
        "2026-01-05",
        "2026-01-06",
    ]
    assert result["latest_date"] == "2026-01-06"
    assert result["latest_value"] == 4.25
    assert result["previous_value"] == 4.10
    assert result["change_1obs"] == pytest.approx(0.15)
    assert result["change_pct_1obs"] == pytest.approx(0.15 / 4.10 * 100)
    assert (result["min_in_window"], result["max_in_window"]) == (4.0, 4.25)
    assert result["sources"][0]["url"] == "https://fred.stlouisfed.org/series/DGS10"


def test_fred_series_window_and_single_point(monkeypatch):
    install(monkeypatch, fred_handler)
    assert len(ds.fred_series("DGS10", observations=2)["observations"]) == 2
    assert len(ds.fred_series("DGS10", observations=0)["observations"]) == 1
    single = ds.fred_series("DGS10", observations=1)
    assert single["previous_value"] is None
    assert single["change_1obs"] is None and single["change_pct_1obs"] is None
    json.dumps(single, allow_nan=False)


def test_fred_zero_previous_has_no_percent(monkeypatch):
    install(monkeypatch, lambda url, kw: FakeResponse(text="DATE,X\n2026-01-01,0\n2026-01-02,1\n"))
    result = ds.fred_series("X")
    assert result["change_1obs"] == 1.0
    assert result["change_pct_1obs"] is None
    assert result["title"] == "X"


def test_fred_series_errors(monkeypatch):
    install(monkeypatch, fred_handler)
    for bad in ("", "lower case", "a-b", "X" * 33, None):
        with pytest.raises(ValueError):
            ds.fred_series(bad)
    with pytest.raises(ValueError):
        ds.fred_series("NOPE")
    install(monkeypatch, lambda url, kw: FakeResponse(text="DATE,X\n2026-01-01,.\n"))
    with pytest.raises(ValueError, match="no numeric"):
        ds.fred_series("X")


# -------------------------------------------------------------------------------- arXiv

LONG = "word " * 200
ATOM = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2401.00001v1</id>
    <published>2024-01-01T00:00:00Z</published>
    <title>Volatility
      Forecasting</title>
    <summary>{LONG}</summary>
    <author><name>A One</name></author><author><name>B Two</name></author>
    <author><name>C Three</name></author><author><name>D Four</name></author>
    <author><name>E Five</name></author>
    <link href="http://arxiv.org/abs/2401.00001v1" rel="alternate" type="text/html"/>
    <link href="http://arxiv.org/pdf/2401.00001v1" rel="related" type="application/pdf"/>
    <category term="q-fin.ST"/><category term="stat.ML"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2401.00002v2</id>
    <title>Second</title>
  </entry>
</feed>"""


def test_arxiv_parses_atom_and_builds_query(monkeypatch):
    calls = install(monkeypatch, lambda url, kw: FakeResponse(text=ATOM))
    result = ds.arxiv_papers("  volatility   forecasting ", limit=5)
    check_output(result)
    params = calls[0][1]["params"]
    assert calls[0][0] == ds.ARXIV_API_URL
    assert params["search_query"] == 'cat:q-fin AND all:"volatility forecasting"'
    assert params["max_results"] == 5 and params["sortBy"] == "relevance"
    first, second = result["papers"]
    assert first["id"] == "2401.00001v1"
    assert first["title"] == "Volatility Forecasting"
    assert first["authors"] == ["A One", "B Two", "C Three", "D Four"]
    assert first["published"] == "2024-01-01T00:00:00Z"
    assert len(first["summary"]) == 360 and first["summary"].endswith("…")
    assert first["url"] == "https://arxiv.org/abs/2401.00001v1"
    assert first["categories"] == ["q-fin.ST", "stat.ML"]
    # No link element: falls back to the https form of the id; missing fields stay None/empty.
    assert second["url"] == "https://arxiv.org/abs/2401.00002v2"
    assert second["summary"] is None and second["authors"] == []
    assert result["sources"][0]["provider"] == "arxiv"


def test_arxiv_category_options(monkeypatch):
    calls = install(monkeypatch, lambda url, kw: FakeResponse(text=ATOM))
    ds.arxiv_papers("risk", category=None, limit=99)
    assert calls[0][1]["params"]["search_query"] == 'all:"risk"'
    assert calls[0][1]["params"]["max_results"] == 10
    ds.arxiv_papers("risk", category="cs.LG")
    assert calls[1][1]["params"]["search_query"].startswith("cat:cs.LG AND ")
    limited = ds.arxiv_papers("risk", limit=1)
    assert len(limited["papers"]) == 1


def test_arxiv_rejects_bad_input_and_unsafe_xml(monkeypatch):
    install(monkeypatch, lambda url, kw: FakeResponse(text=ATOM))
    for bad in ("", "   ", "x" * 301, None):
        with pytest.raises(ValueError):
            ds.arxiv_papers(bad)
    with pytest.raises(ValueError):
        ds.arxiv_papers("risk", category="q-fin OR all:x")
    install(monkeypatch, lambda url, kw: FakeResponse(text='<!DOCTYPE x [<!ENTITY a "b">]><feed/>'))
    with pytest.raises(ValueError, match="unsafe"):
        ds.arxiv_papers("risk")
    install(monkeypatch, lambda url, kw: FakeResponse(text="<feed"))
    with pytest.raises(ValueError, match="unreadable"):
        ds.arxiv_papers("risk")


def test_arxiv_empty_feed_has_no_sources(monkeypatch):
    install(
        monkeypatch,
        lambda url, kw: FakeResponse(text='<feed xmlns="http://www.w3.org/2005/Atom"/>'),
    )
    result = ds.arxiv_papers("nothing")
    assert result["papers"] == [] and result["sources"] == []


# -------------------------------------------------------------------------------- Yahoo


def fake_ticker(info=None, error=None):
    class FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol

        @property
        def info(self):
            if error:
                raise error
            return info

    return FakeTicker


def test_yahoo_fundamentals_partial_and_nan(monkeypatch):
    info = {
        "longName": "Apple Inc.",
        "sector": "Technology",
        "currency": "USD",
        "marketCap": 3_000_000_000_000,
        "trailingPE": float("nan"),
        "forwardPE": float("inf"),
        "beta": "n/a",
        "regularMarketPrice": 190.5,
        "dividendYield": True,
        "longBusinessSummary": "S " * 400,
        "fiftyTwoWeekHigh": 200.0,
    }
    monkeypatch.setattr("yfinance.Ticker", fake_ticker(info))
    result = ds.yahoo_fundamentals("aapl")
    check_output(result)
    data = result["fundamentals"]
    assert result["symbol"] == "AAPL"
    assert data["name"] == "Apple Inc." and data["sector"] == "Technology"
    assert data["industry"] is None
    assert data["market_cap"] == 3_000_000_000_000
    assert data["current_price"] == 190.5
    for key in ("trailing_pe", "forward_pe", "beta", "dividend_yield", "price_to_book"):
        assert data[key] is None
    assert data["fifty_two_week_high"] == 200.0 and data["fifty_two_week_low"] is None
    assert len(data["summary"]) == 400
    assert not any(isinstance(v, float) and not math.isfinite(v) for v in data.values())
    assert result["sources"][0]["url"] == "https://finance.yahoo.com/quote/AAPL"


def test_yahoo_prefers_current_price_and_falls_back_to_short_name(monkeypatch):
    info = {"shortName": "Short", "currentPrice": 10.0, "regularMarketPrice": 11.0}
    monkeypatch.setattr("yfinance.Ticker", fake_ticker(info))
    data = ds.yahoo_fundamentals("BRK-B")["fundamentals"]
    assert data["current_price"] == 10.0 and data["name"] == "Short"


def test_yahoo_errors(monkeypatch):
    for bad in ("", "a b", "X" * 16, None):
        with pytest.raises(ValueError):
            ds.yahoo_fundamentals(bad)
    monkeypatch.setattr("yfinance.Ticker", fake_ticker({}))
    with pytest.raises(ValueError, match="no fundamentals"):
        ds.yahoo_fundamentals("AAPL")
    monkeypatch.setattr("yfinance.Ticker", fake_ticker(None))
    with pytest.raises(ValueError):
        ds.yahoo_fundamentals("AAPL")
    monkeypatch.setattr("yfinance.Ticker", fake_ticker(error=RuntimeError("offline")))
    with pytest.raises(ValueError, match="offline"):
        ds.yahoo_fundamentals("AAPL")


def test_presets_cover_common_series():
    assert {"DGS10", "DGS2", "T10Y2Y", "FEDFUNDS", "CPIAUCSL", "VIXCLS", "UNRATE"} <= set(
        ds.FRED_PRESETS
    )
