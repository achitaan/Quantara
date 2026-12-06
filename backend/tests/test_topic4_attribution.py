"""Topic 4: P&L and cost decomposition, Brinson-Fachler attribution and Newey-West factor regressions."""

from dataclasses import replace
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from quantara import attribution, market, simulation
from quantara.api import create_app
from quantara.config import Settings
from quantara.schemas import AttributionRequest, Backtest, Dataset, Strategy

from test_m1_risk_and_strategies import random_walks, stamps

OWNER = "demo"
BACKEND = Path(__file__).resolve().parents[1]


def assert_json_safe(result):
    text = json.dumps(result, allow_nan=False)
    assert json.loads(text) == result


def dataset_from(paths, actions=(), start="2022-01-03", gap=0.0):
    """Daily bars; ``gap`` makes each open differ from the prior close so fills are not at close."""
    n = len(next(iter(paths.values())))
    rows = []
    for symbol, closes in paths.items():
        previous = None
        for ts, close in zip(stamps(n, start), closes):
            close = float(close)
            opening = close if previous is None else previous * (1 + gap)
            rows.append(
                dict(
                    timestamp=ts,
                    symbol=symbol,
                    open=opening,
                    high=max(opening, close) * 1.001,
                    low=min(opening, close) * 0.999,
                    close=close,
                    volume=1e9,
                )
            )
            previous = close
    return Dataset(name="t4", source="synthetic", coverage="test", bars=rows, actions=list(actions))


def split_dividend_fixture(n=160):
    paths = random_walks(["AAA", "BBB", "CCC", "SPY"], n, seed=11, drifts=[0.0006, 0.0003, 0.0001, 0.0003])
    split_at, dividend_at = 70, 100
    paths["AAA"] = paths["AAA"].copy()
    paths["AAA"][split_at:] = paths["AAA"][split_at:] / 2.0  # raw prices halve on a 2-for-1 split
    days = stamps(n)
    actions = [
        {"timestamp": days[split_at], "symbol": "AAA", "type": "split", "amount": 2.0},
        {"timestamp": days[dividend_at], "symbol": "BBB", "type": "dividend", "amount": 0.75},
    ]
    data = dataset_from(paths, actions, gap=0.002)
    return data, days[split_at], days[dividend_at]


def costed_run(data, cash_yield=0.03):
    strategy = Strategy(
        name="ew", type="rebalance", method="equal_weight", symbols=["AAA", "BBB", "CCC"], rebalance_every=7
    )
    config = Backtest(
        dataset_id="d",
        strategy_id="s",
        benchmark="SPY",
        commission=1.25,
        slippage_bps=7,
        spread_bps=4,
        cash_yield=cash_yield,
    )
    return strategy, config, simulation.run(data, strategy, config)


# --------------------------------------------------------------------------- layer 1 oracle


def test_pnl_decomposition_reconciles_exactly_with_splits_dividends_costs_and_cash_yield():
    data, split_day, dividend_day = split_dividend_fixture()
    _, config, run = costed_run(data)
    state = run["state"]
    assert any(e["type"] == "split" for e in state["events"])
    assert any(e["type"] == "dividend" for e in state["events"])
    pnl = attribution.pnl_decomposition(state, data, config.capital)

    ending = state["equity"][-1]["equity"]
    assert pnl["ending_equity"] == pytest.approx(ending, abs=1e-6)
    assert pnl["total_net_pnl"] == pytest.approx(ending - config.capital, abs=1e-6)
    assert pnl["reconciled"] is True
    assert pnl["reconciliation_error"] < 0.01
    assert abs(pnl["total_gross_pnl"] - pnl["total_costs"] - pnl["total_net_pnl"]) < 0.01
    by_symbol_net = sum(r["net_pnl"] for r in pnl["by_symbol"])
    assert abs(by_symbol_net + pnl["cash_interest"] - pnl["total_net_pnl"]) < 0.01
    assert all(r["ledger_matches_state"] for r in pnl["by_symbol"])

    # Costs: every fill's commission and (market-order) slippage, separately.
    fills = state["fills"]
    assert pnl["total_commission"] == pytest.approx(1.25 * len(fills), abs=1e-9)
    assert pnl["total_slippage"] == pytest.approx(sum(f["slippage_cost"] for f in fills), rel=1e-9)
    assert pnl["total_slippage"] > 0 and pnl["total_costs"] > 0
    assert pnl["cost_drag_bps"] == pytest.approx(pnl["total_costs"] / config.capital * 1e4)

    # Dividend: shares held just before the dividend bar's fills times the amount, exactly.
    held = sum(
        (1 if f["side"] == "buy" else -1) * f["quantity"]
        for f in fills
        if f["symbol"] == "BBB" and pd.Timestamp(f["timestamp"]) < pd.Timestamp(dividend_day)
    )
    assert held > 0
    assert pnl["dividends"] == pytest.approx(held * 0.75, rel=1e-12)
    assert next(r for r in pnl["by_symbol"] if r["symbol"] == "BBB")["dividends"] == pytest.approx(held * 0.75)

    # Cash interest: idle cash x 3% x calendar days / 365 between consecutive executed bars.
    executed = state["equity"][1:]
    expected_interest = 0.0
    for previous, current in zip(executed, executed[1:]):
        days = (pd.Timestamp(current["timestamp"]) - pd.Timestamp(previous["timestamp"])).total_seconds() / 86400
        expected_interest += previous["cash"] * 0.03 * min(30.0, days) / 365
    assert pnl["cash_interest"] > 0
    assert pnl["cash_interest"] == pytest.approx(state["cash_interest"], abs=1e-12)
    assert pnl["cash_interest"] == pytest.approx(expected_interest, rel=1e-9)

    # The split doubled shares and halved the average cost of the lot held across it.
    aaa = next(r for r in pnl["by_symbol"] if r["symbol"] == "AAA")
    assert aaa["shares_held"] == pytest.approx(state["holdings"]["AAA"], rel=1e-12)
    assert aaa["average_cost"] < 0.75 * data.bars[0].close  # post-split basis, not pre-split
    assert pnl["by_symbol"] == sorted(pnl["by_symbol"], key=lambda r: -abs(r["net_pnl"]))
    for row in pnl["by_symbol"]:
        assert row["contribution_pct"] == pytest.approx(row["net_pnl"] / config.capital)
    assert pnl["gross_return"] == pytest.approx(pnl["total_gross_pnl"] / config.capital)
    assert_json_safe(attribution.clean(pnl))


def test_gross_price_is_the_bar_open_and_slippage_matches_the_recorded_cost():
    data, _, _ = split_dividend_fixture()
    _, _, run = costed_run(data)
    opens = {(pd.Timestamp(b.timestamp), b.symbol): b.open for b in data.bars}
    for fill in run["state"]["fills"]:
        sign = 1 if fill["side"] == "buy" else -1
        spec_gross = fill["price"] - sign * fill["slippage_cost"] / fill["quantity"]
        assert spec_gross == pytest.approx(opens[(pd.Timestamp(fill["timestamp"]), fill["symbol"])], rel=1e-12)


# --------------------------------------------------------------------------- layer 2 oracle


def test_brinson_fachler_matches_textbook_formulas_and_sums_exactly():
    w = {"Equity": 0.70, "Bonds": 0.20, "Cash": 0.10}
    W = {"Equity": 0.60, "Bonds": 0.30, "Cash": 0.10}
    r = {"Equity": 0.052, "Bonds": 0.018, "Cash": 0.004}
    b = {"Equity": 0.040, "Bonds": 0.025, "Cash": 0.004}
    out = attribution.brinson_fachler(w, W, r, b)
    R = 0.70 * 0.052 + 0.20 * 0.018 + 0.10 * 0.004
    B = 0.60 * 0.040 + 0.30 * 0.025 + 0.10 * 0.004
    assert out["portfolio_return"] == pytest.approx(R, abs=1e-15)
    assert out["benchmark_return"] == pytest.approx(B, abs=1e-15)
    rows = {row["bucket"]: row for row in out["by_bucket"]}
    for k in w:
        assert rows[k]["allocation"] == pytest.approx((w[k] - W[k]) * (b[k] - B), abs=1e-15)
        assert rows[k]["selection"] == pytest.approx(W[k] * (r[k] - b[k]), abs=1e-15)
        assert rows[k]["interaction"] == pytest.approx((w[k] - W[k]) * (r[k] - b[k]), abs=1e-15)
    # Hand numbers: Equity allocation (0.1)(0.040 - 0.0319) = 0.00081.
    assert rows["Equity"]["allocation"] == pytest.approx(0.1 * (0.040 - B), abs=1e-15)
    assert B == pytest.approx(0.0319)
    assert rows["Equity"]["selection"] == pytest.approx(0.6 * 0.012)
    assert rows["Bonds"]["interaction"] == pytest.approx(-0.1 * -0.007)
    total = out["allocation_effect"] + out["selection_effect"] + out["interaction_effect"]
    assert abs(total - (R - B)) < 1e-12
    assert abs(total - out["total_active_return"]) < 1e-12
    assert out["reconciliation_error"] < 1e-12

    # A bucket the portfolio skips takes r_i = b_i, so its selection and interaction vanish.
    skipped = attribution.brinson_fachler(
        {"A": 1.0}, {"A": 0.5, "B": 0.5}, {"A": 0.03}, {"A": 0.01, "B": 0.02}
    )
    rows = {row["bucket"]: row for row in skipped["by_bucket"]}
    assert rows["B"]["selection"] == 0 and rows["B"]["interaction"] == 0
    assert rows["B"]["allocation"] == pytest.approx(-0.5 * (0.02 - 0.015))
    assert skipped["reconciliation_error"] < 1e-12
    assert skipped["total_active_return"] == pytest.approx(0.03 - 0.015)


def test_compute_brinson_on_a_real_backtest_is_exact_and_discloses_the_residual():
    data, _, _ = split_dividend_fixture()
    strategy, config, run = costed_run(data)
    out = attribution.compute_brinson(run["state"], data, strategy.symbols, None, config.cash_yield)
    assert out["status"] == "computed" and out["benchmark_kind"] == "equal_weight"
    assert out["benchmark_weights"] == pytest.approx({"AAA": 1 / 3, "BBB": 1 / 3, "CCC": 1 / 3})
    effects = out["allocation_effect"] + out["selection_effect"] + out["interaction_effect"]
    assert abs(effects - out["total_active_return"]) < 1e-10
    assert out["reconciliation_error"] < 1e-10
    assert out["holdings_return"] == pytest.approx(out["holdings_return_check"], abs=1e-10)
    assert out["actual_net_active_return"] == pytest.approx(
        out["total_active_return"] + out["trading_and_timing_residual"], abs=1e-12
    )
    assert out["trading_and_timing_residual"] != 0  # fills at the open and costs are not hidden
    assert out["periods"] == len(run["state"]["equity"]) - 2
    buckets = {row["bucket"] for row in out["by_bucket"]}
    assert {"AAA", "BBB", "CCC", "CASH"} <= buckets
    assert sum(row["portfolio_weight"] for row in out["by_bucket"]) == pytest.approx(1, abs=1e-9)
    assert sum(row["total_effect"] for row in out["by_bucket"]) == pytest.approx(out["total_active_return"], abs=1e-12)

    custom = attribution.compute_brinson(run["state"], data, strategy.symbols, {"AAA": 2, "SPY": 2}, config.cash_yield)
    assert custom["benchmark_kind"] == "custom"
    assert custom["benchmark_weights"] == {"AAA": 0.5, "SPY": 0.5}
    assert custom["reconciliation_error"] < 1e-10
    with pytest.raises(ValueError, match="without dataset bars"):
        attribution.compute_brinson(run["state"], data, strategy.symbols, {"ZZZ": 1}, 0.0)


# --------------------------------------------------------------------------- layer 3 oracle


def manual_newey_west(y, X, m):
    T = len(y)
    beta = np.linalg.solve(X.T @ X, X.T @ y)
    e = y - X @ beta
    omega = np.zeros((X.shape[1], X.shape[1]))
    for t in range(T):
        omega += e[t] ** 2 * np.outer(X[t], X[t])
    for j in range(1, m + 1):
        weight = 1 - j / (m + 1)
        for t in range(j, T):
            omega += weight * e[t] * e[t - j] * (np.outer(X[t], X[t - j]) + np.outer(X[t - j], X[t]))
    omega /= T
    inv = np.linalg.inv(X.T @ X)
    return T * inv @ omega @ inv


def test_newey_west_recovers_factor_loadings_with_wider_hac_errors_under_autocorrelation():
    rng = np.random.default_rng(2024)
    T = 2000

    def ar1(phi, sd):
        shocks = rng.normal(0, sd, T)
        out = np.empty(T)
        out[0] = shocks[0] / math.sqrt(1 - phi**2)
        for t in range(1, T):
            out[t] = phi * out[t - 1] + shocks[t]
        return out

    market_ret = ar1(0.5, 0.01)
    bonds = ar1(0.5, 0.006)
    eps = ar1(0.6, 0.002)
    alpha = 0.0004
    y = alpha + 0.8 * market_ret + 0.4 * bonds + eps
    X = np.column_stack([np.ones(T), market_ret, bonds])
    fit = attribution.ols_newey_west(y, X)

    assert fit["lags"] == math.floor(4 * (T / 100) ** (2 / 9))
    assert fit["params"][1] == pytest.approx(0.8, abs=0.03)
    assert fit["params"][2] == pytest.approx(0.4, abs=0.04)
    assert fit["params"][0] == pytest.approx(alpha, abs=4 * fit["se"][0])
    assert fit["r_squared"] > 0.85
    eig = np.linalg.eigvalsh(fit["cov"])
    assert (eig > 0).all()  # Bartlett weights keep the HAC covariance positive definite
    assert (fit["se"] > fit["naive_se"]).all()  # positive autocorrelation widens every SE
    assert fit["se"][0] > 1.5 * fit["naive_se"][0]
    np.testing.assert_allclose(fit["cov"], manual_newey_west(y, X, fit["lags"]), rtol=1e-9)
    # Student-t(T-k) inference on the HAC errors.
    from scipy import stats

    t1 = fit["params"][1] / fit["se"][1]
    assert fit["tstat"][1] == pytest.approx(t1)
    assert fit["pvalue"][1] == pytest.approx(2 * stats.t.sf(abs(t1), T - 3))
    crit = stats.t.ppf(0.975, T - 3)
    assert fit["ci_95"][2][0] == pytest.approx(fit["params"][2] - crit * fit["se"][2])
    assert fit["ci_95"][2][0] < 0.4 < fit["ci_95"][2][1]
    assert fit["adj_r_squared"] < fit["r_squared"]


def test_factor_attribution_reports_capm_and_multi_factor_proxies_with_honest_statuses():
    n = 400
    rng = np.random.default_rng(5)
    names = ["SPY", "IWM", "TLT", "GLD", "AAA", "BBB"]
    paths = random_walks(names, n, seed=9, drifts=[0.0003, 0.0002, 0.0001, 0.0002, 0.0004, 0.0])
    data = dataset_from(paths)
    tr = attribution._total_return_daily(data)
    rets = tr.pct_change(fill_method=None).dropna()
    y = 0.0001 + 0.9 * (rets["SPY"] - 0.02 / 252) + 0.3 * (rets["TLT"] - 0.02 / 252) + rng.normal(0, 0.001, len(rets))
    equity = 1e5 * np.r_[1.0, np.cumprod(1 + y.to_numpy() + 0.02 / 252)]
    curve = [{"timestamp": ts.isoformat(), "equity": float(v)} for ts, v in zip(tr.index, equity)]
    out = attribution.factor_attribution(curve, data, "SPY", 0.02)
    capm = out["benchmark_regression"]
    assert capm["status"] == "estimated" and capm["observations"] == n - 1
    assert capm["beta"] == pytest.approx(0.9, abs=0.1)
    for key in ("alpha_annualized", "alpha_se_annualized", "alpha_tstat", "alpha_pvalue", "alpha_ci_95",
                "beta_se", "beta_tstat", "beta_pvalue", "r_squared", "residual_vol_annualized",
                "active_return_annualized", "tracking_error_annualized", "information_ratio",
                "information_ratio_tstat"):
        assert capm[key] is not None, key
    multi = out["factor_attribution"]
    assert multi["status"] == "estimated"
    loads = {f["factor"]: f for f in multi["factors"]}
    assert set(loads) == {"market", "size_proxy", "bonds_proxy", "commodities_proxy", "momentum_proxy"}
    assert loads["market"]["beta"] == pytest.approx(0.9, abs=0.05)
    assert loads["bonds_proxy"]["beta"] == pytest.approx(0.3, abs=0.05)
    assert loads["commodities_proxy"]["pvalue"] > 0.001
    assert multi["r_squared"] > 0.9 and multi["adj_r_squared"] <= multi["r_squared"]
    assert "Kenneth French" in multi["proxy_disclosure"]
    assert_json_safe(attribution.clean(out))

    short = attribution.factor_attribution(curve[:15], data, "SPY", 0.02)
    assert short["benchmark_regression"]["status"] == "insufficient_sample"
    assert short["factor_attribution"]["status"] == "single_factor_only"
    lonely = dataset_from({k: paths[k] for k in ("SPY", "AAA")})
    single = attribution.factor_attribution(curve, lonely, "SPY", 0.02)["factor_attribution"]
    assert single["status"] == "single_factor_only" and single["factors"] == ["market"]
    missing = attribution.factor_attribution(curve, lonely, "QQQ", 0.02)
    assert missing["benchmark_regression"]["status"] == "benchmark_unavailable"


def test_momentum_proxy_is_strictly_causal():
    n, t_star = 330, 290
    paths = random_walks(["AAA", "BBB", "CCC", "DDD", "EEE"], n, seed=17, drifts=[0.001, 0.0005, 0.0, -0.0005, -0.001])
    shocked = {s: p.copy() for s, p in paths.items()}
    for i, s in enumerate(shocked):
        shocked[s][t_star + 1 :] *= np.exp(np.cumsum(np.full(n - t_star - 1, 0.02 * (i - 2))))
    base = attribution.momentum_factor(dataset_from(paths))
    other = attribution.momentum_factor(dataset_from(shocked))
    assert base is not None and len(base) == n - 252
    cutoff = pd.Timestamp(stamps(n)[t_star]).normalize()
    early, early_other = base[base.index <= cutoff], other[other.index <= cutoff]
    assert len(early) == t_star - 252 + 1
    pd.testing.assert_series_equal(early, early_other, check_exact=True)
    assert not np.allclose(base[base.index > cutoff], other[other.index > cutoff])
    # Fewer than four symbols or 265 bars: not built.
    assert attribution.momentum_factor(dataset_from({k: paths[k] for k in ("AAA", "BBB", "CCC")})) is None
    assert attribution.momentum_factor(dataset_from({k: v[:260] for k, v in paths.items()})) is None


def test_attribute_record_is_json_safe_with_provenance_and_takeaways():
    data, _, _ = split_dividend_fixture()
    strategy, config, run = costed_run(data)
    record = {"id": "bt1", "name": "ew", "config": config.model_dump(mode="json"), **run}
    out = attribution.attribute_record("backtest", record, data, symbols=strategy.symbols)
    assert_json_safe(out)
    prov = out["provenance"]
    assert prov["source_kind"] == "backtest" and prov["source_id"] == "bt1"
    assert prov["dataset_version"] == market.version(data) and prov["dataset_version_matches_record"] is True
    assert prov["observations"] == len(run["state"]["equity"]) - 1
    assert out["pnl_decomposition"]["reconciled"] is True
    assert out["benchmark_regression"]["status"] == "estimated"
    assert out["factor_attribution"]["status"] in ("estimated", "single_factor_only")
    assert len(out["statistical_takeaways"]) >= 5
    assert out["assumptions"] and out["limitations"]
    joined = " ".join(out["statistical_takeaways"])
    assert "Newey-West" in joined and "allocation" in joined and "not investment advice" in joined
    with pytest.raises(ValueError, match="not executed"):
        attribution.attribute_record("paper", {"config": {}, "state": simulation.initial_state(1000)}, data)


# --------------------------------------------------------------------------- schema, HTTP, imports


def test_request_requires_exactly_one_source():
    AttributionRequest(backtest_id="b")
    AttributionRequest(paper_id="p", benchmark_weights={"SPY": 1}, risk_free_rate=0.05)
    for bad in ({}, {"backtest_id": "b", "paper_id": "p"}, {"backtest_id": "b", "risk_free_rate": 0.3},
                {"backtest_id": "b", "benchmark_weights": {"SPY": -1}}, {"backtest_id": "b", "x": 1}):
        with pytest.raises(ValidationError):
            AttributionRequest(**bad)


def login(client, username="demo", password=None):
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password or os.environ["TEAM_PASSWORD"]},
    )
    assert response.status_code == 200, response.text


def finish(client, response):
    assert response.status_code == 200, response.text
    identifier = response.json()["id"]
    for _ in range(1500):
        job = client.get("/api/v1/jobs/" + identifier).json()
        if job["status"] in ("complete", "failed", "cancelled"):
            return job
        time.sleep(0.03)
    pytest.fail("Job timeout")


@pytest.fixture
def ws(tmp_path):
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "topic4.db"))
    with TestClient(create_app(config)) as client:
        login(client)
        yield client, client.app.state.store


def test_attribution_endpoint_for_backtests_and_paper_accounts_is_owner_scoped(ws):
    client, store = ws
    dataset_id = store.create("dataset", OWNER, market.fixture().model_dump(mode="json"))["id"]
    strategy_id = store.create(
        "strategy",
        OWNER,
        Strategy(name="ew", type="rebalance", method="equal_weight", symbols=["AAPL", "MSFT"]).model_dump(mode="json"),
    )["id"]
    costs = {"commission": 1.0, "slippage_bps": 5, "spread_bps": 2, "cash_yield": 0.02}
    backtest = finish(
        client, client.post("/api/v1/backtests", json={"dataset_id": dataset_id, "strategy_id": strategy_id, **costs})
    )
    assert backtest["status"] == "complete", backtest
    backtest_id = backtest["result"]["id"]
    route = "/api/v1/research/attribution"

    done = finish(client, client.post(route, json={"backtest_id": backtest_id}))
    assert done["status"] == "complete", done
    result = done["result"]
    assert_json_safe(result)
    assert result["provenance"]["source_kind"] == "backtest" and result["provenance"]["source_id"] == backtest_id
    assert result["provenance"]["dataset_id"] == dataset_id and result["provenance"]["fixture"] is True
    assert result["pnl_decomposition"]["reconciled"] is True
    assert result["pnl_decomposition"]["cash_interest"] > 0
    assert result["brinson_fachler"]["benchmark_weights"] == {"AAPL": 0.5, "MSFT": 0.5}
    assert result["benchmark_regression"]["status"] == "estimated"
    report = store.get("report", result["report_id"], OWNER)
    assert report["name"] == "portfolio_attribution"
    assert report["result"]["statistical_takeaways"] == result["statistical_takeaways"]

    paper = client.post(
        "/api/v1/paper-accounts",
        json={"name": "p", "config": {"dataset_id": dataset_id, "strategy_id": strategy_id, **costs}},
    )
    assert paper.status_code == 200, paper.text
    paper_id = paper.json()["id"]
    assert client.post(f"/api/v1/paper-accounts/{paper_id}/control", json={"action": "start"}).status_code == 200
    stepped = finish(client, client.post(f"/api/v1/paper-accounts/{paper_id}/step", json={"bars": 120}))
    assert stepped["status"] == "complete", stepped
    paper_done = finish(
        client, client.post(route, json={"paper_id": paper_id, "benchmark_weights": {"SPY": 1}, "risk_free_rate": 0.03})
    )
    assert paper_done["status"] == "complete", paper_done
    paper_result = paper_done["result"]
    assert_json_safe(paper_result)
    assert paper_result["provenance"]["source_kind"] == "paper" and paper_result["provenance"]["observations"] == 120
    assert paper_result["pnl_decomposition"]["reconciled"] is True
    assert paper_result["brinson_fachler"]["benchmark_kind"] == "custom"

    assert client.post(route, json={"backtest_id": backtest_id, "paper_id": paper_id}).status_code == 422
    assert client.post(route, json={}).status_code == 422
    missing = finish(client, client.post(route, json={"paper_id": "nope"}))
    assert missing["status"] == "failed"

    store.team_user("bob", "bob-password")
    bob = TestClient(client.app)
    login(bob, "bob", "bob-password")
    for body in ({"backtest_id": backtest_id}, {"paper_id": paper_id}):
        stolen = finish(bob, bob.post(route, json=body))
        assert stolen["status"] == "failed" and "report_id" not in (stolen["result"] or {})
    assert bob.get("/api/v1/backtests/" + backtest_id).status_code == 404
    assert store.list("report", "bob") == []
    anonymous = TestClient(client.app)
    assert anonymous.post(route, json={"backtest_id": backtest_id}).status_code == 401


def test_attribution_imports_no_plaid_or_broker_sdk():
    code = (
        "import sys, quantara.attribution\n"
        "bad = [m for m in sys.modules if m == 'quantara.plaid' or m.split('.')[0] in "
        "('plaid', 'alpaca', 'alpaca_trade_api', 'ib_insync', 'statsmodels')]\n"
        "assert not bad, bad\n"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr
    source = (BACKEND / "quantara" / "attribution.py").read_text(encoding="utf-8").lower()
    for name in ("plaid", "alpaca", "ib_insync", "statsmodels"):
        assert name not in source
