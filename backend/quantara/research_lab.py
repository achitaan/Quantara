"""Paper-only research lab: experiment journal, frozen holdouts and point-in-time audits.

Every figure comes from the shared costed engine (``simulation.run``) through the read-only
evaluation in ``bot_eval``; this module only isolates data, counts trials, journals results and
explains them. It never places orders or talks to a broker.

Grounding:

* Deflated Sharpe ratio over all cumulative trials: Bailey and Lopez de Prado (2014),
  JPM 40(5), doi:10.3905/jpm.2014.40.5.094.
* CSCV probability of backtest overfitting: Bailey, Borwein, Lopez de Prado and Zhu (2017),
  JCF 20(4), doi:10.21314/JCF.2016.322.
* Purged and embargoed splits: Lopez de Prado (2018), Advances in Financial Machine Learning,
  chapters 7 and 12.
* Dependence-aware Sharpe comparison: Ledoit and Wolf (2008), JEF 15(5),
  doi:10.1016/j.jempfin.2008.03.002; Politis and Romano (1994), JASA 89(428).
* Multiple-testing discipline (t > 3.0): Harvey, Liu and Zhu (2016), RFS 29(1),
  doi:10.1093/rfs/hhv059.
"""

from copy import deepcopy
from hashlib import sha256
import json
import math
import re
from uuid import uuid4

import pandas as pd

from . import bot_eval, market, risk_gate, simulation
from .analytics import TRADING_DAYS
from .db import now
from .schemas import Backtest, BotEvalRequest, Dataset, Strategy
from .serialization import clean

MIN_DEV_SESSIONS = 20
MIN_HOLDOUT_SESSIONS = 10
DEFAULT_COST_SWEEP_BPS = (0.0, 5.0, 15.0)
PROMISING_DSR = 0.90
MAX_PBO = 0.50
FRAGILE_TOP5_SHARE = 0.70
HLZ_T_HURDLE = 3.0
JUMP_RATIO = 1.5

FIXTURE_WARNING = (
    "Synthetic research fixture — results are hypothetical sanity checks, not real market evidence."
)
RECONSTRUCTED_WARNING = (
    "Yahoo history reconstructed into historical share units: the provider back-adjusts for splits "
    "and Quantara multiplies them back out, so prices approximate but are not a contemporaneous "
    "exchange feed; the provider also lists only symbols that still trade today (survivorship bias)."
)
SURVIVORSHIP_DISCLOSURE = (
    "Survivorship: this dataset is a fixed single universe of the symbols it contains. Historical "
    "ETFs and equities that were delisted, merged or renamed are not included unless they were "
    "explicitly provided, so results can be biased upwards relative to an investable universe "
    "chosen at the time."
)
AUDIT_ASSUMPTIONS = [
    "A bar is known only at its own timestamp (the session open for daily bars, scored at its close); orders fill no earlier than a later bar.",
    "Corporate actions take effect on their recorded date (normally the ex-date) and never earlier.",
    "News is usable only from its recorded available_at, never from its publication timestamp.",
]
AUDIT_LIMITATIONS = [
    "The audit checks the recorded data for internal consistency; it cannot verify the provider's history against an independent archive.",
    "How the universe itself was chosen (which symbols, and when) cannot be checked from the bars.",
    "Price data only: fundamentals restatements and index-membership changes are not audited.",
]
EXPERIMENT_ASSUMPTIONS = [
    "Development runs see only bars, corporate actions and news at or before the holdout's dev_cutoff; later data is removed from memory before any simulation.",
    "A holdout evaluation scores only bars on or after holdout_start; earlier bars serve as causal warm-up history only.",
    "The cumulative trial count covers every saved backtest, every bot evaluation report and every journaled experiment of this account; it is a lower bound on research degrees of freedom.",
    "Cost-sensitivity levels are one-way costs in bps of traded notional (slippage plus half-spread), with commission unchanged; sweep runs are robustness checks, not selection trials.",
]


# ----------------------------------------------------------------------------- helpers


def _payload(store, kind, identifier, owner):
    return {k: v for k, v in store.get(kind, identifier, owner).items() if k != "id"}


def load_dataset(store, owner, identifier):
    """Owner-scoped dataset (KeyError when it belongs to someone else)."""
    return Dataset.model_validate(_payload(store, "dataset", identifier, owner))


def load_strategy(store, owner, identifier):
    return Strategy.model_validate(_payload(store, "strategy", identifier, owner))


def _aware(value):
    """A timezone-aware UTC timestamp, or None when missing, unparseable or naive."""
    if value is None or value == "":
        return None
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(stamp) or stamp.tzinfo is None:
        return None
    return stamp.tz_convert("UTC")


def _at(value):
    stamp = _aware(value)
    if stamp is None:
        raise ValueError(f"Expected a timezone-aware timestamp, got {value!r}")
    return stamp.to_pydatetime()


def _news_dict(item):
    return item if isinstance(item, dict) else item.model_dump(mode="json")


def slice_through(dataset, cutoff):
    """The dataset as it was known at ``cutoff``: later bars and actions do not exist in it."""
    return dataset.model_copy(
        update={
            "bars": [b for b in dataset.bars if b.timestamp <= cutoff],
            "actions": [a for a in dataset.actions if a.timestamp <= cutoff],
        }
    )


def news_through(news, cutoff):
    """News provably available at ``cutoff``; items without a usable available_at are dropped."""
    kept = []
    for item in news:
        available = _aware(_news_dict(item).get("available_at"))
        if available is not None and available <= cutoff:
            kept.append(item)
    return kept


def _fmt(value, digits=2, pct=False):
    if value is None:
        return "n/a"
    return f"{value:.{digits}%}" if pct else f"{value:.{digits}f}"


# ----------------------------------------------------------------------------- PIT audit


def pit_audit(dataset, news=()):
    """Point-in-time audit of a dataset (and the news a strategy could read). Read-only."""
    warnings, issues = [], []

    def issue(code, severity, detail):
        issues.append({"code": code, "severity": severity, "detail": detail})

    bars = list(dataset.bars)
    keys = [(b.timestamp, b.symbol) for b in bars]
    symbols = sorted({b.symbol for b in bars})
    stamps = sorted({b.timestamp for b in bars})
    sessions = sorted({b.timestamp.date() for b in bars})
    source = dataset.source

    if dataset.fixture:
        warnings.append(FIXTURE_WARNING)
    if re.search(r"(?<!un)adjusted", source.lower()):
        issue(
            "adjusted_prices",
            "leakage",
            f"Source '{source}' is adjusted: back-adjusted prices are rescaled with corporate "
            "actions that happened after each bar, so past bars embed future information. "
            "Import raw bars with explicit split and dividend events instead.",
        )
    if source.lower().startswith("yahoo:reconstructed-raw"):
        warnings.append(RECONSTRUCTED_WARNING)

    # Ordering, duplicates and OHLC sanity (the schema enforces these; re-checked defensively).
    out_of_order = sum(1 for a, b in zip(keys, keys[1:]) if a > b)
    if out_of_order:
        issue("bar_order", "error", f"{out_of_order} bar(s) are out of timestamp order.")
    duplicates = len(keys) - len(set(keys))
    if duplicates:
        issue("duplicate_bars", "error", f"{duplicates} duplicate symbol/timestamp bar(s).")
    bad_ohlc = sum(
        1
        for b in bars
        if not (0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high)
        or b.volume < 0
    )
    if bad_ohlc:
        issue("ohlc", "error", f"{bad_ohlc} bar(s) violate low <= open, close <= high.")
    zero_volume = sum(1 for b in bars if b.volume == 0)
    if zero_volume:
        warnings.append(
            f"{zero_volume} bar(s) report zero volume; the participation cap blocks fills on them."
        )
    try:
        market.validate_sessions(dataset)
    except ValueError as exc:
        issue("calendar", "error", f"Exchange-calendar check failed: {exc}")

    # Missing-symbol gaps: every symbol should have a bar wherever any symbol has one.
    present = {}
    for ts, symbol in keys:
        present.setdefault(ts, set()).add(symbol)
    gaps = {
        s: n
        for s in symbols
        if (n := sum(1 for ts in stamps if s not in present[ts]))
    }
    if gaps:
        listed = ", ".join(f"{s} ({n})" for s, n in sorted(gaps.items()))
        issue(
            "missing_symbol_bars",
            "error",
            f"Symbols are missing bars on sessions where others traded: {listed}.",
        )

    # Large moves with no recorded split usually mean an unrecorded corporate action.
    splits = [(a.symbol, a.timestamp) for a in dataset.actions if a.type == "split"]
    by_symbol = {}
    for b in bars:
        by_symbol.setdefault(b.symbol, []).append(b)
    jumps = []
    for symbol, rows in by_symbol.items():
        for prev, cur in zip(rows, rows[1:]):
            ratio = cur.close / prev.close
            if (ratio > JUMP_RATIO or ratio < 1 / JUMP_RATIO) and not any(
                s == symbol and prev.timestamp < at <= cur.timestamp for s, at in splits
            ):
                jumps.append(f"{symbol} {cur.timestamp.date().isoformat()}")
    if jumps:
        warnings.append(
            f"{len(jumps)} close-to-close move(s) beyond a factor of {JUMP_RATIO} with no recorded "
            f"split (first: {jumps[0]}); check for unrecorded corporate actions or bad ticks."
        )

    # Corporate-action timestamps against the bar range.
    if stamps:
        first, last = stamps[0], stamps[-1]
        bar_keys = set(keys)
        after = [a for a in dataset.actions if a.timestamp > last]
        before = [a for a in dataset.actions if a.timestamp < first]
        misaligned = [
            a
            for a in dataset.actions
            if first <= a.timestamp <= last and (a.timestamp, a.symbol) not in bar_keys
        ]
        if after:
            issue(
                "actions_after_last_bar",
                "leakage",
                f"{len(after)} corporate action(s) are dated after the last bar ({last.isoformat()}): "
                "the dataset records events that had not happened by its end. They are knowledge "
                "from the future and must be removed before research.",
            )
        if before:
            warnings.append(
                f"{len(before)} corporate action(s) are dated before the first bar and fall outside "
                "the dataset span."
            )
        if misaligned:
            warnings.append(
                f"{len(misaligned)} corporate action(s) do not fall on a bar of their symbol; they "
                "take effect at that symbol's next bar."
            )

    # News availability: a strategy may read an item only from its recorded available_at.
    universe = set(symbols)
    missing, early, unaligned = [], [], []
    checked = 0
    for raw in news:
        item = _news_dict(raw)
        item_symbols = item.get("symbols") or []
        if item_symbols and not universe.intersection(item_symbols):
            continue
        checked += 1
        ident = str(item.get("external_id") or item.get("id") or f"#{checked}")
        available = item.get("available_at")
        if available is None or available == "":
            missing.append(ident)
            continue
        at = _aware(available)
        if at is None:
            unaligned.append(ident)
            continue
        published = _aware(item.get("timestamp"))
        if published is not None and at < published:
            early.append(ident)
    for code, found, text in (
        ("news_missing_available_at", missing, "have no available_at, so when they became known cannot be proven"),
        ("news_available_before_publication", early, "claim availability before their own publication timestamp"),
        ("news_unaligned_available_at", unaligned, "have an unparseable or timezone-naive available_at"),
    ):
        if found:
            issue(code, "leakage", f"{len(found)} news item(s) {text} (first: {found[0]}).")

    if any(i["severity"] == "leakage" for i in issues):
        status = "leakage_detected"
    elif issues or warnings:
        status = "warnings"
    else:
        status = "ok"
    return clean(
        {
            "status": status,
            "dataset_version": market.version(dataset),
            "fixture": dataset.fixture,
            "source": source,
            "interval": dataset.interval,
            "first_bar": stamps[0].isoformat() if stamps else None,
            "last_bar": stamps[-1].isoformat() if stamps else None,
            "sessions": len(sessions),
            "symbols": symbols,
            "bars_count": len(bars),
            "actions_count": len(dataset.actions),
            "news_checked": checked,
            "warnings": warnings,
            "issues": issues,
            "survivorship_disclosure": SURVIVORSHIP_DISCLOSURE,
            "assumptions": AUDIT_ASSUMPTIONS,
            "limitations": AUDIT_LIMITATIONS,
        }
    )


# ----------------------------------------------------------------------------- frozen holdout


def holdout_windows(dataset, holdout_start, purge_bars, embargo_bars):
    """Development window, purge/embargo buffer and frozen holdout, in whole sessions."""
    stamps = sorted({b.timestamp for b in dataset.bars})
    holdout_days = sorted({ts.date() for ts in stamps if ts >= holdout_start})
    dev_days = sorted({ts.date() for ts in stamps if ts < holdout_start} - set(holdout_days))
    gap = int(purge_bars) + int(embargo_bars)
    if len(holdout_days) < MIN_HOLDOUT_SESSIONS:
        raise ValueError(
            f"A frozen holdout needs at least {MIN_HOLDOUT_SESSIONS} sessions on or after "
            f"holdout_start; the dataset has {len(holdout_days)}."
        )
    if len(dev_days) - gap < MIN_DEV_SESSIONS:
        raise ValueError(
            f"The development window needs at least {MIN_DEV_SESSIONS} sessions before "
            f"holdout_start after the {gap}-session purge and embargo buffer; the dataset has "
            f"{len(dev_days)} sessions before holdout_start."
        )
    last_dev_day = dev_days[len(dev_days) - gap - 1]
    return {
        "dev_cutoff": max(ts for ts in stamps if ts.date() == last_dev_day),
        "holdout_first_bar": min(ts for ts in stamps if ts >= holdout_start),
        "dataset_end": stamps[-1],
        "dev_sessions": len(dev_days) - gap,
        "buffer_sessions": gap,
        "holdout_sessions": len(holdout_days),
    }


def create_holdout(store, owner, req):
    """Seal the tail of a dataset; development experiments can never load it afterwards."""
    dataset = load_dataset(store, owner, req.dataset_id)
    market.validate_sessions(dataset)
    windows = holdout_windows(dataset, req.holdout_start, req.purge_bars, req.embargo_bars)
    dev = slice_through(dataset, windows["dev_cutoff"])
    return store.create(
        "holdout",
        owner,
        {
            "name": req.name,
            "dataset_id": req.dataset_id,
            "dataset_version": market.version(dataset),
            "dev_slice_version": market.version(dev),
            "holdout_start": req.holdout_start.isoformat(),
            "holdout_first_bar": windows["holdout_first_bar"].isoformat(),
            "dataset_end": windows["dataset_end"].isoformat(),
            "dev_cutoff": windows["dev_cutoff"].isoformat(),
            "dev_sessions": windows["dev_sessions"],
            "buffer_sessions": windows["buffer_sessions"],
            "holdout_sessions": windows["holdout_sessions"],
            "purge_bars": req.purge_bars,
            "embargo_bars": req.embargo_bars,
            "status": "sealed",
            "snooped": False,
            "unseal_count": 0,
            "evaluations": [],
            "contaminations": [],
            "notes": req.notes,
            "policy": (
                "Development experiments see only bars at or before dev_cutoff. The holdout is "
                "evaluated once, with confirm_unseal, by one fixed strategy; any further look "
                "is recorded as snooping."
            ),
            "created_at": now(),
        },
    )


def _claim_holdout(store, owner, holdout_id, req, experiment_id, dataset_version):
    """Atomically reserve one unseal of the holdout before any holdout bar is scored."""
    with store.edit("holdout", holdout_id, owner) as saved:
        evaluations = deepcopy(saved.get("evaluations") or [])
        if any(e.get("experiment_id") == experiment_id for e in evaluations):
            return bool(saved.get("snooped"))  # a retry of the run that already holds the claim
        if saved.get("dataset_version") != dataset_version:
            raise ValueError(
                "The dataset changed since the holdout was sealed (dataset_version mismatch); "
                "refusing to evaluate a mutated holdout"
            )
        count = int(saved.get("unseal_count", 0))
        if count >= 1 and not req.allow_repeek:
            raise ValueError(
                "Frozen holdout already unsealed; pass allow_repeek=True to acknowledge holdout snooping"
            )
        count += 1
        snooped = count > 1 or bool(saved.get("snooped"))
        evaluations.append(
            {
                "experiment_id": experiment_id,
                "strategy_id": req.strategy_id,
                "claimed_at": now(),
                "status": "running",
                "allow_repeek": req.allow_repeek,
            }
        )
        saved.update(
            status="unsealed",
            unseal_count=count,
            snooped=snooped,
            evaluations=evaluations,
            unsealed_at=saved.get("unsealed_at") or now(),
        )
    return snooped


def _finish_holdout(store, owner, holdout_id, experiment_id, target, verdict):
    with store.edit("holdout", holdout_id, owner) as saved:
        evaluations = deepcopy(saved.get("evaluations") or [])
        for entry in evaluations:
            if entry.get("experiment_id") == experiment_id:
                entry.update(
                    status="complete",
                    evaluated_at=now(),
                    net_sharpe=target.get("sharpe"),
                    total_return=target.get("total_return"),
                    verdict=verdict,
                )
        saved["evaluations"] = clean(evaluations)


def _mark_contaminated(store, owner, holdouts, experiment_id):
    for holdout in holdouts:
        with store.edit("holdout", holdout["id"], owner) as saved:
            saved["contaminations"] = deepcopy(saved.get("contaminations") or []) + [
                {
                    "experiment_id": experiment_id,
                    "at": now(),
                    "reason": "A full-sample experiment read and reported this holdout's bars",
                }
            ]
            saved["snooped"] = True


# ----------------------------------------------------------------------------- trial count


def count_prior_trials(store, owner):
    """Every configuration this account has ever scored: backtests, bot_eval reports, experiments."""
    backtests = len(store.list("backtest", owner))
    experiments = sum(
        max(1, int(e.get("current_eval_trials", 1) or 1))
        for e in store.list("experiment", owner)
    )
    reports = sum(
        max(
            1,
            int(
                ((r.get("result") or {}).get("overfitting") or {}).get(
                    "current_eval_trials", 1
                )
                or 1
            ),
        )
        for r in store.list("report", owner)
        if r.get("name") == "bot_eval"
    )
    return backtests + experiments + reports


# ----------------------------------------------------------------------------- experiments


def cost_sensitivity(dataset, strategy, req, levels, start=None, news=(), policy=None,
                     progress=lambda *_: None):
    """The target strategy re-run at several one-way cost levels through the same engine."""
    levels = sorted({float(x) for x in levels})
    rows = []
    for i, bps in enumerate(levels):
        config = Backtest(
            dataset_id=req.dataset_id,
            strategy_id=req.strategy_id,
            capital=req.capital,
            commission=req.commission,
            slippage_bps=bps,
            spread_bps=0,
            participation=req.participation,
            benchmark=req.benchmark,
            start=start,
            evaluation="full",
            risk_policy=req.risk_policy,
            cash_yield=req.cash_yield,
            impact_model=req.impact_model,
        )
        metrics = bot_eval._metrics(
            simulation.run(dataset, strategy, config, news=news, policy=policy)
        )
        rows.append(
            {
                "one_way_cost_bps": bps,
                **{
                    key: metrics.get(key)
                    for key in (
                        "total_return",
                        "annualized_return",
                        "cagr",
                        "sharpe",
                        "max_drawdown",
                        "annualized_turnover",
                        "trade_count",
                    )
                },
            }
        )
        progress((i + 1) / max(1, len(levels)), f"Cost sensitivity at {bps:g} bps")
    returns = [r["total_return"] for r in rows]
    return clean(
        {
            "levels_bps": levels,
            "rows": rows,
            "monotonic_decay": all(a >= b - 1e-12 for a, b in zip(returns, returns[1:])),
            "sharpe_nonpositive_from_bps": next(
                (r["one_way_cost_bps"] for r in rows if r["sharpe"] is None or r["sharpe"] <= 0),
                None,
            ),
            "configured_one_way_cost_bps": req.slippage_bps + req.spread_bps / 2,
            "cost_model": "One-way cost = slippage plus half-spread in bps of traded notional; commission unchanged.",
        }
    )


def _t_stat(target):
    sharpe, obs = target.get("sharpe"), target.get("observations") or 0
    if sharpe is None or obs < 2:
        return None
    return float(sharpe * math.sqrt(obs / TRADING_DAYS))


def decide(evaluation, audit, snooped, fixture):
    """``(verdict, reasons, criteria)`` against fixed statistical bars."""
    target = evaluation["target"]
    over = evaluation["overfitting"]
    sharpe = target.get("sharpe")
    share = target.get("top_5_day_profit_share")
    dsr = (over.get("deflated_sharpe") or {}).get("dsr")
    pbo = (over.get("pbo") or {}).get("pbo")
    paired = (evaluation.get("paired_comparisons") or {}).get("equal_weight") or {}
    t_stat = _t_stat(target)
    criteria = {
        "net_sharpe": sharpe,
        "top_5_day_profit_share": share,
        "pit_status": audit["status"],
        "beats_equal_weight_95pct": paired.get("beats_baseline_95pct"),
        "dsr": dsr,
        "dsr_bar": PROMISING_DSR,
        "trial_count_used": over.get("trial_count_used"),
        "pbo": pbo,
        "pbo_bar": MAX_PBO,
        "snooped": snooped,
        "fixture": fixture,
        "t_stat": t_stat,
        "hlz_t_hurdle": HLZ_T_HURDLE,
        "clears_hlz_hurdle": None if t_stat is None else t_stat > HLZ_T_HURDLE,
    }
    rejected = []
    if sharpe is None or sharpe <= 0:
        rejected.append(f"The net-of-cost Sharpe ratio is not positive ({_fmt(sharpe)}).")
    if audit["status"] == "leakage_detected":
        rejected.append("The point-in-time audit found look-ahead leakage in the inputs.")
    if share is not None and share >= FRAGILE_TOP5_SHARE:
        rejected.append(
            f"The best 5 days made {share:.0%} of the profit (bar: below {FRAGILE_TOP5_SHARE:.0%}), "
            "which is luck on a few days rather than a steady edge."
        )
    if rejected:
        return "rejected", rejected, criteria
    missing = []
    if paired.get("status") != "ok":
        missing.append(
            "The comparison with costed equal weight was not possible: "
            f"{paired.get('reason') or 'no aligned baseline returns'}."
        )
    elif not paired.get("beats_baseline_95pct"):
        low, high = paired["ci_95"]
        missing.append(
            "It does not beat costed equal weight at 95% confidence (paired block-bootstrap "
            f"Sharpe-difference interval {_fmt(low)} to {_fmt(high)})."
        )
    if dsr is None:
        missing.append("The deflated Sharpe ratio could not be estimated (insufficient sample).")
    elif dsr < PROMISING_DSR:
        missing.append(
            f"The deflated Sharpe ratio is {dsr:.2f}, below {PROMISING_DSR:.2f}, after counting "
            f"{over.get('trial_count_used')} cumulative trials."
        )
    if pbo is not None and pbo >= MAX_PBO:
        missing.append(f"The probability of backtest overfitting is {pbo:.0%} (bar: below {MAX_PBO:.0%}).")
    if snooped:
        missing.append(
            "The frozen holdout was snooped (evaluated more than once or read by a full-sample "
            "run), so this is no longer an unbiased out-of-sample test."
        )
    if fixture:
        missing.append("Synthetic fixture data cannot provide market evidence.")
    if missing:
        return "inconclusive", missing, criteria
    reasons = [
        "It beats costed equal weight at 95% confidence on a dependence-aware paired bootstrap.",
        f"The deflated Sharpe ratio is {dsr:.2f} after counting {over.get('trial_count_used')} cumulative trials.",
        "The overfitting probability is "
        + (f"{pbo:.0%}." if pbo is not None else "not estimated (no parameter grid was searched)."),
    ]
    if t_stat is not None and t_stat <= HLZ_T_HURDLE:
        reasons.append(
            f"Caution: its t-statistic is {t_stat:.2f}, below the Harvey-Liu-Zhu hurdle of {HLZ_T_HURDLE:.1f}."
        )
    return "promising", reasons, criteria


def _summary(record):
    ev, target = record["evaluation"], record["evaluation"]["target"]
    over = ev["overfitting"]
    period = ev.get("period") or {}
    hypothesis = record["hypothesis"].strip()
    if hypothesis[-1:] not in (".", "!", "?"):
        hypothesis += "."
    parts = [f"Experiment \"{record['name']}\" tested: {hypothesis}"]
    mode = record["split_mode"]
    if mode == "dev":
        parts.append(
            f"This is a development run on bars up to {record['dev_cutoff'][:10]}; the frozen "
            f"holdout from {record['holdout_start'][:10]} and its purge/embargo buffer were not loaded."
        )
    elif mode == "holdout":
        parts.append(
            f"This is an evaluation of the frozen holdout from {record['holdout_start'][:10]}; "
            "earlier bars served only as warm-up history."
            + (" The holdout had already been looked at, so it is marked snooped." if record["snooped"] else "")
        )
    else:
        parts.append(
            "This is a full-sample run over every bar of the dataset, so nothing here is out of sample."
        )
    ci = target.get("sharpe_ci_95")
    parts.append(
        f"Net of simulated costs ({record['costs_one_way_bps']:g} bps one-way plus commission), from "
        f"{str(period.get('start', ''))[:10]} to {str(period.get('end', ''))[:10]} the strategy returned "
        f"{_fmt(target.get('total_return'), 1, True)} with a Sharpe ratio of {_fmt(target.get('sharpe'))}"
        + (f" (95% interval {_fmt(ci[0])} to {_fmt(ci[1])})" if ci else "")
        + f" and a maximum drawdown of {_fmt(target.get('max_drawdown'), 1, True)} over "
        f"{target.get('observations')} daily returns."
    )
    dsr = (over.get("deflated_sharpe") or {}).get("dsr")
    parts.append(
        f"Counting all {over.get('trial_count_used')} cumulative trials on this account (saved "
        "backtests, bot evaluations and journaled experiments), the deflated Sharpe ratio is "
        f"{_fmt(dsr)}."
    )
    pbo = over.get("pbo") or {}
    parts.append(
        f"The probability of backtest overfitting is {pbo['pbo']:.0%}."
        if pbo.get("pbo") is not None
        else f"The probability of backtest overfitting was not estimated: {pbo.get('reason')}"
    )
    t_stat = record["verdict_criteria"].get("t_stat")
    if t_stat is not None:
        parts.append(
            f"Its t-statistic is {t_stat:.2f} against the multiple-testing hurdle of {HLZ_T_HURDLE:.1f}."
        )
    sweep = record["cost_sensitivity"]
    if sweep.get("rows"):
        costs = ", ".join(
            f"{_fmt(r['total_return'], 1, True)} at {r['one_way_cost_bps']:g} bps"
            for r in sweep["rows"]
        )
        parts.append(f"Cost sensitivity of total return: {costs}.")
    if target.get("break_even_cost_bps") is not None:
        parts.append(f"The edge over cash disappears near {target['break_even_cost_bps']:.0f} bps one-way.")
    audit = record["pit_audit"]
    parts.append(
        f"Point-in-time audit: {audit['status'].replace('_', ' ')}"
        + (f" ({len(audit['warnings'])} warning(s), {len(audit['issues'])} issue(s))." if audit["status"] != "ok" else ".")
    )
    parts.append(f"Verdict: {record['verdict']}. " + " ".join(record["verdict_reasons"]))
    parts.append("This is simulated, paper-only research on one historical path, not investment advice.")
    return " ".join(parts)


def _check_learned_policy(store, owner, strategy, holdout):
    """A trained policy must not have seen sessions past the development cutoff."""
    if strategy.type != "rl" or holdout is None:
        return
    model = store.get("model", strategy.model_id, owner)
    seen_until = str(model.get("validation_end") or "")
    if not seen_until or seen_until > holdout["dev_cutoff"][:10]:
        raise ValueError(
            "The trained policy saw sessions after the holdout's development cutoff; retrain it "
            "on the development window only"
        )


def run_experiment(store, owner, req, *, news=(), policy=None, progress=lambda *_: None,
                   experiment_id=None):
    """Run, judge and journal one experiment; returns the immutable ``experiment`` record."""
    experiment_id = experiment_id or str(uuid4())
    full = load_dataset(store, owner, req.dataset_id)
    strategy = load_strategy(store, owner, req.strategy_id)
    full_version = market.version(full)
    holdout = store.get("holdout", req.holdout_id, owner) if req.holdout_id else None
    if holdout is not None and holdout["dataset_id"] != req.dataset_id:
        raise ValueError("This holdout seals a different dataset")
    news = list(news)
    warnings, contaminated, start, snooped = [], [], None, False
    if req.split_mode == "dev":
        if holdout is None:
            raise ValueError("split_mode='dev' requires a holdout_id to isolate the frozen holdout")
        cutoff = _at(holdout["dev_cutoff"])
        data = slice_through(full, cutoff)
        news = news_through(news, cutoff)
        if market.version(data) != holdout.get("dev_slice_version"):
            warnings.append(
                "The development slice changed since the holdout was sealed; earlier development "
                "runs on this holdout used different data."
            )
    elif req.split_mode == "holdout":
        if holdout is None:
            raise ValueError("split_mode='holdout' requires a holdout_id")
        if not req.confirm_unseal:
            raise ValueError("Evaluating a frozen holdout requires confirm_unseal=True")
        if req.parameter_grid:
            raise ValueError("Parameter tuning grids are forbidden on a frozen holdout")
        if full_version != holdout["dataset_version"]:
            raise ValueError(
                "The dataset changed since the holdout was sealed (dataset_version mismatch); "
                "refusing to evaluate a mutated holdout"
            )
        if int(holdout.get("unseal_count", 0)) >= 1 and not req.allow_repeek and not any(
            e.get("experiment_id") == experiment_id for e in holdout.get("evaluations") or []
        ):
            raise ValueError(
                "Frozen holdout already unsealed; pass allow_repeek=True to acknowledge holdout snooping"
            )
        data = full
        start = _at(holdout["holdout_start"])
    else:
        if holdout is not None:
            raise ValueError(
                "split_mode='full' would read the frozen holdout; use split_mode='dev' or 'holdout'"
            )
        data = full
        contaminated = [h for h in store.list("holdout", owner) if h.get("dataset_id") == req.dataset_id]
        if contaminated:
            snooped = True
            warnings.append(
                f"This full-sample run reads the bars of {len(contaminated)} frozen holdout(s) on "
                "this dataset; they are now marked snooped."
            )
    _check_learned_policy(store, owner, strategy, holdout)
    # Cheap checks before any holdout claim, so a malformed request never consumes an unseal.
    market.aligned_prices(data, list(dict.fromkeys([*strategy.symbols, req.benchmark])))
    bot_eval._grid_strategies(strategy, req.parameter_grid or [])
    if req.split_mode == "holdout":
        snooped = _claim_holdout(store, owner, holdout["id"], req, experiment_id, full_version)

    progress(0.02, "Auditing point-in-time data")
    audit = pit_audit(data, news)
    prior = count_prior_trials(store, owner)
    request = BotEvalRequest(
        dataset_id=req.dataset_id,
        strategy_id=req.strategy_id,
        capital=req.capital,
        commission=req.commission,
        slippage_bps=req.slippage_bps,
        spread_bps=req.spread_bps,
        participation=req.participation,
        benchmark=req.benchmark,
        start=start,
        risk_policy=req.risk_policy,
        cash_yield=req.cash_yield,
        impact_model=req.impact_model,
        include_baselines=True,
        parameter_grid=req.parameter_grid,
        purge_bars=req.purge_bars,
        embargo_bars=req.embargo_bars,
        seed=req.seed,
    )
    evaluation = bot_eval.evaluate(
        data,
        strategy,
        request,
        news=news,
        policy=policy,
        prior_trials=prior,
        progress=lambda fraction, message: progress(0.05 + 0.75 * fraction, message),
    )
    levels = DEFAULT_COST_SWEEP_BPS if req.cost_sweep_bps is None else req.cost_sweep_bps
    sweep = cost_sensitivity(
        data,
        strategy,
        req,
        levels,
        start,
        news,
        policy,
        lambda fraction, message: progress(0.8 + 0.15 * fraction, message),
    )
    verdict, reasons, criteria = decide(evaluation, audit, snooped, data.fixture)
    snapshot = strategy.model_dump(mode="json")
    config = req.model_dump(mode="json")
    config_hash = sha256(
        json.dumps(
            {
                **{k: v for k, v in config.items() if k not in ("name", "hypothesis", "confirm_unseal", "allow_repeek")},
                "strategy": snapshot,
                "evaluation_dataset_version": evaluation["dataset_version"],
                "cost_sweep_levels": sweep["levels_bps"],
                "engine_version": simulation.ENGINE_VERSION,
                "risk_gate_version": risk_gate.RISK_GATE_VERSION,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    record = {
        "name": req.name,
        "hypothesis": req.hypothesis,
        "dataset_id": req.dataset_id,
        "dataset_version": full_version,
        "evaluation_dataset_version": evaluation["dataset_version"],
        "strategy_id": req.strategy_id,
        "strategy_snapshot": snapshot,
        "config": config,
        "config_hash": config_hash,
        "engine_version": simulation.ENGINE_VERSION,
        "risk_gate_version": risk_gate.RISK_GATE_VERSION,
        "seed": req.seed,
        "holdout_id": req.holdout_id,
        "split_mode": req.split_mode,
        "snooped": snooped,
        "dev_cutoff": holdout["dev_cutoff"] if holdout else None,
        "holdout_start": holdout["holdout_start"] if holdout else None,
        "evaluation_start": start.isoformat() if start else None,
        "costs_one_way_bps": req.slippage_bps + req.spread_bps / 2,
        "pit_audit": audit,
        "evaluation": evaluation,
        "cost_sensitivity": sweep,
        "prior_trials": prior,
        "cumulative_trials_used": evaluation["trial_count_used"],
        "current_eval_trials": evaluation["overfitting"]["current_eval_trials"],
        "verdict": verdict,
        "verdict_reasons": reasons,
        "verdict_criteria": criteria,
        "warnings": warnings,
        "assumptions": EXPERIMENT_ASSUMPTIONS,
        "paper_only": True,
        "created_at": now(),
    }
    record["summary"] = _summary(record)
    saved = store.create("experiment", owner, clean(record), experiment_id)
    if req.split_mode == "holdout":
        _finish_holdout(store, owner, holdout["id"], experiment_id, evaluation["target"], verdict)
    if contaminated:
        _mark_contaminated(store, owner, contaminated, experiment_id)
    progress(1.0, f"Experiment journaled: {verdict}")
    return saved


# ----------------------------------------------------------------------------- comparison


def compare_experiments(store, owner, experiment_ids):
    """A ranked, flagged side-by-side of journaled experiments (owner-scoped, read-only)."""
    ids = list(dict.fromkeys(experiment_ids))
    if len(ids) < 2:
        raise ValueError("Compare at least two different experiments")
    rows = []
    for identifier in ids:
        e = store.get("experiment", identifier, owner)
        ev = e.get("evaluation") or {}
        target = ev.get("target") or {}
        over = ev.get("overfitting") or {}
        flags = []
        if e.get("snooped"):
            flags.append("snooped")
        if (e.get("pit_audit") or {}).get("fixture"):
            flags.append("fixture_only")
        if (e.get("pit_audit") or {}).get("status") == "leakage_detected":
            flags.append("leakage_detected")
        if e.get("split_mode") == "full":
            flags.append("full_sample")
        rows.append(
            {
                "id": identifier,
                "name": e.get("name"),
                "hypothesis": e.get("hypothesis"),
                "strategy_id": e.get("strategy_id"),
                "strategy_name": (e.get("strategy_snapshot") or {}).get("name"),
                "strategy_type": (e.get("strategy_snapshot") or {}).get("type"),
                "split_mode": e.get("split_mode"),
                "dataset_id": e.get("dataset_id"),
                "dataset_version": e.get("dataset_version"),
                "evaluation_dataset_version": e.get("evaluation_dataset_version"),
                "period": ev.get("period"),
                "net_sharpe": target.get("sharpe"),
                "sharpe_ci_95": target.get("sharpe_ci_95"),
                "cagr": target.get("cagr"),
                "total_return": target.get("total_return"),
                "max_drawdown": target.get("max_drawdown"),
                "annualized_turnover": target.get("annualized_turnover"),
                "break_even_cost_bps": target.get("break_even_cost_bps"),
                "dsr": (over.get("deflated_sharpe") or {}).get("dsr"),
                "trials": over.get("trial_count_used"),
                "pbo": (over.get("pbo") or {}).get("pbo"),
                "verdict": e.get("verdict"),
                "snooped": bool(e.get("snooped")),
                "flags": flags,
            }
        )
    rows.sort(key=lambda r: (r["net_sharpe"] is None, -(r["net_sharpe"] or 0.0)))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    periods = {json.dumps(r["period"], sort_keys=True) for r in rows}
    versions = {r["evaluation_dataset_version"] for r in rows}
    comparable = len(periods) == 1 and len(versions) == 1
    lines = []
    best = rows[0]
    if best["net_sharpe"] is None:
        lines.append("None of these experiments has a defined net Sharpe ratio, so none can be ranked.")
    else:
        ci = best["sharpe_ci_95"]
        lines.append(
            f"Ranked by net-of-cost Sharpe ratio, \"{best['name']}\" leads at {_fmt(best['net_sharpe'])}"
            + (f" (95% interval {_fmt(ci[0])} to {_fmt(ci[1])})" if ci else "")
            + f", verdict {best['verdict']}."
        )
        runner = rows[1]
        if ci and runner["net_sharpe"] is not None and ci[0] <= runner["net_sharpe"]:
            lines.append(
                f"The runner-up \"{runner['name']}\" ({_fmt(runner['net_sharpe'])}) sits inside the "
                "leader's confidence interval, so the ranking is not statistically decisive."
            )
    if not comparable:
        lines.append(
            "These experiments used different data slices or periods, so their Sharpe ratios are "
            "not directly comparable."
        )
    snooped = [r["name"] for r in rows if r["snooped"]]
    if snooped:
        lines.append(f"Snooped holdout results ({', '.join(snooped)}) are not unbiased out-of-sample evidence.")
    fixtures = [r["name"] for r in rows if "fixture_only" in r["flags"]]
    if fixtures:
        lines.append(f"Fixture-only runs ({', '.join(fixtures)}) are sanity checks, not market evidence.")
    promising = [r["name"] for r in rows if r["verdict"] == "promising"]
    lines.append(
        f"{len(promising)} of {len(rows)} met the promising bar."
        + " Picking the best of several experiments is itself a selection; every one is already "
        "counted in the cumulative trials that deflate later Sharpe ratios."
    )
    return clean(
        {
            "experiments": rows,
            "ranking": [r["id"] for r in rows],
            "comparable": comparable,
            "summary": " ".join(lines),
        }
    )
