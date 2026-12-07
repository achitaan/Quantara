from copy import deepcopy
from datetime import datetime, timedelta, timezone
import logging
import threading

from . import analytics, anomalies, attribution, bot_agent, bot_eval, data_sources, forecast, forecast_lab, market, news, paper_bots, quant_stats, research_lab, risk_gate, rl, simulation, tax, timeline
from .llm import LAB_TOOL_OPERATIONS, TOOL_TO_OPERATION, LocalAgent, compact_result, model_preview
from .jobs import current_job, resource_id
from .retrieval import Retrieval
from .serialization import clean
from .db import now
from .schemas import (
    AdaptiveAllocationRequest,
    AnomalyScanRequest,
    ArxivPapersRequest,
    AttributionRequest,
    Backtest,
    BotEvalRequest,
    Cashflow,
    Chat,
    CointegrationRequest,
    CovarianceRequest,
    Dataset,
    DistributionRequest,
    ExperimentRequest,
    ForecastCompareRequest,
    FredSeriesRequest,
    FundamentalsRequest,
    HrpRequest,
    MarketFetch,
    MonteCarloRequest,
    NewsImpact,
    NewsImport,
    Optimize,
    PitAuditRequest,
    RegimeDiagnosticsRequest,
    RegimeRequest,
    RiskRequest,
    SecFilingsRequest,
    Strategy,
    TaxRequest,
    TrainRequest,
)

log = logging.getLogger(__name__)


def payload(record):
    return {k: v for k, v in record.items() if k != "id"}


# Statistical operations over a saved dataset are saved as reports, so every figure stays inspectable.
QUANT_OPERATIONS = ("covariance", "distribution", "cointegration", "regime", "monte_carlo", "hrp", "regime_diagnostics", "adaptive_allocation")
# Public-data connectors: results carry `sources` (title, url, snippet, provider) for citation.
SOURCE_OPERATIONS = ("sec_filings", "fred_series", "arxiv_papers", "fundamentals")
REVIEW_TRIGGERS = ("manual", "signal_flip", "disagreement", "regime_change", "breaker_transition", "scheduled_review")
# At most one supervisor review is in flight in this process, and never two for one account.
_REVIEWS_LOCK = threading.Lock()
_ACTIVE_REVIEWS = set()


def review_busy(owner, paper_id):
    with _REVIEWS_LOCK:
        return (owner, paper_id) in _ACTIVE_REVIEWS or bool(_ACTIVE_REVIEWS)

class Services:
    def __init__(self, store, settings):
        self.store, self.settings = store, settings
        self.retrieval = Retrieval(settings.runtime, settings.embedding_model)
        self.agent = LocalAgent(settings, store, self.retrieval, self.tool)
        self._jobs = None

    def attach_jobs(self, jobs):
        """The job queue used for follow-up work, such as event-driven supervisor reviews."""
        self._jobs = jobs

    def dataset(self, identifier, owner):
        return Dataset.model_validate(
            payload(self.store.get("dataset", identifier, owner))
        )

    def strategy(self, identifier, owner):
        return Strategy.model_validate(
            payload(self.store.get("strategy", identifier, owner))
        )

    def policy(self, strategy, owner):
        if strategy.type != "rl":
            return None
        record = self.store.get("model", strategy.model_id, owner)
        if record["symbols"] != strategy.symbols:
            raise ValueError("Strategy symbols differ from the trained policy")
        return rl.trained_policy(record, self.settings.runtime)

    def quant(self, operation, arguments, owner):
        """A statistical study of a saved dataset, stamped with the data it read."""
        schema = {
            "covariance": CovarianceRequest,
            "distribution": DistributionRequest,
            "cointegration": CointegrationRequest,
            "regime": RegimeRequest,
            "monte_carlo": MonteCarloRequest,
            "hrp": HrpRequest,
            "regime_diagnostics": RegimeDiagnosticsRequest,
            "adaptive_allocation": AdaptiveAllocationRequest,
        }[operation]
        req = schema.model_validate(arguments)
        dataset = self.dataset(req.dataset_id, owner)
        if operation == "covariance":
            result = quant_stats.covariance_analysis(dataset, req.symbols, req.shrinkage)
        elif operation == "distribution":
            result = quant_stats.distribution_stats(dataset, req.symbols, req.weights, req.rf)
        elif operation == "cointegration":
            result = quant_stats.cointegration_analysis(dataset, req.symbol_a, req.symbol_b)
        elif operation == "regime":
            result = quant_stats.regime_analysis(dataset, req.symbols, req.weights, req.window)
        elif operation == "regime_diagnostics":
            curve, source = self.strategy_equity(req, owner)
            result = quant_stats.regime_diagnostics(
                dataset,
                req.symbols,
                req.weights,
                req.window,
                req.trend_window,
                equity_curve=curve,
                strategy_source=source,
            )
        elif operation == "monte_carlo":
            result = quant_stats.monte_carlo_analysis(
                dataset, req.weights, req.horizon_days, req.paths, req.seed
            )
        elif operation == "adaptive_allocation":
            result = quant_stats.adaptive_allocation(
                dataset,
                req.symbols,
                condition_threshold=req.condition_threshold,
                min_ratio_tn=req.min_ratio_tn,
            )
        else:
            result = quant_stats.hrp_allocation(dataset, req.symbols)
        return {**result, "dataset_id": req.dataset_id, "dataset_version": market.version(dataset)}

    def strategy_equity(self, req, owner):
        """The owner's saved backtest or paper-account equity curve, if one was requested."""
        if req.backtest_id is not None:
            kind, identifier = "backtest", req.backtest_id
        elif req.paper_id is not None:
            kind, identifier = "paper", req.paper_id
        else:
            return None, None
        record = self.store.get(kind, identifier, owner)
        curve = (record.get("state") or {}).get("equity") or []
        if len(curve) < 3:
            raise ValueError(f"The {kind} has fewer than three equity points to condition on regimes")
        source_dataset = (record.get("config") or {}).get("dataset_id")
        return curve, {
            "kind": kind,
            "id": identifier,
            "name": record.get("name"),
            "dataset_id": source_dataset,
            "same_dataset": source_dataset == req.dataset_id,
        }

    def tool(self, name, request, owner):
        if name == "inspect_saved_record":
            if request.identifier:
                records = [self.store.get(request.kind, request.identifier, owner)]
            else:
                words = request.query.casefold().split()
                records = [row for row in reversed(self.store.list(request.kind, owner))
                           if all(word in " ".join(str(row.get(field, "")) for field in
                                  ("id", "name", "symbols", "text")).casefold() for word in words)][:3]
            found = []
            for row in records:
                public = {k: v for k, v in row.items() if k not in ("bars", "checkpoint", "transactions", "state")}
                if request.kind == "portfolio":
                    from .accounting import ledger
                    from .schemas import Portfolio
                    public["balance"] = ledger(Portfolio.model_validate(payload(row)))
                elif request.kind == "dataset":
                    public["bars_count"] = len(row["bars"])
                    public["symbols"] = sorted({b["symbol"] for b in row["bars"]})
                elif request.kind == "backtest":
                    public = compact_result(row)
                found.append({"record_id": row["id"], "record": model_preview(public)})
            return {"record_type": request.kind, "matches": found}
        operations = {
            "analyze_risk": "risk",
            "optimize_portfolio": "optimize",
            "backtest_strategy": "backtest",
            "forecast_cashflow": "cashflow",
            "research_tax": "tax",
            **TOOL_TO_OPERATION,
            **LAB_TOOL_OPERATIONS,
        }
        return self.run(operations[name], request.model_dump(mode="json"), owner)

    def execute(self, operation, arguments, owner, progress=lambda *_: None):
        """Identical persisted, JSON-safe results for local jobs and Celery."""
        is_report = operation in (
            "risk", "optimize", "cashflow", "tax", "news_impact", "bot_eval", "forecast_compare",
            "portfolio_attribution", "anomaly_scan", *QUANT_OPERATIONS
        )
        identifier = resource_id("report", {"operation": operation, **arguments})
        if is_report and identifier:
            try:
                report = self.store.get("report", identifier, owner)
                return {"report_id": report["id"], **report["result"]}
            except KeyError:
                pass
        result = clean(self.run(operation, arguments, owner, progress))
        if is_report:
            report = self.store.create(
                "report",
                owner,
                {"name": operation, "result": result, "created_at": now()},
                identifier,
            )
            return {"report_id": report["id"], **result}
        return result

    def poll_time(self, arguments):
        """The poll instant: an explicit ISO ``at`` (deterministic tests), else the clock.

        ``as_of`` is only the quantized bucket string that makes ``jobs.submit`` idempotent.
        """
        explicit = arguments.get("at")
        if explicit:
            value = datetime.fromisoformat(str(explicit))
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc)

    @staticmethod
    def cancel_buys_on_outage(saved, at):
        """Stale data: drop pending buys (never sells), only for accounts with a risk policy."""
        if risk_gate.policy_for(saved):
            # Replace the nested state so the in-place change is always persisted.
            saved["state"] = deepcopy(saved["state"])
            risk_gate.cancel_pending_buys(
                saved["state"], at, "Feed outage: stale market data"
            )

    def bot_review(self, arguments, owner):
        """One supervisor review; a busy slot skips instead of queueing behind another review."""
        identifier = arguments["paper_id"]
        trigger = arguments.get("trigger", "manual")
        if trigger not in REVIEW_TRIGGERS:
            raise ValueError("Unknown review trigger")
        at = self.poll_time(arguments)
        self.store.get("paper", identifier, owner)  # owner-scoped: 404/KeyError for others
        key = (owner, identifier)
        with _REVIEWS_LOCK:
            if _ACTIVE_REVIEWS:
                reason = "account_busy" if key in _ACTIVE_REVIEWS else "review_in_flight"
                return {"skipped": True, "reason": reason, "paper_id": identifier}
            _ACTIVE_REVIEWS.add(key)
        try:
            return bot_agent.run_review(
                self.store, owner, identifier, self.settings, at=at, trigger=trigger
            )
        finally:
            with _REVIEWS_LOCK:
                _ACTIVE_REVIEWS.discard(key)

    def paper_poll(self, arguments, owner, progress):
        identifier = arguments["paper_id"]
        account = self.store.get("paper", identifier, owner)
        if account["status"] != "running" or account["mode"] != "forward":
            raise ValueError("Only running forward accounts can poll live bars")
        dataset_id = account["config"]["dataset_id"]
        strategy = self.strategy(account["config"]["strategy_id"], owner)
        old = self.dataset(dataset_id, owner)
        polled = self.poll_time(arguments)
        start = (
            datetime.fromisoformat(account["state"]["last_timestamp"])
            if account["state"]["last_timestamp"]
            else polled - timedelta(days=7)
        )
        start -= timedelta(
            days=7
        )  # Overlap for gap recovery and at least three provider sessions.
        request = MarketFetch(
            symbols=list(set(strategy.symbols + [account["config"]["benchmark"]])),
            start=start,
            end=polled - timedelta(seconds=60),
            interval=old.interval,
            provider=account["feed"],
        )
        # Network I/O never runs while the store lock is held.
        prev_state = deepcopy(account["state"])
        prev_breaker = (prev_state.get("risk") or {}).get("breaker_state") or "normal"
        prev_stale = bool(account.get("stale"))
        prev_steps = int(prev_state.get("steps", 0))
        # What the supervisor saw before this poll: the observable snapshot trigger detection compares.
        try:
            prev_observed = bot_agent.snapshot(account, old)
        except Exception:
            prev_observed = None
        try:
            incoming = market.fetch_market(request)
        except Exception:
            with self.store.edit("paper", identifier, owner) as saved:
                saved.update(stale=True, polled_at=polled.isoformat())
                self.cancel_buys_on_outage(saved, polled)
            if not prev_stale:
                try:
                    self._stale_alert(owner, identifier, account, polled, outage=True)
                except Exception:  # the outage itself must surface, not an alert error
                    log.exception("Paper bot stale alert failed for %s", identifier)
            raise
        # Only complete sessions/bars. Historical adjustments must not rewrite execution history.
        bars = market.completed_bars(incoming.bars, old.interval, polled)
        last_text = account["state"]["last_timestamp"]
        last = datetime.fromisoformat(last_text) if last_text else None
        late = []
        # Merge into the dataset as it is now, so bars another writer added meanwhile survive.
        with self.store.edit("dataset", dataset_id, owner) as saved:
            fresh = Dataset.model_validate(saved)
            merged = {(b.timestamp, b.symbol): b for b in fresh.bars}
            arrived = []
            for b in bars:
                if (b.timestamp, b.symbol) not in merged:
                    merged[(b.timestamp, b.symbol)] = b
                    arrived.append(b)
            actions = fresh.actions + [
                a for a in incoming.actions if a not in fresh.actions
            ]
            if arrived or len(actions) != len(fresh.actions):
                data = fresh.model_copy(
                    update={
                        "bars": sorted(
                            merged.values(), key=lambda b: (b.timestamp, b.symbol)
                        ),
                        "actions": actions,
                    }
                )
                market.validate_sessions(data)
                market.aligned_prices(data, strategy.symbols)
                saved.update(data.model_dump(mode="json"))
            current = list(merged.values())
        if last is not None:
            late = [b for b in arrived if b.timestamp <= last]
        # A crash between the dataset commit and the account commit leaves bars the account has
        # not processed, so look at the stored dataset rather than at what the provider just sent.
        account = self.store.get("paper", identifier, owner)
        last_text = account["state"]["last_timestamp"]
        last = datetime.fromisoformat(last_text) if last_text else None
        completed = market.completed_bars(current, old.interval, polled)
        unprocessed = [b for b in completed if last is None or b.timestamp > last]
        latest_bar = max((b.timestamp for b in completed), default=last)
        # Compute staleness against the freshly merged dataset BEFORE stepping, so the
        # first fresh bar after an outage is not processed under the previous poll's stale flag.
        fresh_stale = market.feed_stale(
            old.interval, latest_bar.isoformat() if latest_bar else None, polled
        )
        if unprocessed:
            self.run(
                "paper_step",
                {"paper_id": identifier, "bars": 1000, "stale": fresh_stale},
                owner,
                progress,
            )
        with self.store.edit("paper", identifier, owner) as saved:
            feed_last = saved.get("last_feed_timestamp") or saved["state"]["last_timestamp"]
            # Calendar-aware stale check, with a small publication grace.
            stale = market.feed_stale(old.interval, feed_last, polled)
            saved.update(stale=stale, polled_at=polled.isoformat())
            if late:
                # Late bars are kept in the dataset but never filled retroactively.
                saved["late_bars"] = (
                    saved.get("late_bars", [])
                    + [
                        {
                            "detected_at": polled.isoformat(),
                            "count": len(late),
                            "symbols": sorted({b.symbol for b in late}),
                            "oldest": min(b.timestamp for b in late).isoformat(),
                            "newest": max(b.timestamp for b in late).isoformat(),
                            "note": "Observed after the cursor passed them; no retroactive fills.",
                        }
                    ]
                )[-20:]
            if stale:
                self.cancel_buys_on_outage(saved, polled)
        updated = self.store.get("paper", identifier, owner)
        self._after_poll(owner, identifier, updated, polled, dataset_id, prev_breaker, prev_stale, prev_steps, prev_observed)
        return self.store.get("paper", identifier, owner)

    # --- Proactive forward-bot alerts and event-driven supervision ---------------------------

    def _post_alert(self, owner, key, content, meta):
        """One stable-key timeline entry; an alert failure never breaks or masks the poll."""
        try:
            with self.store.lock, self.store.sessions.begin() as session:
                return timeline.append(session, owner, key, "watch", content, meta)
        except Exception:
            log.exception("Paper bot alert could not be posted")
            return False

    def _stale_alert(self, owner, identifier, account, polled, outage=False):
        name = account.get("name") or identifier
        gated = bool(risk_gate.policy_for(account))
        reason = "the market data feed could not be reached" if outage else "no new completed bars have arrived"
        text = f"Paper bot {name} has a stale feed: {reason}, so it is not acting on new bars."
        if gated:
            text += " Its risk gate cancelled any pending buys; pending sells stay in place."
        text += " This is a virtual account."
        self._post_alert(
            owner,
            timeline.stable_key(owner, "paper_stale", identifier, polled.date().isoformat()),
            text,
            {
                "operation": "paper_stale",
                "paper_id": identifier,
                "outage": outage,
                "buys_cancelled": gated,
                "polled_at": polled.isoformat(),
            },
        )

    def _breaker_alert(self, owner, identifier, updated, polled, prev_breaker, new_breaker):
        state = updated.get("state") or {}
        risk = state.get("risk") or {}
        curve = [p for p in state.get("equity") or [] if isinstance(p, dict)]
        equity = risk.get("equity", curve[-1].get("equity") if curve else None)
        drawdown = risk.get("drawdown")
        labels = {"normal": "Normal", "reduce": "Reduced", "halt": "Halted"}
        name = updated.get("name") or identifier
        text = (
            f"Paper bot {name} circuit breaker: "
            f"{labels.get(prev_breaker, prev_breaker)} -> {labels.get(new_breaker, new_breaker)}."
        )
        if isinstance(equity, (int, float)):
            text += f" Equity {equity:,.2f}"
            text += f", drawdown {drawdown * 100:.1f}%." if isinstance(drawdown, (int, float)) else "."
        policy = risk_gate.policy_for(updated)
        to_cash = False
        if new_breaker == "halt":
            to_cash = bool(policy) and risk_gate.as_policy(policy).flatten_on_halt
            text += (
                " New buys are blocked and the bot is moving to cash (exit orders fill on the next bar)."
                if to_cash
                else " New buys are blocked; existing holdings are kept."
            )
            text += " Re-arm it with Reset breaker once you have reviewed it."
        else:
            text += " New exposure is scaled down until the drawdown recovers."
        text += " This is a virtual account."
        stamp = state.get("last_timestamp") or polled.date().isoformat()
        self._post_alert(
            owner,
            timeline.stable_key(owner, "paper_breaker", identifier, new_breaker, str(stamp)),
            text,
            {
                "operation": "paper_breaker",
                "paper_id": identifier,
                "from": prev_breaker,
                "to": new_breaker,
                "equity": equity,
                "drawdown": drawdown,
                "moved_to_cash": to_cash,
                "bar": stamp,
            },
        )

    def _review_pending(self, owner, identifier):
        """A review for this account is already queued or running (possibly on another worker)."""
        return any(
            job.get("operation") == "bot_review"
            and (job.get("arguments") or {}).get("paper_id") == identifier
            and job.get("status") in ("queued", "running")
            for job in self.store.list("job", owner)
        )

    def _after_poll(self, owner, identifier, updated, polled, dataset_id, prev_breaker, prev_stale, prev_steps, prev_observed):
        """Alerts and the event-driven review; neither may ever fail the poll that just committed."""
        new_state = updated.get("state") or {}
        try:
            new_breaker = (new_state.get("risk") or {}).get("breaker_state") or "normal"
            if new_breaker != prev_breaker and new_breaker in ("reduce", "halt"):
                self._breaker_alert(owner, identifier, updated, polled, prev_breaker, new_breaker)
            if updated.get("stale") and not prev_stale:
                self._stale_alert(owner, identifier, updated, polled)
        except Exception:
            log.exception("Paper bot alerts failed for %s", identifier)
        if int(new_state.get("steps", 0)) <= prev_steps or self._jobs is None:
            return
        try:
            # Only accounts that opted in; a stored policy defaults to enabled like the schema.
            if not updated.get("supervisor_policy") or not bot_agent._policy(updated).enabled:
                return
            fresh_dataset = self.dataset(dataset_id, owner)
            triggers = bot_agent.detect_triggers(updated, fresh_dataset, prev_observed, polled)
            if not triggers:
                return
            allowed, _reason = bot_agent.can_invoke(updated, bot_agent._policy(updated), polled)
            if allowed and not review_busy(owner, identifier) and not self._review_pending(owner, identifier):
                # Submitting only queues the review; paper_poll never waits for the model.
                self._jobs.submit(
                    "bot_review",
                    {"paper_id": identifier, "trigger": triggers[0]},
                    owner,
                    identifier=timeline.stable_key(
                        owner, "bot_review", identifier, str(new_state.get("steps", 0))
                    ),
                )
        except Exception:
            log.exception("Event-driven supervisor review was not queued for %s", identifier)

    def run(self, operation, arguments, owner, progress=lambda *_: None):
        if operation == "market":
            data = market.fetch_market(MarketFetch.model_validate(arguments))
            return self.store.create("dataset", owner, data.model_dump(mode="json"))
        if operation == "optimize":
            req = Optimize.model_validate(arguments)
            dataset = self.dataset(req.dataset_id, owner)
            frame = market.aligned_prices(dataset, list(req.holdings) or None)
            weights = analytics.optimize(
                frame,
                req.method,
                req.max_weight,
                req.rf,
                req.views,
                req.confidence,
                req.risk_aversion,
                req.allow_short,
            )
            return {
                "weights": weights,
                "method": req.method,
                "dataset_version": market.version(dataset),
                "risk": analytics.risk_report(dataset, weights),
            }
        if operation == "risk":
            req = RiskRequest.model_validate(arguments)
            return analytics.risk_report(
                self.dataset(req.dataset_id, owner),
                req.weights,
                req.benchmark,
                req.confidence,
                req.shocks,
            )
        if operation == "backtest":
            ident = resource_id("backtest", arguments)
            if ident:
                try:
                    return self.store.get("backtest", ident, owner)
                except KeyError:
                    pass
            req = Backtest.model_validate(arguments)
            strategy = self.strategy(req.strategy_id, owner)
            result = simulation.run(
                self.dataset(req.dataset_id, owner),
                strategy,
                req,
                progress,
                self.store.list("news", owner),
                self.policy(strategy, owner),
            )
            if strategy.type == "rl":
                model = self.store.get("model", strategy.model_id, owner)
                out_of_sample = result["period"]["start"][:10] > model["validation_end"]
                changed_costs = [
                    name
                    for name in (
                        "capital",
                        "commission",
                        "slippage_bps",
                        "spread_bps",
                        "participation",
                    )
                    if getattr(req, name) != model["costs"][name]
                ]
                result["model_evaluation"] = {
                    "model_id": strategy.model_id,
                    "checkpoint_sha256": model["checkpoint_sha256"],
                    "training_dataset_version": model["dataset_version"],
                    "training_end": model["train_end"],
                    "validation_end": model["validation_end"],
                    "out_of_sample_dates": out_of_sample,
                    "cost_settings_changed": changed_costs,
                    "scope": "Dates follow validation"
                    if out_of_sample
                    else "Includes training/validation dates; this is not a held-out performance estimate",
                }
            return self.store.create(
                "backtest",
                owner,
                {"name": strategy.name, "config": arguments, **result},
                ident,
            )
        if operation in QUANT_OPERATIONS:
            return self.quant(operation, arguments, owner)
        if operation == "bot_eval":
            req = BotEvalRequest.model_validate(arguments)
            strategy = self.strategy(req.strategy_id, owner)
            return bot_eval.evaluate(
                self.dataset(req.dataset_id, owner),
                strategy,
                req,
                news=self.store.list("news", owner),
                policy=self.policy(strategy, owner),
                prior_trials=research_lab.count_prior_trials(self.store, owner),
                progress=progress,
            )
        if operation == "forecast_compare":
            req = ForecastCompareRequest.model_validate(arguments)
            return forecast_lab.compare_forecasts(
                self.dataset(req.dataset_id, owner), req, settings=self.settings, progress=progress
            )
        if operation in ("experiment_run", "holdout_evaluate"):
            # The lab journals its own immutable experiment record; no duplicate report is saved.
            req = ExperimentRequest.model_validate(arguments)
            if operation == "holdout_evaluate" and req.split_mode != "holdout":
                raise ValueError("holdout_evaluate requires split_mode='holdout'")
            ident = resource_id("experiment", arguments)
            if ident:
                try:
                    return self.store.get("experiment", ident, owner)
                except KeyError:
                    pass
            strategy = self.strategy(req.strategy_id, owner)
            return research_lab.run_experiment(
                self.store,
                owner,
                req,
                news=self.store.list("news", owner),
                policy=self.policy(strategy, owner),
                progress=progress,
                experiment_id=ident,
            )
        if operation == "portfolio_attribution":
            req = AttributionRequest.model_validate(arguments)
            kind, identifier = (
                ("backtest", req.backtest_id) if req.backtest_id else ("paper", req.paper_id)
            )
            record = self.store.get(kind, identifier, owner)  # owner-scoped: KeyError for others
            config = record.get("config") or {}
            dataset = self.dataset(config["dataset_id"], owner)
            try:
                symbols = self.strategy(config["strategy_id"], owner).symbols
            except KeyError:  # a deleted strategy falls back to the traded symbols
                symbols = None
            return attribution.attribute_record(
                kind,
                record,
                dataset,
                benchmark_weights=req.benchmark_weights,
                risk_free_rate=req.risk_free_rate,
                symbols=symbols,
            )
        if operation == "anomaly_scan":
            # Read-only: scans the owner's saved dataset; never touches strategies, risk or orders.
            req = AnomalyScanRequest.model_validate(arguments)
            return anomalies.scan_anomalies(
                self.dataset(req.dataset_id, owner),
                symbols=req.symbols,
                fdr_q=req.fdr_q,
                lookback=req.lookback,
                dataset_id=req.dataset_id,
            )
        if operation == "pit_audit":
            req = PitAuditRequest.model_validate(arguments)
            return {
                **research_lab.pit_audit(self.dataset(req.dataset_id, owner), self.store.list("news", owner)),
                "dataset_id": req.dataset_id,
            }
        if operation == "sec_filings":
            req = SecFilingsRequest.model_validate(arguments)
            return data_sources.sec_filings(req.symbol, req.forms, req.limit)
        if operation == "fred_series":
            req = FredSeriesRequest.model_validate(arguments)
            return data_sources.fred_series(req.series_id, req.observations)
        if operation == "arxiv_papers":
            req = ArxivPapersRequest.model_validate(arguments)
            return data_sources.arxiv_papers(req.query, req.category, req.limit)
        if operation == "fundamentals":
            req = FundamentalsRequest.model_validate(arguments)
            return data_sources.yahoo_fundamentals(req.symbol)
        if operation == "paper_step":
            identifier = arguments["paper_id"]
            # Serialize the complete account update. Cursor, fills and cash commit together.
            with self.store.edit("paper", identifier, owner) as account:
                applied = account.setdefault("applied_jobs", [])
                if current_job.get() in applied:
                    return {"id": identifier, **account}
                dataset = self.dataset(account["config"]["dataset_id"], owner)
                strategy = self.strategy(account["config"]["strategy_id"], owner)
                mode = account.get("mode", "replay")
                stale = (
                    bool(arguments["stale"])
                    if "stale" in arguments and arguments["stale"] is not None
                    else bool(account.get("stale"))
                )
                value = simulation.replay_step(
                    account,
                    dataset,
                    strategy,
                    min(1000, arguments.get("bars", 1)),
                    self.store.list("news", owner),
                    self.policy(strategy, owner),
                    risk=risk_gate.policy_for(account),
                    stale=stale,
                    mode=mode,
                    kill_switch=bool(account.get("kill_switch")),
                )
                account.update(value)
                account["run_mode"] = "forward_observed" if mode == "forward" else "replay"
                if current_job.get():
                    account["applied_jobs"] = (applied + [current_job.get()])[
                        -paper_bots.MAX_APPLIED_JOBS :
                    ]
            return self.store.get("paper", identifier, owner)
        if operation == "paper_poll":
            return self.paper_poll(arguments, owner, progress)
        if operation == "bot_review":
            return self.bot_review(arguments, owner)
        if operation == "cashflow":
            return forecast.forecast(Cashflow.model_validate(arguments), progress)
        if operation == "tax":
            req = TaxRequest.model_validate(arguments)
            return tax.research(
                payload(self.store.get("portfolio", req.portfolio_id, owner)),
                req.as_of,
                req.affiliated_records_complete,
                req.marks_cad,
            )
        if operation == "news":
            req = NewsImport.model_validate(arguments)
            return {"items": news.ingest(req.items, req.method, self.store, owner)}
        if operation == "news_impact":
            req = NewsImpact.model_validate(arguments)
            return news.impact(
                self.dataset(req.dataset_id, owner),
                self.store.list("news", owner),
                req.horizon_bars,
            )
        if operation == "news_fetch":
            from .schemas import NewsFetch

            req = NewsFetch.model_validate(arguments)
            items = news.alpaca_news(
                req.symbols, req.start.isoformat(), req.end.isoformat()
            )
            return {"items": news.ingest(items, req.method, self.store, owner)}
        if operation == "train":
            ident = resource_id("model", arguments)
            if ident:
                try:
                    return self.store.get("model", ident, owner)
                except KeyError:
                    pass
            req = TrainRequest.model_validate(arguments)
            progress(0.01, "Waiting for the local training runtime")
            result = rl.train(
                req,
                self.dataset(req.dataset_id, owner),
                self.settings.runtime,
                progress,
                rl.resolve_device(self.settings.rl_device),
            )
            return self.store.create("model", owner, result, ident)
        if operation == "reindex":
            return self.retrieval.rebuild(owner, self.store.list("document", owner))
        if operation == "chat":
            return self.agent.chat(owner, Chat.model_validate(arguments), progress)
        raise ValueError("Unknown job operation")
