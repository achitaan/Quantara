"""The statistical screener: deterministic, data-only research ideas."""

import numpy as np
import pandas as pd

from quantara import market
from quantara.schemas import Bar, Dataset, DatasetView
from quantara.screener import DISCLAIMER, format_ideas_brief, screen_research_ideas

KINDS = {
    "diversifier",
    "cointegrated_pair",
    "regime_alert",
    "hrp_opportunity",
    "fat_tails",
}


def dataset_from_prices(prices, fixture=False, dataset_id=None):
    length = len(next(iter(prices.values())))
    days = pd.bdate_range("2023-01-02", periods=length, tz="UTC")
    bars = [
        Bar(
            timestamp=day.to_pydatetime(),
            symbol=symbol,
            open=float(values[i]),
            high=float(values[i]),
            low=float(values[i]),
            close=float(values[i]),
            volume=1000,
        )
        for symbol, values in prices.items()
        for i, day in enumerate(days)
    ]
    fields = dict(
        name="synthetic",
        source="test:screener",
        coverage="synthetic",
        bars=bars,
        fixture=fixture,
    )
    if dataset_id:
        return DatasetView(id=dataset_id, **fields)
    return Dataset(**fields)


def prices_from_returns(returns, start=100.0):
    returns = np.asarray(returns, dtype=float)
    return start * np.r_[1.0, np.cumprod(1 + returns)]


def returns_dataset(columns, **kwargs):
    return dataset_from_prices(
        {s: prices_from_returns(r) for s, r in columns.items()}, **kwargs
    )


def by_kind(result, kind):
    return [i for i in result["ideas"] if i["kind"] == kind]


def diversifier_dataset(**kwargs):
    rng = np.random.default_rng(7)
    n = 160
    factor = rng.normal(0.0004, 0.01, n)
    return returns_dataset(
        {
            "HELDA": factor + rng.normal(0, 0.002, n),
            "HELDB": factor + rng.normal(0, 0.002, n),
            "TWIN": factor + rng.normal(0, 0.003, n),
            "LOWCORR": rng.normal(0.0003, 0.01, n),
        },
        **kwargs,
    )


def cointegrated_dataset(stretch=3.0):
    rng = np.random.default_rng(11)
    n = 300
    base = np.cumsum(rng.normal(0.0002, 0.01, n))
    noise = np.zeros(n)
    for t in range(1, n):
        noise[t] = 0.6 * noise[t - 1] + rng.normal(0, 0.01)
    noise[-1] = stretch * noise[:-1].std()
    log_b = 4.0 + base
    log_a = 0.3 + log_b + noise
    return dataset_from_prices({"AAA": np.exp(log_a), "BBB": np.exp(log_b)})


def elevated_dataset():
    rng = np.random.default_rng(3)
    quiet, loud = 160, 20
    scale = np.r_[np.full(quiet, 0.004), np.full(loud, 0.03)]
    factor = rng.normal(0, 1, quiet + loud) * scale
    return returns_dataset(
        {
            "UP": factor + rng.normal(0, 0.001, quiet + loud),
            "DOWN": factor * 0.9 + rng.normal(0, 0.001, quiet + loud),
        }
    )


def hrp_dataset():
    rng = np.random.default_rng(5)
    n = 250
    return returns_dataset(
        {
            "CALM1": rng.normal(0.0003, 0.008, n),
            "CALM2": rng.normal(0.0003, 0.009, n),
            "WILD": rng.normal(0.0003, 0.05, n),
        }
    )


def fat_tail_dataset():
    rng = np.random.default_rng(9)
    n = 500
    factor = rng.standard_t(2.5, n) * 0.006
    return returns_dataset(
        {
            "FT1": factor + rng.normal(0, 0.001, n),
            "FT2": factor + rng.normal(0, 0.001, n),
        }
    )


def test_diversifier_surfaces_low_correlation_and_ignores_high():
    dataset = diversifier_dataset(dataset_id="ds-1")
    result = screen_research_ideas([dataset], portfolio_holdings=["HELDA", "HELDB"])
    ideas = by_kind(result, "diversifier")
    assert [i["symbols"] for i in ideas] == [["LOWCORR"]]
    idea = ideas[0]
    assert idea["dataset_id"] == "ds-1"
    assert idea["id"] == "diversifier:ds-1:LOWCORR"
    assert idea["metric_label"].startswith("Corr ")
    assert idea["action"] == {
        "tool": "covariance",
        "prompt": "Run a covariance and HRP analysis adding LOWCORR to my portfolio",
    }
    assert "TWIN" not in " ".join(i["id"] for i in ideas)
    assert result["disclaimer"] == DISCLAIMER
    assert result["uses_fixture"] is False
    assert result["screened_datasets"] == 1


def test_diversifier_needs_holdings_and_prefers_watchlist():
    dataset = diversifier_dataset()
    assert by_kind(screen_research_ideas([dataset], None), "diversifier") == []
    assert by_kind(screen_research_ideas([dataset], ["NOPE"]), "diversifier") == []
    # Holding everything but one symbol leaves a single candidate.
    result = screen_research_ideas(
        [dataset],
        portfolio_holdings=["helda", "heldb", "twin"],
        watchlist=["LOWCORR"],
    )
    assert [i["symbols"] for i in by_kind(result, "diversifier")] == [["LOWCORR"]]
    # A watchlist limits candidates to those symbols, so the uncorrelated one is skipped.
    result = screen_research_ideas(
        [dataset], portfolio_holdings=["HELDA", "HELDB"], watchlist=["TWIN"]
    )
    assert by_kind(result, "diversifier") == []


def test_cointegrated_pair_with_stretched_zscore():
    result = screen_research_ideas([cointegrated_dataset(3.0)])
    pairs = by_kind(result, "cointegrated_pair")
    assert len(pairs) == 1
    idea = pairs[0]
    assert idea["symbols"] == ["AAA", "BBB"]
    assert idea["metric_label"].startswith("z = +")
    assert "half-life" in idea["metric_label"]
    assert idea["score"] >= 0.75
    assert idea["action"] == {
        "tool": "cointegration",
        "prompt": "Analyze cointegration and mean-reversion between AAA and BBB",
    }
    assert len(idea["title"]) <= 65


def test_cointegrated_pair_ignored_when_spread_is_not_stretched():
    result = screen_research_ideas([cointegrated_dataset(0.0)])
    assert by_kind(result, "cointegrated_pair") == []


def test_independent_random_walks_are_not_cointegrated():
    rng = np.random.default_rng(21)
    dataset = returns_dataset(
        {"X": rng.normal(0, 0.01, 250), "Y": rng.normal(0, 0.01, 250)}
    )
    assert by_kind(screen_research_ideas([dataset]), "cointegrated_pair") == []


def test_elevated_regime_alert():
    result = screen_research_ideas([elevated_dataset()])
    alerts = by_kind(result, "regime_alert")
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert["metric_label"].endswith("pct vol")
    assert alert["action"]["tool"] == "regime"
    assert alert["symbols"] == ["DOWN", "UP"]
    assert alert["score"] > 0.67


def test_hrp_opportunity():
    result = screen_research_ideas([hrp_dataset()])
    ideas = by_kind(result, "hrp_opportunity")
    assert len(ideas) == 1
    idea = ideas[0]
    assert idea["metric_label"].startswith("-") and idea["metric_label"].endswith(
        "% vol via HRP"
    )
    assert idea["action"]["tool"] == "hrp"
    assert idea["score"] >= 0.4
    assert idea["symbols"] == ["CALM1", "CALM2", "WILD"]


def test_hrp_skipped_with_single_symbol():
    rng = np.random.default_rng(1)
    dataset = returns_dataset({"ONLY": rng.normal(0, 0.01, 100)})
    assert by_kind(screen_research_ideas([dataset]), "hrp_opportunity") == []


def test_fat_tails():
    result = screen_research_ideas([fat_tail_dataset()])
    ideas = by_kind(result, "fat_tails")
    assert len(ideas) == 1
    assert ideas[0]["metric_label"].startswith("Kurt +")
    assert ideas[0]["action"]["tool"] == "distribution"


def test_normal_returns_have_no_fat_tail_idea():
    rng = np.random.default_rng(13)
    dataset = returns_dataset(
        {"N1": rng.normal(0, 0.01, 400), "N2": rng.normal(0, 0.01, 400)}
    )
    assert by_kind(screen_research_ideas([dataset]), "fat_tails") == []


def test_empty_inputs_return_no_ideas():
    for datasets in ([], None):
        result = screen_research_ideas(datasets, ["AAPL"], ["MSFT"])
        assert result["ideas"] == []
        assert result["uses_fixture"] is False
        assert result["screened_datasets"] == 0
        assert format_ideas_brief(result) is None


def test_too_short_dataset_returns_no_ideas():
    rng = np.random.default_rng(2)
    dataset = returns_dataset({s: rng.normal(0, 0.01, 8) for s in ("S1", "S2", "S3")})
    result = screen_research_ideas([dataset], ["S1"], ["S2"])
    assert result["ideas"] == []
    assert format_ideas_brief(result) is None


def test_unaligned_symbols_do_not_crash():
    dataset = diversifier_dataset()
    kept = [
        b for b in dataset.bars if not (b.symbol == "TWIN" and b.timestamp.day < 15)
    ]
    ragged = Dataset(name="ragged", source="test", coverage="synthetic", bars=kept)
    result = screen_research_ideas([ragged], ["HELDA"])
    assert isinstance(result["ideas"], list)


def test_max_ideas_cap_ranking_and_determinism():
    rng = np.random.default_rng(17)
    n = 250
    base = np.cumsum(rng.normal(0.0002, 0.01, n))
    noise = np.zeros(n)
    for t in range(1, n):
        noise[t] = 0.6 * noise[t - 1] + rng.normal(0, 0.01)
    noise[-1] = 3.5 * noise[:-1].std()
    factor = rng.standard_t(2.5, n) * 0.006
    loud = np.r_[np.full(n - 20, 0.5), np.full(20, 4.0)]
    prices = {
        "HELD": prices_from_returns(factor * loud + rng.normal(0, 0.001, n)),
        "AAA": np.exp(4.3 + base + noise),
        "BBB": np.exp(4.0 + base),
        "FREE": prices_from_returns(rng.normal(0, 0.01, n)),
    }
    length = min(len(v) for v in prices.values())
    dataset = dataset_from_prices({k: v[:length] for k, v in prices.items()})

    full = screen_research_ideas([dataset], ["HELD"], max_ideas=10)
    again = screen_research_ideas([dataset], ["HELD"], max_ideas=10)
    assert full == again
    assert len(full["ideas"]) >= 2
    assert all(i["kind"] in KINDS for i in full["ideas"])
    scores = [i["score"] for i in full["ideas"]]
    assert scores == sorted(scores, reverse=True)
    assert len({i["id"] for i in full["ideas"]}) == len(full["ideas"])

    capped = screen_research_ideas([dataset], ["HELD"], max_ideas=1)
    assert capped["ideas"] == full["ideas"][:1]
    default = screen_research_ideas([dataset], ["HELD"])
    assert len(default["ideas"]) <= 5
    assert default["ideas"] == full["ideas"][:5]
    assert screen_research_ideas([dataset], ["HELD"], max_ideas=0)["ideas"] == []


def test_fixture_fallback_marks_uses_fixture():
    fixture = market.fixture()
    assert fixture.fixture is True
    result = screen_research_ideas([fixture], ["AAPL"])
    assert result["uses_fixture"] is True
    assert result["screened_datasets"] == 1

    real = fat_tail_dataset()
    mixed = screen_research_ideas([fixture, real])
    assert mixed["uses_fixture"] is False
    assert mixed["screened_datasets"] == 1


def test_format_ideas_brief_markdown():
    result = screen_research_ideas([hrp_dataset()])
    brief = format_ideas_brief(result)
    assert brief is not None
    assert result["ideas"][0]["title"] in brief
    assert DISCLAIMER in brief
    assert "synthetic" not in brief
    assert "Next step" not in brief
    detailed = format_ideas_brief(result, tone="detailed")
    assert "Next step" in detailed

    flagged = format_ideas_brief({**result, "uses_fixture": True})
    assert "synthetic fixture data" in flagged
