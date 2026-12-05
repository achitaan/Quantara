"""M4: standalone, kill-gated offline Kronos bake-off spike (scripts/eval_kronos_bakeoff.py)."""

from hashlib import sha256
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "eval_kronos_bakeoff.py"


def _load():
    spec = importlib.util.spec_from_file_location("eval_kronos_bakeoff", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bakeoff = _load()
PIN = "a" * 64


def passing_report(**overrides):
    """A minimal report in the shape ``run_bakeoff`` produces, passing all five checks."""
    report = {
        "leakage_guard": {"evaluated_start": "2024-07-01T13:30:00+00:00"},
        "resources": {"seconds_per_symbol_rebalance": 0.8},
        "target": {"sharpe": 1.40, "top_5_day_profit_share": 0.35},
        "best_baseline": {"name": "momentum_12_1", "sharpe": 1.10},
        "paired_vs_best_baseline": {
            "status": "ok",
            "diff_sharpe": 0.30,
            "ci_95": [0.05, 0.60],
        },
        "provenance": {
            "checkpoint_sha256": PIN,
            "tokenizer_sha256": "b" * 64,
            "seed": 42,
            "pins_checked": ["checkpoint", "tokenizer"],
        },
        "forecast_quality": {
            "calibration": {"status": "ok", "under_calibrated": False}
        },
    }
    for path, value in overrides.items():
        section, key = path.split(".")
        report[section] = {**report[section], key: value}
    return report


# --------------------------------------------------------------------------- leakage guard


def test_leakage_guard_refuses_pretraining_window():
    with pytest.raises(ValueError, match="2024-07-01"):
        bakeoff.validate_eval_window("2024-06-30")
    with pytest.raises(ValueError):
        bakeoff.validate_eval_window("2023-01-03")
    with pytest.raises(ValueError):
        bakeoff.validate_eval_window(None)
    stamp = bakeoff.validate_eval_window("2024-07-01")
    assert stamp.date().isoformat() == "2024-07-01" and str(stamp.tz) == "UTC"
    assert bakeoff.validate_eval_window("2025-03-03T14:30:00+00:00").year == 2025


def test_run_bakeoff_refuses_pre_cutoff_start_before_running_anything():
    class Exploding:
        name = "never-called"

        def forecast(self, *_):
            raise AssertionError("forecaster must not run on a leaky window")

        def provenance(self):
            return {}

    with pytest.raises(ValueError, match="pretrained"):
        bakeoff.run_bakeoff(None, Exploding(), eval_start="2024-06-28")


# --------------------------------------------------------------------------- provenance


def test_sha256_pinning_matches_and_mismatch_raises(tmp_path):
    checkpoint = tmp_path / "model.safetensors"
    checkpoint.write_bytes(b"kronos weights")
    tokenizer = tmp_path / "tokenizer"
    tokenizer.mkdir()
    (tokenizer / "config.json").write_text('{"vocab": 1024}', encoding="utf-8")
    (tokenizer / "model.safetensors").write_bytes(b"tokenizer weights")
    want = sha256(b"kronos weights").hexdigest()

    pins = bakeoff.verify_artifact_pins(checkpoint, tokenizer, {"checkpoint": want})
    assert pins["checkpoint_sha256"] == want
    assert pins["pins_checked"] == ["checkpoint"]
    assert pins["tokenizer"]["kind"] == "directory_manifest"
    assert pins["tokenizer"]["files"] == 2

    # The directory manifest is stable and ignores hidden download metadata.
    (tokenizer / ".cache").mkdir()
    (tokenizer / ".cache" / "lock").write_text("volatile", encoding="utf-8")
    again = bakeoff.verify_artifact_pins(
        checkpoint, tokenizer, {"checkpoint": want.upper(), "tokenizer": pins["tokenizer_sha256"]}
    )
    assert again["tokenizer_sha256"] == pins["tokenizer_sha256"]

    with pytest.raises(ValueError, match="checkpoint SHA-256 mismatch"):
        bakeoff.verify_artifact_pins(checkpoint, tokenizer, {"checkpoint": "0" * 64})
    with pytest.raises(ValueError, match="tokenizer SHA-256 mismatch"):
        bakeoff.verify_artifact_pins(checkpoint, tokenizer, {"tokenizer": "f" * 64})
    with pytest.raises(FileNotFoundError):
        bakeoff.verify_artifact_pins(tmp_path / "missing", tokenizer)


def test_kronos_adapter_fails_with_actionable_setup_message(tmp_path, capsys):
    with pytest.raises(bakeoff.KronosSetupError, match="git clone"):
        bakeoff.KronosLocalAdapter(tmp_path / "no-kronos", tmp_path, tmp_path)
    repo = tmp_path / "Kronos"
    (repo / "model").mkdir(parents=True)
    (repo / "model" / "__init__.py").write_text("", encoding="utf-8")
    with pytest.raises(bakeoff.KronosSetupError, match="huggingface-cli download"):
        bakeoff.KronosLocalAdapter(repo, tmp_path / "absent", tmp_path / "absent")
    code = bakeoff.main(["--mode", "kronos", "--kronos-repo", str(tmp_path / "nowhere")])
    assert code == 2
    assert "Kronos setup failed" in capsys.readouterr().err


# --------------------------------------------------------------------------- signals


def test_forecasts_to_weights_is_long_only_cash_allowed_and_causal():
    predicted = {"AAA": 0.03, "BBB": -0.01, "CCC": 0.01, "DDD": float("nan")}
    weights = bakeoff.forecasts_to_weights(predicted, top_k=2)
    assert weights == {"AAA": 0.5, "BBB": 0.0, "CCC": 0.5, "DDD": 0.0}
    # The absolute filter leaves a negative top-k slot in cash.
    cash = bakeoff.forecasts_to_weights({"AAA": 0.02, "BBB": -0.01}, top_k=2)
    assert cash == {"AAA": 0.5, "BBB": 0.0} and sum(cash.values()) < 1
    no_filter = bakeoff.forecasts_to_weights(
        {"AAA": 0.02, "BBB": -0.01}, top_k=2, absolute_filter=False
    )
    assert no_filter == {"AAA": 0.5, "BBB": 0.5}
    assert all(w >= 0 for w in weights.values()) and sum(weights.values()) <= 1 + 1e-12

    t0, t1 = pd.Timestamp("2024-07-01T13:30Z"), pd.Timestamp("2024-07-02T13:30Z")
    bakeoff.forecasts_to_weights(
        predicted, 2, available_at=t0, decision_at=t0, execution_at=t1
    )
    with pytest.raises(ValueError, match="look-ahead"):
        bakeoff.forecasts_to_weights(predicted, 2, available_at=t1, decision_at=t0)
    with pytest.raises(ValueError, match="after the decision bar"):
        bakeoff.forecasts_to_weights(predicted, 2, decision_at=t1, execution_at=t1)


def test_synthetic_forecaster_is_deterministic_and_order_independent():
    rng = np.random.default_rng(0)
    index = pd.date_range("2024-06-01", periods=40, freq="D", tz="UTC")
    context = {
        s: pd.DataFrame({"close": 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 40)))}, index=index)
        for s in ("AAA", "BBB", "CCC")
    }
    a = bakeoff.SyntheticForecastAdapter(seed=7)
    first = a.forecast(context, index[-1], 5, 0.9)
    a.forecast(context, index[-2], 5, 0.9)
    assert bakeoff.SyntheticForecastAdapter(seed=7).forecast(context, index[-1], 5, 0.9) == first
    assert first != bakeoff.SyntheticForecastAdapter(seed=8).forecast(context, index[-1], 5, 0.9)
    assert all(f["lower"] < f["predicted_return"] < f["upper"] for f in first.values())
    assert isinstance(a, bakeoff.Forecaster)


# --------------------------------------------------------------------------- calibration


def test_calibration_oracle_flags_58_percent_coverage_of_a_90_percent_band():
    rng = np.random.default_rng(375)
    n = 100
    realized = rng.normal(0.0, 0.02, n)
    lower = realized - 0.001
    upper = realized + 0.001
    # Move 42 of 100 outcomes outside their narrow band: 58% empirical coverage.
    outside = rng.choice(n, size=42, replace=False)
    realized[outside[:21]] = upper[outside[:21]] + 0.01
    realized[outside[21:]] = lower[outside[21:]] - 0.01
    result = bakeoff.evaluate_calibration(realized, lower, upper, nominal_coverage=0.90)
    assert result["status"] == "ok" and result["observations"] == n
    assert result["empirical_coverage"] == pytest.approx(0.58)
    assert result["calibration_ratio"] == pytest.approx(0.90 / 0.58)
    assert result["under_calibrated"] is True
    assert result["do_not_use_spread_as_risk"] is True

    calibrated = bakeoff.evaluate_calibration(
        [0.0] * 9 + [1.0], [-1.0] * 10, [0.5] * 10, nominal_coverage=0.90
    )
    assert calibrated["empirical_coverage"] == pytest.approx(0.9)
    assert calibrated["under_calibrated"] is False
    # Exactly ten points short is tolerated; anything worse is flagged.
    edge = bakeoff.evaluate_calibration([0.0] * 8 + [2.0] * 2, [-1.0] * 10, [1.0] * 10)
    assert edge["empirical_coverage"] == pytest.approx(0.8)
    assert edge["under_calibrated"] is False


def test_newey_west_tstat_matches_plain_t_without_lags():
    x = np.array([0.1, 0.3, -0.2, 0.4, 0.0, 0.2])
    t, se = bakeoff.newey_west_tstat(x, 0)
    assert se == pytest.approx(math.sqrt(np.mean((x - x.mean()) ** 2) / len(x)))
    assert t == pytest.approx(x.mean() / se)
    assert bakeoff.newey_west_tstat([1.0, 1.0, 1.0], 1) == (None, None)


# --------------------------------------------------------------------------- kill gate


def test_kill_gate_promotes_only_when_all_five_checks_pass():
    gate = bakeoff.evaluate_kill_gate(passing_report())
    assert gate["verdict"] == "PROMOTE_TO_EXPERIMENTAL_ADAPTER"
    assert gate["checks"] == {name: True for name in bakeoff.GATE_CHECKS}
    assert gate["reasons"] == []
    assert gate["do_not_use_spread_as_risk"] is False


@pytest.mark.parametrize(
    ("overrides", "failed"),
    [
        ({"resources.seconds_per_symbol_rebalance": 2.01}, "cpu_latency_ok"),
        ({"resources.seconds_per_symbol_rebalance": None}, "cpu_latency_ok"),
        ({"target.top_5_day_profit_share": 0.70}, "not_lottery_ticket"),
        ({"target.top_5_day_profit_share": 0.95}, "not_lottery_ticket"),
        (
            {"paired_vs_best_baseline.ci_95": [-0.02, 0.60]},
            "beats_best_baseline_net",
        ),
        ({"target.sharpe": 1.19}, "beats_best_baseline_net"),
        (
            {"paired_vs_best_baseline.status": "insufficient_sample"},
            "beats_best_baseline_net",
        ),
        ({"leakage_guard.evaluated_start": "2024-06-28T13:30:00+00:00"}, "post_cutoff_clean"),
        ({"provenance.checkpoint_sha256": None}, "provenance_pinned"),
        ({"provenance.tokenizer_sha256": "not-a-hash"}, "provenance_pinned"),
        ({"provenance.seed": None}, "provenance_pinned"),
        ({"provenance.pins_checked": []}, "provenance_pinned"),
        ({"provenance.pins_checked": ["checkpoint"]}, "provenance_pinned"),
    ],
)
def test_kill_gate_kills_when_any_single_check_fails(overrides, failed):
    gate = bakeoff.evaluate_kill_gate(passing_report(**overrides))
    assert gate["verdict"] == "KILL_ARCHIVE_ONLY"
    assert gate["checks"][failed] is False
    assert [k for k, v in gate["checks"].items() if not v] == [failed]
    assert any(reason.startswith(failed) for reason in gate["reasons"])


def test_kill_gate_kills_hashes_that_were_recorded_but_never_verified_against_pins():
    # Well-formed hashes alone are not provenance: a run without expected pins must be killed.
    report = passing_report(**{"provenance.pins_checked": []})
    gate = bakeoff.evaluate_kill_gate(report)
    assert gate["verdict"] == "KILL_ARCHIVE_ONLY"
    assert gate["checks"]["provenance_pinned"] is False
    reason = next(r for r in gate["reasons"] if r.startswith("provenance_pinned"))
    assert "not verified: checkpoint, tokenizer" in reason
    del report["provenance"]["pins_checked"]
    assert bakeoff.evaluate_kill_gate(report)["checks"]["provenance_pinned"] is False


def test_kill_gate_latency_boundary_and_thresholds():
    at_limit = passing_report(**{"resources.seconds_per_symbol_rebalance": 2.0})
    assert bakeoff.evaluate_kill_gate(at_limit)["checks"]["cpu_latency_ok"] is True
    # Lift of exactly 0.10 passes; a stricter lift requirement kills the same report.
    exact = passing_report(**{"target.sharpe": 1.20})
    assert bakeoff.evaluate_kill_gate(exact)["verdict"] == "PROMOTE_TO_EXPERIMENTAL_ADAPTER"
    assert (
        bakeoff.evaluate_kill_gate(exact, min_net_sharpe_lift=0.5)["verdict"]
        == "KILL_ARCHIVE_ONLY"
    )


def test_under_calibrated_bands_warn_without_silently_trusting_the_spread():
    report = passing_report(
        **{"forecast_quality.calibration": {"status": "ok", "under_calibrated": True}}
    )
    gate = bakeoff.evaluate_kill_gate(report)
    assert gate["do_not_use_spread_as_risk"] is True
    assert gate["warnings"]
    # A warning, not a silent pass or an extra hidden check.
    assert gate["verdict"] == "PROMOTE_TO_EXPERIMENTAL_ADAPTER"


# --------------------------------------------------------------------------- end to end


def test_dry_run_bakeoff_end_to_end_without_torch_or_plaid(tmp_path):
    argv = [
        "--mode", "dry-run",
        "--synthetic-start", "2023-05-01",
        "--synthetic-end", "2025-02-28",
        "--eval-start", "2024-07-01",
        "--bootstrap-resamples", "200",
        "--output-dir", str(tmp_path),
    ]
    code = (
        "import json, runpy, sys\n"
        f"mod = runpy.run_path({str(SCRIPT)!r}, run_name='bakeoff_e2e')\n"
        f"status = mod['main']({argv!r})\n"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('torch', 'kronos')"
        " or m.startswith('quantara.plaid'))\n"
        "print('E2E=' + json.dumps({'status': status, 'forbidden': bad}))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr
    line = next(x for x in done.stdout.splitlines() if x.startswith("E2E="))
    outcome = json.loads(line[4:])
    assert outcome == {"status": 0, "forbidden": []}

    report_path = tmp_path / "kronos_bakeoff_dry_run.json"
    text = report_path.read_text(encoding="utf-8")
    report = json.loads(text)  # strict JSON: allow_nan=False on write
    assert "NaN" not in text and "Infinity" not in text
    assert (tmp_path / "kronos_bakeoff_dry_run.md").read_text(encoding="utf-8").startswith(
        "# Kronos bake-off (dry-run)"
    )

    # Leakage guard and causality.
    guard = report["leakage_guard"]
    assert guard["evaluated_start"] >= "2024-07-01" and guard["post_cutoff_clean"] is True
    audit = report["causality_audit"]
    assert audit["violations"] == 0 and audit["decisions"] > 10
    assert audit["first_fill_at"] > audit["first_decision_at"] >= "2024-07-01"

    # Costed baseline comparison on the same engine and costs.
    assert set(report["baselines"]) | {s["name"] for s in report["skipped_baselines"]} == set(
        bakeoff.LOCKED_BASELINES
    )
    assert set(report["baselines"]) == set(bakeoff.LOCKED_BASELINES)
    assert report["costs"]["engine"] == "quantara.simulation.run"
    assert report["costs"]["slippage_bps"] > 0 and report["costs"]["spread_bps"] > 0
    best = report["best_baseline"]
    assert best["sharpe"] == max(b["sharpe"] for b in report["baselines"].values())
    assert report["net_sharpe_lift"] == pytest.approx(report["target"]["sharpe"] - best["sharpe"])
    assert report["paired_vs_best_baseline"]["against"] == best["name"]
    for key in (
        "sharpe",
        "sharpe_se",
        "annualized_turnover",
        "top_5_day_profit_share",
        "total_traded_notional",
    ):
        assert key in report["target"]
    assert report["target"]["total_traded_notional"] > 0
    assert report["forecast_quality"]["ic"]["status"] == "ok"
    assert report["forecast_quality"]["calibration"]["status"] == "ok"
    resources = report["resources"]
    assert 0 < resources["seconds_per_symbol_rebalance"] < 2.0
    assert resources["peak_rss_mb"] is None or resources["peak_rss_mb"] > 0

    # A synthetic dry run is never promoted: it has no pinned checkpoint or tokenizer.
    gate = report["kill_gate"]
    assert gate["verdict"] == "KILL_ARCHIVE_ONLY"
    assert gate["checks"]["provenance_pinned"] is False
    assert gate["checks"]["post_cutoff_clean"] is True
    assert report["provenance"]["seed"] == 42
    assert len(report["provenance"]["dataset_version"]) == 64
