import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager, suppress
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import csv
import ipaddress
import json
import os
from time import monotonic, perf_counter
from urllib.parse import urlsplit

from fastapi import (
    Body,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import httpx
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from . import accounting, bot_agent, broker_ibkr, companion, data_sources, market, research_lab, risk_gate, simulation, telemetry, timeline
from .config import Settings
from .db import Store, now
from .jobs import Jobs
from .schemas import (
    AdaptiveAllocationRequest,
    AnomalyScanRequest,
    ArxivPapersRequest,
    AttributionRequest,
    Backtest,
    BotEvalRequest,
    BrokerApproveRequest,
    BrokerConfigUpdate,
    BrokerKillSwitchRequest,
    BrokerOrderProposalRequest,
    BrokerRebalancePlanRequest,
    BrokerStagePlanRequest,
    Cashflow,
    Chat,
    CointegrationRequest,
    CovarianceRequest,
    Dataset,
    DatasetView,
    DistributionRequest,
    DocumentInput,
    ExperimentCompareRequest,
    ExperimentRequest,
    ForecastCompareRequest,
    FredSeriesRequest,
    FundamentalsRequest,
    HoldoutCreate,
    HrpRequest,
    JobView,
    KillSwitchRequest,
    Login,
    MarketFetch,
    MarketInfo,
    MonteCarloRequest,
    NewsFetch,
    NewsImpact,
    NewsImport,
    Optimize,
    PaperControl,
    PaperCreate,
    PaperStep,
    PitAuditRequest,
    Portfolio,
    PortfolioView,
    RegimeDiagnosticsRequest,
    RegimeRequest,
    RiskRequest,
    SecFilingsRequest,
    SettingsInput,
    SourcePresets,
    Strategy,
    StrategyView,
    TaxRequest,
    TransactionsInput,
    TrainRequest,
    CashTransaction,
    PlaidExchange,
)
from .service import Services, payload, review_busy
from .serialization import clean

SIGNED_OUT = "signed-out"
# An idle job stream sends an SSE comment this often, so proxies keep it open during slow model calls.
SSE_HEARTBEAT_S = 15.0
SSE_HEARTBEAT = ": ping\n\n"


ALLOWED_SPAN_METHODS = frozenset(
    {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
)


class TimingMiddleware:
    """Record each HTTP request's duration as a telemetry span named by method and route
    template (never the raw path, so ids and owners stay out of the metrics). Long-lived
    `/events` streams are skipped so they cannot inflate the request percentiles."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path", "").endswith("/events"):
            await self.app(scope, receive, send)
            return
        start = perf_counter()
        status = {"code": 500}

        async def capture(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            route = scope.get("route")
            name = getattr(route, "path", None) or "unmatched"
            raw_method = str(scope.get("method", "GET")).upper()
            method = raw_method if raw_method in ALLOWED_SPAN_METHODS else "OTHER"
            telemetry.record_span(
                "http",
                f"{method} {name}",
                (perf_counter() - start) * 1000.0,
                ok=status["code"] < 500,
            )


# Public sources that need no account or key; each is a job-backed endpoint under /api/v1/sources.
BUILT_IN_SOURCES = [
    {
        "id": "sec",
        "name": "SEC EDGAR filings",
        "description": "Recent 10-K, 10-Q and 8-K filings for a US ticker, with links to the documents.",
        "endpoint": "/api/v1/sources/sec",
    },
    {
        "id": "fred",
        "name": "FRED economic series",
        "description": "Latest observations of a Federal Reserve Economic Data series, such as Treasury yields or CPI.",
        "endpoint": "/api/v1/sources/fred",
    },
    {
        "id": "arxiv",
        "name": "arXiv quantitative finance",
        "description": "Recent research papers from arXiv (q-fin by default) matching a query.",
        "endpoint": "/api/v1/sources/arxiv",
    },
    {
        "id": "fundamentals",
        "name": "Yahoo Finance fundamentals",
        "description": "Valuation and profitability ratios for a ticker from Yahoo Finance.",
        "endpoint": "/api/v1/sources/fundamentals",
    },
]

def _ibkr_client(app):
    """The IBKR Client Portal Gateway client for this app. Tests set
    `app.state.ibkr_transport` to an `httpx.MockTransport`; None uses the real network."""
    settings = app.state.settings
    return broker_ibkr.IbkrClient(
        settings.ibkr_gateway_url,
        verify=settings.ibkr_verify_ssl,
        transport=getattr(app.state, "ibkr_transport", None),
    )


def create_app(settings=None, store=None):
    settings = settings or Settings()
    settings.runtime.mkdir(parents=True, exist_ok=True)
    store = store or Store(settings.database_url)
    services = Services(store, settings)

    jobs = Jobs(store, services.execute, settings.task_backend, settings.redis_url)
    services.attach_jobs(jobs)

    @asynccontextmanager
    async def lifespan(_app):
        watchdog_stop = asyncio.Event()
        watchdog = asyncio.create_task(telemetry.loop_lag_watchdog(watchdog_stop))
        try:
            store.seed_user(settings.demo_mode)
            for user in store.list("user", "system"):
                if settings.task_backend == "local":
                    jobs.recover(user["username"])
                broker_ibkr.recover_interrupted(store, user["username"])
            from .watches import start_native
            stopping = start_native(store, jobs) if settings.task_backend == "local" else None
            try:
                yield
            finally:
                if stopping:
                    stopping.set()
                jobs.close()
        finally:
            watchdog_stop.set()
            watchdog.cancel()
            with suppress(asyncio.CancelledError):
                await watchdog

    app = FastAPI(title="Quantara research API", version="1.0.0", lifespan=lifespan)
    app.state.store, app.state.services, app.state.jobs = store, services, jobs
    app.state.settings, app.state.ibkr_transport = settings, None
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )
    app.add_middleware(TimingMiddleware)

    @app.exception_handler(ValueError)
    async def value_error(_request, exc):
        return Response(
            json.dumps({"detail": str(exc)}),
            status_code=422,
            media_type="application/json",
        )

    @app.exception_handler(KeyError)
    async def missing(_request, _exc):
        return Response(
            '{"detail":"Record not found"}',
            status_code=404,
            media_type="application/json",
        )

    @app.exception_handler(ValidationError)
    async def validation(_request, exc):
        return Response(
            exc.json(include_url=False, include_context=False),
            status_code=422,
            media_type="application/json",
        )

    def session_token(request: Request):
        token = request.cookies.get("quantara_session")
        auth = request.headers.get("authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
        return token

    def owner(request: Request):
        origin = request.headers.get("origin")
        if request.method != "GET" and origin and origin not in settings.origins:
            raise HTTPException(403, "Origin not permitted")
        try:
            return store.authenticate(session_token(request))
        except KeyError:
            raise HTTPException(401, "Sign in to Quantara") from None

    def interactive_owner(request: Request):
        """The signed-in owner of a session opened with a password. A session opened by
        AUTO_LOGIN proves only that the caller reached loopback, so broker writes refuse it."""
        user = owner(request)
        try:
            session = store.session_info(session_token(request))
        except KeyError:
            raise HTTPException(401, "Sign in to Quantara") from None
        if session.get("auto"):
            raise HTTPException(403, "Broker writes require an interactive sign-in, not AUTO_LOGIN.")
        return user

    limits = defaultdict(list)

    def auto_sign_in(request: Request, response: Response):
        """Opt-in local sign-in for the one configured account (AUTO_LOGIN=true).

        Refused unless every check passes; any refusal is the normal 401. The peer address
        is what the API sees: a reverse proxy on this machine (such as the Next.js one)
        looks like loopback for every visitor. The frontend proxy therefore reports the
        `Host` its visitor used in `x-quantara-client-host`; when that header is present it
        must also name this machine, which closes LAN visitors and DNS rebinding through the
        proxy. A request without the header came straight to the API, where the `Host` and
        peer checks already describe the real caller, so it is judged on those alone.
        Another local user or program can always reach loopback; nothing here stops that.
        """
        refuse = HTTPException(401, "Sign in to Quantara")
        if request.cookies.get("quantara_session") == SIGNED_OUT:
            raise refuse
        host = request.client.host if request.client else ""
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False

        def loopback_name(value):
            try:
                return urlsplit("//" + value).hostname in ("localhost", "127.0.0.1", "::1")
            except ValueError:
                return False

        served_as = loopback_name(request.headers.get("host", ""))
        # A header sent more than once, or an empty one, is not a plain loopback name.
        client_hosts = request.headers.getlist("x-quantara-client-host")
        seen_by_proxy = all(loopback_name(value) for value in client_hosts)
        origin = request.headers.get("origin")
        forwarded = any(
            request.headers.get(h) for h in ("forwarded", "x-forwarded-for", "x-real-ip")
        )
        if not local or forwarded or not served_as or not seen_by_proxy:
            raise refuse
        if origin and origin not in settings.origins:
            raise refuse
        username = os.getenv("TEAM_USERNAME", "demo" if settings.demo_mode else "")
        try:
            token = store.start_session(username, auto=True)
        except KeyError:
            raise refuse from None  # only the account that already exists is ever used
        response.set_cookie(
            "quantara_session",
            token,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="strict",
            max_age=86400,
            path="/",
        )
        return username

    companion.install(app, store, jobs, owner)

    @app.post("/api/v1/auth/login")
    def login(body: Login, request: Request, response: Response):
        origin = request.headers.get("origin")
        if origin and origin not in settings.origins:
            raise HTTPException(403, "Origin not permitted")
        key = request.client.host if request.client else "unknown"
        limits[key] = [t for t in limits[key] if monotonic() - t < 60]
        if len(limits[key]) >= 10:
            raise HTTPException(429, "Too many login attempts; try again in a minute")
        limits[key].append(monotonic())
        try:
            token = store.login(body.username, body.password)
        except ValueError:
            raise HTTPException(401, "Invalid credentials") from None
        response.set_cookie(
            "quantara_session",
            token,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="strict",
            max_age=86400,
            path="/",
        )
        return {"username": body.username}

    @app.get("/api/v1/auth/me")
    def me(request: Request, response: Response):
        try:
            user = owner(request)
        except HTTPException as exc:
            if exc.status_code != 401 or not settings.auto_login:
                raise
            user = auto_sign_in(request, response)
        return {"username": user, "demo": settings.demo_mode}

    @app.post("/api/v1/auth/logout")
    def logout(request: Request, response: Response, user=Depends(owner)):
        token = request.cookies.get("quantara_session")
        if token:
            store.delete(
                "session", "session:" + sha256(token.encode()).hexdigest(), "system"
            )
        if settings.auto_login:
            # Remember the sign-out for this browser session, so auto sign-in does not undo it.
            # A normal login replaces this value; closing the browser forgets it.
            response.set_cookie(
                "quantara_session",
                SIGNED_OUT,
                httponly=True,
                secure=settings.cookie_secure,
                samesite="strict",
                path="/",
            )
        else:
            response.delete_cookie("quantara_session", path="/")
        return {"signed_out": True}

    @app.get("/health")
    @app.get("/api/v1/health")
    def health():
        ollama = False
        models = []
        if settings.llm_provider == "ollama":
            try:
                response = httpx.get(
                    settings.ollama_url + "/api/tags", timeout=1, trust_env=False
                )
                response.raise_for_status()
                models = [m["name"] for m in response.json().get("models", [])]
                ollama = settings.llm_model in models
            except (httpx.HTTPError, ValueError, KeyError):
                pass
        return {
            "status": "ok",
            "database": "ready",
            "provider": settings.llm_provider,
            "model": settings.llm_model,
            "model_ready": ollama,
            "installed_models": models,
            "context_tokens": settings.llm_context,
            "hosted_fallback": False,
        }

    @app.get("/api/v1/portfolios", response_model=list[PortfolioView])
    def portfolios(user=Depends(owner)):
        return [
            r | {"balance": accounting.ledger(Portfolio.model_validate(payload(r)))}
            for r in store.list("portfolio", user)
        ]

    @app.post("/api/v1/portfolios", response_model=PortfolioView)
    def portfolio(body: Portfolio, user=Depends(owner)):
        balance = accounting.ledger(body)
        return store.create("portfolio", user, body.model_dump(mode="json")) | {
            "balance": balance
        }

    @app.post(
        "/api/v1/portfolios/{identifier}/transactions", response_model=PortfolioView
    )
    def transactions(identifier: str, body: TransactionsInput, user=Depends(owner)):
        with store.edit("portfolio", identifier, user) as saved:
            value, _ = accounting.import_transactions(
                saved, [t.model_dump(mode="json") for t in body.transactions]
            )
            saved.update(value)
        value = store.get("portfolio", identifier, user)
        return value | {
            "balance": accounting.ledger(Portfolio.model_validate(payload(value)))
        }

    @app.post("/api/v1/portfolios/{identifier}/csv")
    async def transaction_csv(
        identifier: str, file: UploadFile = File(...), user=Depends(owner)
    ):
        data = await file.read(5_000_001)
        if len(data) > 5_000_000:
            raise HTTPException(413, "CSV limit is 5 MB")
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        for row in rows:
            for key in list(row):
                if row[key] == "":
                    del row[key]
        body = TransactionsInput.model_validate({"transactions": rows})
        return await run_in_threadpool(transactions, identifier, body, user)

    @app.get("/api/v1/market", response_model=list[MarketInfo])
    def datasets(user=Depends(owner)):
        result = []
        for record in store.list("dataset", user):
            d = Dataset.model_validate(payload(record))
            result.append(
                {
                    "id": record["id"],
                    **{
                        k: getattr(d, k)
                        for k in ("name", "interval", "source", "coverage", "fixture")
                    },
                    "symbols": sorted({b.symbol for b in d.bars}),
                    "start": d.bars[0].timestamp.isoformat(),
                    "end": d.bars[-1].timestamp.isoformat(),
                    "bars_count": len(d.bars),
                    "version": market.version(d),
                }
            )
        return result

    @app.post("/api/v1/market/import", response_model=MarketInfo)
    def dataset_import(body: Dataset, user=Depends(owner)):
        market.validate_sessions(body)
        market.aligned_prices(body)
        saved = store.create("dataset", user, body.model_dump(mode="json"))
        return next(d for d in datasets(user) if d["id"] == saved["id"])

    @app.get("/api/v1/market/{identifier}", response_model=DatasetView)
    def dataset_get(identifier: str, user=Depends(owner)):
        return store.get("dataset", identifier, user)

    @app.post("/api/v1/market/csv", response_model=MarketInfo)
    async def market_csv(
        file: UploadFile = File(...), options: str = Form(...), user=Depends(owner)
    ):
        data = await file.read(20_000_001)
        if len(data) > 20_000_000:
            raise HTTPException(413, "CSV limit is 20 MB")
        metadata = json.loads(options)
        bars = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        body = Dataset.model_validate({**metadata, "bars": bars})
        return await run_in_threadpool(dataset_import, body, user)

    @app.post("/api/v1/market/fetch", response_model=JobView)
    def market_fetch(body: MarketFetch, user=Depends(owner)):
        return jobs.submit("market", body.model_dump(mode="json"), user)

    @app.get("/api/v1/strategies", response_model=list[StrategyView])
    def strategies(user=Depends(owner)):
        return store.list("strategy", user)

    @app.post("/api/v1/strategies", response_model=StrategyView)
    def strategy(body: Strategy, user=Depends(owner)):
        return store.create("strategy", user, body.model_dump(mode="json"))

    @app.put("/api/v1/strategies/{identifier}", response_model=StrategyView)
    def update_strategy(identifier: str, body: Strategy, user=Depends(owner)):
        # Running accounts pin definitions; updates require a new strategy.
        if any(
            a["config"]["strategy_id"] == identifier for a in store.list("paper", user)
        ):
            raise ValueError(
                "This strategy is pinned by a paper account. Create a new version."
            )
        with store.edit("strategy", identifier, user) as saved:
            saved.update(body.model_dump(mode="json"))
        return store.get("strategy", identifier, user)

    def job_route(path, operation, model):
        def endpoint(body: model, user=Depends(owner)):
            return jobs.submit(operation, body.model_dump(mode="json"), user)

        app.post("/api/v1/" + path, response_model=JobView)(endpoint)

    for path, op, schema in [
        ("risk", "risk", RiskRequest),
        ("portfolios/optimize", "optimize", Optimize),
        ("backtests", "backtest", Backtest),
        ("cashflow", "cashflow", Cashflow),
        ("tax/research", "tax", TaxRequest),
        ("signals/import", "news", NewsImport),
        ("signals/evaluate", "news_impact", NewsImpact),
        ("signals/fetch", "news_fetch", NewsFetch),
        ("models/train", "train", TrainRequest),
        ("conversations/chat", "chat", Chat),
        ("quant/covariance", "covariance", CovarianceRequest),
        ("quant/distribution", "distribution", DistributionRequest),
        ("quant/cointegration", "cointegration", CointegrationRequest),
        ("quant/regime", "regime", RegimeRequest),
        ("quant/monte-carlo", "monte_carlo", MonteCarloRequest),
        ("quant/hrp", "hrp", HrpRequest),
        ("quant/adaptive-allocation", "adaptive_allocation", AdaptiveAllocationRequest),
        ("quant/regime-diagnostics", "regime_diagnostics", RegimeDiagnosticsRequest),
        ("bot/evaluate", "bot_eval", BotEvalRequest),
        ("research/forecast-compare", "forecast_compare", ForecastCompareRequest),
        ("research/attribution", "portfolio_attribution", AttributionRequest),
        ("research/anomalies", "anomaly_scan", AnomalyScanRequest),
        ("sources/sec", "sec_filings", SecFilingsRequest),
        ("sources/fred", "fred_series", FredSeriesRequest),
        ("sources/arxiv", "arxiv_papers", ArxivPapersRequest),
        ("sources/fundamentals", "fundamentals", FundamentalsRequest),
    ]:
        job_route(path, op, schema)

    @app.get("/api/v1/sources/presets", response_model=SourcePresets)
    def source_presets(user=Depends(owner)):
        return {"fred": data_sources.FRED_PRESETS, "built_in": BUILT_IN_SOURCES}

    # --- Research lab: frozen holdouts, journaled experiments, point-in-time audits (paper only)

    @app.post("/api/v1/research/pit-audit")
    def research_pit_audit(body: PitAuditRequest, user=Depends(owner)):
        dataset = services.dataset(body.dataset_id, user)
        return research_lab.pit_audit(dataset, store.list("news", user))

    @app.get("/api/v1/research/holdouts")
    def research_holdouts(user=Depends(owner)):
        return clean(store.list("holdout", user))

    @app.post("/api/v1/research/holdouts")
    def research_holdout_create(body: HoldoutCreate, user=Depends(owner)):
        return clean(research_lab.create_holdout(store, user, body))

    @app.get("/api/v1/research/experiments")
    def research_experiments(user=Depends(owner)):
        return clean(store.list("experiment", user))

    @app.get("/api/v1/research/experiments/{identifier}")
    def research_experiment_get(identifier: str, user=Depends(owner)):
        return clean(store.get("experiment", identifier, user))

    @app.post("/api/v1/research/experiments", response_model=JobView)
    def research_experiment_run(body: ExperimentRequest, user=Depends(owner)):
        return jobs.submit("experiment_run", body.model_dump(mode="json"), user)

    @app.post("/api/v1/research/experiments/compare")
    def research_experiment_compare(body: ExperimentCompareRequest, user=Depends(owner)):
        return research_lab.compare_experiments(store, user, body.experiment_ids)

    @app.get("/api/v1/backtests")
    def backtests(user=Depends(owner)):
        return clean(store.list("backtest", user))

    @app.get("/api/v1/backtests/{identifier}")
    def backtest_get(identifier: str, user=Depends(owner)):
        return clean(store.get("backtest", identifier, user))

    @app.get("/api/v1/backtests/{identifier}/trades.csv")
    def trades_csv(identifier: str, user=Depends(owner)):
        rows = store.get("backtest", identifier, user)["state"]["fills"]
        stream = io.StringIO()
        fieldnames = [
            "id",
            "order_id",
            "timestamp",
            "symbol",
            "side",
            "quantity",
            "price",
            "commission",
            "slippage_cost",
        ]
        if any("impact_bps" in row for row in rows):  # nonlinear-impact backtests only
            fieldnames.append("impact_bps")
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
        return Response(
            stream.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=trades.csv"},
        )

    @app.get("/api/v1/paper-accounts")
    def paper_accounts(user=Depends(owner)):
        return store.list("paper", user)

    @app.post("/api/v1/paper-accounts")
    def paper_create(body: PaperCreate, user=Depends(owner)):
        d = services.dataset(body.config.dataset_id, user)
        s = services.strategy(body.config.strategy_id, user)
        market.aligned_prices(d, s.symbols)
        market.validate_sessions(d)
        if body.mode == "replay":
            simulation.execution_groups(d, body.config)
        elif body.config.start or body.config.end or body.config.evaluation != "full":
            raise ValueError(
                "Forward accounts use arriving bars; date ranges and test partitions apply to replay only"
            )
        if body.mode == "forward" and d.fixture:
            raise ValueError("Forward paper accounts require a real provider dataset")
        if body.mode == "forward" and "adjusted" in d.source:
            raise ValueError(
                "Forward execution requires raw bars and explicit corporate actions"
            )
        state = simulation.initial_state(body.config.capital)
        if body.mode == "forward":
            if len(
                market.completed_bars(d.bars, d.interval, datetime.now(timezone.utc))
            ) != len(d.bars):
                raise ValueError(
                    "Forward warmup must contain only completed market bars"
                )
            ts, bars = simulation.groups(d)[-1]
            simulation.advance(
                state,
                ts,
                bars,
                market.aligned_prices(d, s.symbols),
                s,
                body.config,
                d.actions,
                store.list("news", user),
                services.policy(s, user),
                risk=risk_gate.policy_for(body),
                mode="forward",
            )
        record = {
            "name": body.name,
            "config": body.config.model_dump(mode="json"),
            "mode": body.mode,
            "feed": body.feed,
            "state": state,
            "status": "created",
            "stale": False,
            "created_at": now(),
            "last_feed_timestamp": state["last_timestamp"],
        }
        if body.risk_policy:  # plain paper accounts keep their original record shape
            record["risk_policy"] = body.risk_policy.model_dump(mode="json")
        if body.supervisor_policy:  # likewise only when the owner opted in
            record["supervisor_policy"] = body.supervisor_policy.model_dump(mode="json")
        return store.create("paper", user, record)

    @app.post("/api/v1/paper-accounts/{identifier}/control")
    def control(identifier: str, body: PaperControl, user=Depends(owner)):
        transitions = {
            "start": ("created", "running"),
            "pause": ("running", "paused"),
            "resume": ("paused", "running"),
            "stop": (None, "stopped"),
        }
        before, after = transitions[body.action]
        with store.edit("paper", identifier, user) as saved:
            if saved["status"] == "stopped" or (before and saved["status"] != before):
                raise ValueError("Invalid paper lifecycle transition")
            saved["status"] = after
            if after == "stopped":
                for order in saved["state"]["orders"]:
                    if order["status"] in ("pending", "partial"):
                        order["status"] = "cancelled"
        return store.get("paper", identifier, user)

    @app.post("/api/v1/paper-accounts/{identifier}/step", response_model=JobView)
    def step(identifier: str, body: PaperStep, user=Depends(owner)):
        account = store.get("paper", identifier, user)
        if account["mode"] != "replay":
            raise ValueError("Use poll for forward accounts")
        return jobs.submit(
            "paper_step", {"paper_id": identifier, "bars": body.bars}, user
        )

    @app.post("/api/v1/paper-accounts/{identifier}/reset-breaker")
    def reset_breaker(identifier: str, user=Depends(owner)):
        """Explicitly re-arm a halted circuit breaker; the reset is audited on the timeline."""
        with store.edit("paper", identifier, user, with_session=True) as (saved, session):
            # Replace the nested state so the in-place reset is always persisted.
            saved["state"] = deepcopy(saved["state"])
            audit = risk_gate.reset_breaker(saved, datetime.now(timezone.utc))
            timeline.append(
                session,
                user,
                f"paper_breaker_reset:{identifier}:{audit['resets']}",
                "action",
                (
                    f"Circuit breaker reset on paper account {saved.get('name', identifier)}. "
                    f"Breaker high-water mark rebased to {audit['breaker_hwm']}; "
                    f"lifetime reporting high-water mark stays {audit['reporting_hwm']}. "
                    "New buys may resume; this is a virtual account."
                ),
                {
                    "operation": "paper_breaker_reset",
                    "paper_id": identifier,
                    "reset_at": str(audit["reset_at"]),
                    "breaker_hwm": audit["breaker_hwm"],
                    "reporting_hwm": audit["reporting_hwm"],
                    "resets": audit["resets"],
                },
            )
        return store.get("paper", identifier, user)

    @app.post("/api/v1/paper-accounts/{identifier}/kill-switch")
    def kill_switch(identifier: str, body: KillSwitchRequest, user=Depends(owner)):
        """Operator kill switch: cancels open buys and blocks new ones; pending sells still fill."""
        with store.edit("paper", identifier, user, with_session=True) as (saved, session):
            stamp = now()
            saved["kill_switch"] = body.active
            saved["kill_switch_reason"] = body.reason if body.active else None
            saved["kill_switch_at"] = stamp
            cancelled = 0
            if body.active and isinstance((saved.get("state") or {}).get("orders"), list):
                # Replace the nested state so the in-place cancellation is always persisted.
                saved["state"] = deepcopy(saved["state"])
                cancelled = risk_gate.cancel_pending_buys(
                    saved["state"], datetime.now(timezone.utc), f"Kill switch: {body.reason}"
                )
                if not risk_gate.policy_for(saved):
                    # Re-pursue the held-back target once the switch is released.
                    saved["state"]["kill_resync"] = True
            name = saved.get("name", identifier)
            text = (
                f"Kill switch engaged on paper bot {name}: {body.reason}. "
                f"{cancelled} open buy order(s) cancelled and new buys are blocked; "
                "pending sells still execute. This is a virtual account."
                if body.active
                else f"Kill switch released on paper bot {name}. New buys may resume; "
                "this is a virtual account."
            )
            timeline.append(
                session,
                user,
                timeline.stable_key(
                    user, "paper_kill_switch", identifier, str(body.active), stamp
                ),
                "watch",
                text,
                {
                    "operation": "paper_kill_switch",
                    "paper_id": identifier,
                    "active": body.active,
                    "reason": saved["kill_switch_reason"],
                    "buys_cancelled": cancelled,
                    "at": stamp,
                },
            )
        return store.get("paper", identifier, user)

    @app.post("/api/v1/paper-accounts/{identifier}/poll", response_model=JobView)
    def poll(identifier: str, user=Depends(owner)):
        store.get("paper", identifier, user)
        return jobs.submit("paper_poll", {"paper_id": identifier}, user)

    @app.post("/api/v1/paper-accounts/{identifier}/review", response_model=JobView)
    def review(identifier: str, user=Depends(owner)):
        """Queue one Qwen supervisor review (shadow unless the account opted into enforce)."""
        store.get("paper", identifier, user)
        if review_busy(user, identifier):
            raise HTTPException(409, "A supervisor review is already running; try again shortly")
        return jobs.submit("bot_review", {"paper_id": identifier, "trigger": "manual"}, user)

    @app.delete("/api/v1/paper-accounts/{identifier}")
    def paper_delete(identifier: str, user=Depends(owner)):
        """Remove a paper account; a running bot must be paused or stopped first."""
        account = store.get("paper", identifier, user)
        if account.get("status") == "running":
            raise HTTPException(400, "Pause or stop the paper bot before removing it")
        store.delete("paper", identifier, user)
        return {"deleted": identifier}

    @app.get("/api/v1/paper-accounts/{identifier}/shadow-eval")
    def shadow_eval(identifier: str, user=Depends(owner)):
        """Counterfactual: the logged Qwen shadow verdicts against the 0 ms deadband rule."""
        account = store.get("paper", identifier, user)
        logged = list(account.get("supervisor_verdicts") or [])
        verdicts = [
            v for v in logged
            if isinstance(v, dict) and v.get("verdict") in ("approve", "hold", "reduce")
        ]
        equity_series = list((account.get("state") or {}).get("equity") or [])
        policy = risk_gate.policy_for(account) or {}
        if not isinstance(policy, dict):
            policy = policy.model_dump(mode="json")
        deadband = float(policy.get("rebalance_band") or 0.02)
        # The recorded equity curve gives the bar stamps and the observed net-of-cost returns.
        points = []
        for point in equity_series:
            if not isinstance(point, dict) or not isinstance(point.get("equity"), (int, float)):
                continue
            try:
                datetime.fromisoformat(str(point.get("timestamp")))
            except ValueError:
                continue
            points.append(point)
        returns = [
            (float(b["equity"]) / float(a["equity"]) - 1) if float(a["equity"]) > 0 else 0.0
            for a, b in zip(points, points[1:])
        ]
        stamps = [{"timestamp": p["timestamp"]} for p in points] or [
            {"timestamp": account.get("created_at") or "1970-01-01T00:00:00+00:00"}
        ]
        comparison = bot_agent.compare_shadow_vs_deadband(
            verdicts, stamps, returns, deadband=deadband
        )
        return clean(
            {
                "paper_id": identifier,
                "verdicts_total": len(logged),
                "equity_points": len(points),
                **comparison,
            }
        )

    @app.get("/api/v1/reports")
    def reports(user=Depends(owner)):
        return clean(store.list("report", user))

    # --- Interactive Brokers (Client Portal Gateway): every order needs the owner's approval

    def broker_call(action):
        """Map broker workflow errors to HTTP: 400 refused by a safety check or invalid,
        409 wrong order state, 502 gateway failure. Missing records stay 404."""
        try:
            return clean(action())
        except broker_ibkr.OrderStateError as exc:
            raise HTTPException(409, str(exc)) from None
        except broker_ibkr.GatewayError as exc:
            raise HTTPException(502, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/v1/broker/status")
    def broker_status(user=Depends(owner)):
        client = _ibkr_client(app)
        return {
            "gateway": client.auth_status(),
            "gateway_url": client.base_url,
            "live_env_enabled": settings.ibkr_live_enabled,
            "config": broker_ibkr.get_config(store, user),
        }

    @app.get("/api/v1/broker/snapshot")
    def broker_snapshot(user=Depends(owner)):
        return clean(
            broker_ibkr.snapshot(
                store, user, _ibkr_client(app), live_env_enabled=settings.ibkr_live_enabled
            )
        )

    @app.put("/api/v1/broker/config")
    def broker_config(body: BrokerConfigUpdate, user=Depends(interactive_owner)):
        return broker_call(lambda: broker_ibkr.update_config(store, user, body))

    @app.get("/api/v1/broker/orders")
    def broker_orders(user=Depends(owner)):
        return clean(broker_ibkr.list_orders(store, user))

    @app.post("/api/v1/broker/orders/propose")
    def broker_propose(body: BrokerOrderProposalRequest, user=Depends(interactive_owner)):
        return broker_call(
            lambda: broker_ibkr.propose_order(
                store, user, body, live_env_enabled=settings.ibkr_live_enabled
            )
        )

    @app.post("/api/v1/broker/orders/{identifier}/approve")
    def broker_approve(
        identifier: str,
        request: Request,
        body: BrokerApproveRequest | None = Body(default=None),
        user=Depends(interactive_owner),
    ):
        """Send an approved order to IBKR. A live order also needs the owner's password."""
        body = body or BrokerApproveRequest()
        order = store.get("broker_order", identifier, user)  # KeyError -> 404 for others
        config = broker_ibkr.get_config(store, user)
        if "live" in (config.get("environment"), order.get("environment")):
            key = "approve:" + (request.client.host if request.client else "unknown")
            limits[key] = [t for t in limits[key] if monotonic() - t < 60]
            if len(limits[key]) >= 10:
                raise HTTPException(429, "Too many approval attempts; try again in a minute")
            if not body.password or not store.verify_user(user, body.password):
                limits[key].append(monotonic())
                raise HTTPException(
                    403, "Approving a live IBKR order requires your Quantara password."
                )
        return broker_call(
            lambda: broker_ibkr.approve_order(
                store,
                user,
                identifier,
                _ibkr_client(app),
                live_env_enabled=settings.ibkr_live_enabled,
                expected_account_id=body.expected_account_id,
                expected_environment=body.expected_environment,
                confirm_warnings=body.confirm_warnings,
            )
        )

    @app.post("/api/v1/broker/orders/{identifier}/dismiss")
    def broker_dismiss(identifier: str, user=Depends(interactive_owner)):
        return broker_call(lambda: broker_ibkr.dismiss_order(store, user, identifier))

    @app.post("/api/v1/broker/orders/{identifier}/cancel")
    def broker_cancel(identifier: str, user=Depends(interactive_owner)):
        return broker_call(
            lambda: broker_ibkr.cancel_order(store, user, identifier, _ibkr_client(app))
        )

    @app.post("/api/v1/broker/kill-switch")
    def broker_kill_switch(body: BrokerKillSwitchRequest, user=Depends(interactive_owner)):
        return broker_call(
            lambda: broker_ibkr.set_kill_switch(
                store, user, body.active, body.reason, _ibkr_client(app)
            )
        )

    @app.post("/api/v1/broker/rebalance-plan")
    def broker_rebalance_plan(body: BrokerRebalancePlanRequest, user=Depends(owner)):
        """Plan orders toward target weights; reads IBKR balances and positions, places nothing."""
        return broker_call(
            lambda: broker_ibkr.build_rebalance_plan(
                store, user, body, _ibkr_client(app), live_env_enabled=settings.ibkr_live_enabled
            )
        )

    @app.post("/api/v1/broker/rebalance-plan/stage")
    def broker_stage_plan(body: BrokerStagePlanRequest, user=Depends(interactive_owner)):
        """Record reviewed plan legs as pending_approval orders; never contacts IBKR."""
        return broker_call(
            lambda: broker_ibkr.stage_rebalance_plan(
                store, user, body, live_env_enabled=settings.ibkr_live_enabled
            )
        )

    @app.post("/api/v1/broker/sync")
    def broker_sync(user=Depends(owner)):
        """Reconcile working orders with IBKR fills and measure implementation shortfall."""
        return broker_call(lambda: broker_ibkr.sync_orders(store, user, _ibkr_client(app)))

    @app.get("/api/v1/cashflow/transactions")
    def cashbook(user=Depends(owner)):
        try:
            return store.get("cashbook", "cashbook:" + user, user)
        except KeyError:
            return {"transactions": []}

    def save_cashbook(transactions, user):
        old = cashbook(user)["transactions"]
        records = {t["external_id"]: t for t in old}
        for raw in transactions:
            t = CashTransaction.model_validate(raw).model_dump(mode="json")
            if t["external_id"] in records and records[t["external_id"]] != t:
                raise ValueError(
                    "Cash transaction ID conflicts with an existing record"
                )
            records[t["external_id"]] = t
        value = {"transactions": sorted(records.values(), key=lambda t: t["timestamp"])}
        try:
            with store.edit("cashbook", "cashbook:" + user, user) as saved:
                saved.update(value)
        except KeyError:
            store.create("cashbook", user, value, "cashbook:" + user)
        return value

    @app.post("/api/v1/cashflow/csv")
    async def cash_csv(file: UploadFile = File(...), user=Depends(owner)):
        data = await file.read(5_000_001)
        if len(data) > 5_000_000:
            raise HTTPException(413, "CSV limit is 5 MB")
        tx = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        return await run_in_threadpool(save_cashbook, tx, user)

    @app.post("/api/v1/cashflow/demo")
    def cash_demo(user=Depends(owner)):
        if not settings.demo_mode:
            raise HTTPException(403, "Demo fixtures are disabled")
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        tx = [
            {
                "external_id": "fixture-cash-" + str(i),
                "timestamp": (start + timedelta(days=i)).isoformat(),
                "amount": 3000 if i % 30 == 0 else -40,
                "category": "salary" if i % 30 == 0 else "spending",
                "currency": "CAD",
            }
            for i in range(180)
        ]
        return save_cashbook(tx, user)

    @app.post("/api/v1/cashflow/plaid/link-token")
    def plaid_link(user=Depends(owner)):
        from .plaid import link_token

        return {"link_token": link_token(user), "environment": "sandbox"}

    @app.post("/api/v1/cashflow/plaid/exchange")
    def plaid_exchange(body: PlaidExchange, user=Depends(owner)):
        from .plaid import exchange

        return exchange(body.public_token, store, user)

    @app.post("/api/v1/cashflow/plaid/{identifier}/sync")
    def plaid_sync(identifier: str, user=Depends(owner)):
        from .plaid import sync

        return sync(identifier, store, user)

    @app.get("/api/v1/reports/{identifier}/tax.csv")
    def tax_csv(identifier: str, user=Depends(owner)):
        result = store.get("report", identifier, user)["result"]
        if "dispositions" not in result:
            raise ValueError("This report is not a tax research result")
        stream = io.StringIO()
        columns = [
            "external_id",
            "timestamp",
            "symbol",
            "quantity",
            "proceeds_cad",
            "allocated_acb_cad",
            "gain_cad",
            "allowable_loss_cad",
            "denied_loss_cad",
            "status",
        ]
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in result["dispositions"]:
            check = row.get("superficial_loss", {})
            writer.writerow(
                {k: row.get(k) for k in columns[:8]}
                | {
                    "denied_loss_cad": check.get("denied_loss_cad", 0),
                    "status": check.get("status", "final"),
                }
            )
        return Response(
            stream.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=tax-research.csv"},
        )

    @app.post("/api/v1/signals/csv", response_model=JobView)
    async def signals_csv(
        file: UploadFile = File(...),
        options: str = Form('{"method":"baseline"}'),
        user=Depends(owner),
    ):
        data = await file.read(10_000_001)
        if len(data) > 10_000_000:
            raise HTTPException(413, "CSV limit is 10 MB")
        items = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        for item in items:
            item["symbols"] = item["symbols"].split(",")
        request = NewsImport.model_validate({**json.loads(options), "items": items})
        return jobs.submit("news", request.model_dump(mode="json"), user)

    @app.get("/api/v1/signals")
    def signals(user=Depends(owner)):
        return store.list("news", user)

    @app.get("/api/v1/models")
    def models(user=Depends(owner)):
        return store.list("model", user)

    @app.get("/api/v1/conversations")
    def conversations(user=Depends(owner)):
        return store.list("conversation", user)

    @app.get("/api/v1/conversations/{identifier}")
    def conversation(identifier: str, user=Depends(owner)):
        return store.get("conversation", identifier, user)

    @app.get("/api/v1/documents")
    def documents(user=Depends(owner)):
        return store.list("document", user)

    @app.post("/api/v1/documents")
    def document(body: DocumentInput, user=Depends(owner)):
        return store.create("document", user, body.model_dump(mode="json"))

    @app.post("/api/v1/documents/pdf")
    async def document_pdf(file: UploadFile = File(...), user=Depends(owner)):
        from pypdf import PdfReader

        data = await file.read(10_000_001)
        if len(data) > 10_000_000:
            raise HTTPException(413, "PDF limit is 10 MB")
        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > 300:
            raise ValueError("PDF exceeds 300-page limit")
        imported = []
        for i, page in enumerate(reader.pages):
            text = page.extract_text()
            if text and text.strip():
                imported.append(
                    document(
                        DocumentInput(
                            name=file.filename or "Research PDF", text=text, page=i + 1
                        ),
                        user,
                    )
                )
        if not imported:
            raise ValueError("No extractable text. OCR the document before importing.")
        return {"pages": imported}

    @app.post("/api/v1/documents/reindex", response_model=JobView)
    def reindex(user=Depends(owner)):
        return jobs.submit("reindex", {}, user)

    @app.get("/api/v1/settings")
    def preferences(user=Depends(owner)):
        try:
            return store.get("settings", "settings:" + user, user)
        except KeyError:
            return {"watchlist": [], "theme": "light"}

    @app.put("/api/v1/settings")
    def set_preferences(body: SettingsInput, user=Depends(owner)):
        ident = "settings:" + user
        try:
            with store.edit("settings", ident, user) as saved:
                values = body.model_dump()
                if "theme" not in body.model_fields_set:
                    # The default applies to accounts that never chose; a saved choice is kept.
                    values.pop("theme")
                saved.update(values)
        except KeyError:
            store.create("settings", user, body.model_dump(), ident)
        return preferences(user)

    @app.get("/api/v1/jobs", response_model=list[JobView])
    def job_list(include_results: bool = True, user=Depends(owner)):
        records = store.list("job", user)
        if not include_results:
            return [dict(job, result=None, details=job.get("details", {}) if job["status"] in ("running", "queued") else {}) for job in records]
        return records

    @app.get("/api/v1/jobs/{identifier}", response_model=JobView)
    def job_get(identifier: str, user=Depends(owner)):
        return clean(store.get("job", identifier, user))

    @app.post("/api/v1/jobs/{identifier}/cancel", response_model=JobView)
    def cancel(identifier: str, user=Depends(owner)):
        with store.edit("job", identifier, user) as saved:
            if saved["status"] not in ("running", "queued"):
                raise ValueError("Only pending jobs can be cancelled")
            saved.update(status="cancelled", message="Cancelled", updated_at=now())
        return store.get("job", identifier, user)

    @app.post("/api/v1/jobs/{identifier}/retry", response_model=JobView)
    def retry(identifier: str, user=Depends(owner)):
        return jobs.retry(identifier, user)

    @app.get("/api/v1/jobs/{identifier}/events")
    async def events(identifier: str, include_results: bool = True, user=Depends(owner)):
        store.get("job", identifier, user)

        async def stream():
            last = None
            sent = monotonic()
            while True:
                job = clean(await run_in_threadpool(store.get, "job", identifier, user))
                if not include_results:
                    job["result"] = None
                    if job["status"] not in ("queued", "running"):
                        job["details"] = {}
                encoded = json.dumps(job)
                if encoded != last:
                    yield "data: " + encoded + "\n\n"
                    last, sent = encoded, monotonic()
                elif monotonic() - sent >= SSE_HEARTBEAT_S:
                    yield SSE_HEARTBEAT
                    sent = monotonic()
                if job["status"] in ("complete", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.5)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/v1/telemetry")
    def telemetry_snapshot(_user=Depends(owner)):
        """Process timing metrics: HTTP spans by route template and event-loop lag."""
        return telemetry.snapshot_metrics()

    @app.post("/api/v1/demo")
    def demo(user=Depends(owner)):
        if not settings.demo_mode:
            raise HTTPException(403, "Demo fixtures are disabled")
        existing = [
            d for d in store.list("dataset", user) if d["source"] == "fixture:seed42:v1"
        ]
        dataset = (
            existing[0]
            if existing
            else store.create("dataset", user, market.fixture().model_dump(mode="json"))
        )
        saved_portfolios = store.list("portfolio", user)
        if not saved_portfolios:
            body = Portfolio.model_validate(
                {
                    "name": "Research portfolio",
                    "transactions": [
                        {
                            "external_id": "demo-deposit",
                            "timestamp": "2024-01-02T14:30:00Z",
                            "type": "deposit",
                            "amount": 100000,
                        },
                        {
                            "external_id": "demo-aapl",
                            "timestamp": "2024-01-03T14:30:00Z",
                            "type": "buy",
                            "symbol": "AAPL",
                            "quantity": 100,
                            "price": 180,
                            "fx_cad": 1.34,
                        },
                        {
                            "external_id": "demo-msft",
                            "timestamp": "2024-01-03T14:30:00Z",
                            "type": "buy",
                            "symbol": "MSFT",
                            "quantity": 50,
                            "price": 370,
                            "fx_cad": 1.34,
                        },
                    ],
                }
            )
            p = portfolio(body, user)
        else:
            p = saved_portfolios[0]
        saved_strategies = store.list("strategy", user)
        s = (
            saved_strategies[0]
            if saved_strategies
            else strategy(
                Strategy(name="Balanced buy and hold", symbols=["AAPL", "MSFT"]), user
            )
        )
        return {
            "dataset_id": dataset["id"],
            "portfolio_id": p["id"],
            "strategy_id": s["id"],
            "fixture": True,
        }

    # Compatibility adapters use the same authenticated, local-provider path.
    @app.post("/chat", response_model=JobView)
    def legacy_chat(body: Chat, user=Depends(owner)):
        return jobs.submit("chat", body.model_dump(mode="json"), user)

    @app.get("/")
    def root():
        return {
            "application": "Quantara",
            "docs": "/docs",
            "frontend": "http://localhost:3000",
        }

    return app
