from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Number = Annotated[float, Field(allow_inf_nan=False)]
Positive = Annotated[Number, Field(gt=0)]
Nonnegative = Annotated[Number, Field(ge=0)]
Symbol = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9.\-]{0,14}$")]
OptimizeMethod = Literal[
    "equal_weight",
    "mean_variance",
    "min_volatility",
    "risk_parity",
    "black_litterman",
    "cvar",
]
# Strategies may also rebalance with hierarchical risk parity (computed in simulation.py).
Method = Literal[OptimizeMethod, "hrp"]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Schema):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class Bar(Schema):
    timestamp: datetime
    symbol: Symbol
    open: Positive
    high: Positive
    low: Positive
    close: Positive
    volume: Nonnegative

    @field_validator("timestamp")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("Bar timestamp must include a timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def ohlc(self):
        if (
            not self.low
            <= min(self.open, self.close)
            <= max(self.open, self.close)
            <= self.high
        ):
            raise ValueError("Invalid OHLC bounds")
        return self


class CorporateAction(Schema):
    timestamp: datetime
    symbol: Symbol
    type: Literal["split", "dividend"]
    amount: Positive

    @field_validator("timestamp")
    @classmethod
    def aware(cls, value):
        return Bar.aware(value)


class Dataset(Schema):
    name: str = Field(min_length=1, max_length=120)
    interval: Literal["1d", "1m", "5m"] = "1d"
    source: str = Field(min_length=1, max_length=100)
    coverage: str = Field(min_length=1, max_length=500)
    fixture: bool = False
    bars: list[Bar] = Field(min_length=3, max_length=200000)
    actions: list[CorporateAction] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique(self):
        keys = [(b.timestamp, b.symbol) for b in self.bars]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate symbol/timestamp bars")
        self.bars.sort(key=lambda b: (b.timestamp, b.symbol))
        action_keys = [(a.timestamp, a.symbol, a.type) for a in self.actions]
        if len(set(action_keys)) != len(action_keys):
            raise ValueError("Duplicate or conflicting corporate actions")
        if set(a.symbol for a in self.actions) - set(b.symbol for b in self.bars):
            raise ValueError("Corporate-action symbols must have price history")
        self.actions.sort(key=lambda a: (a.timestamp, a.type != "split", a.symbol))
        return self


class MarketFetch(Schema):
    symbols: list[Symbol] = Field(min_length=1, max_length=30)
    start: datetime
    end: datetime
    interval: Literal["1d", "1m", "5m"] = "1d"
    provider: Literal["yahoo", "alpaca"] = "yahoo"

    @model_validator(mode="after")
    def range(self):
        if self.start >= self.end:
            raise ValueError("start must precede end")
        return self


class Transaction(Schema):
    external_id: str = Field(min_length=1, max_length=150)
    timestamp: datetime
    type: Literal[
        "deposit", "withdrawal", "buy", "sell", "dividend", "split", "adjustment"
    ]
    symbol: Symbol | None = None
    quantity: Nonnegative = 0
    price: Nonnegative = 0
    amount: Number = 0
    fee: Nonnegative = 0
    fx_cad: Positive | None = None
    currency: Literal["USD", "CAD"] = "USD"
    account: str = "main"
    account_type: Literal["taxable", "registered"] = "taxable"
    affiliated: bool = False

    @field_validator("timestamp")
    @classmethod
    def aware(cls, value):
        return Bar.aware(value)

    @model_validator(mode="after")
    def trading(self):
        if (
            self.type in ("buy", "sell", "split", "dividend", "adjustment")
            and not self.symbol
        ):
            raise ValueError("A symbol is required")
        if self.type in ("buy", "sell", "split") and self.quantity <= 0:
            raise ValueError("A positive quantity is required")
        if self.type in ("buy", "sell") and self.price <= 0:
            raise ValueError("A positive price is required")
        if self.type in ("deposit", "withdrawal") and self.amount <= 0:
            raise ValueError("A positive cash amount is required")
        return self


class Portfolio(Schema):
    name: str = Field(min_length=1, max_length=120)
    currency: Literal["USD", "CAD"] = "USD"
    transactions: list[Transaction] = Field(default_factory=list, max_length=20000)


class SettingsInput(Schema):
    watchlist: list[Symbol] = Field(default_factory=list, max_length=30)
    theme: Literal["light", "dark"] = "light"


class Optimize(Schema):
    dataset_id: str
    method: OptimizeMethod = "equal_weight"
    holdings: dict[Symbol, Nonnegative] = Field(default_factory=dict)
    max_weight: Positive = Field(default=1, le=1)
    rf: Number = 0.02
    allow_short: bool = False
    views: dict[Symbol, Number] = Field(default_factory=dict)
    confidence: Positive = Field(default=0.5, lt=1)
    risk_aversion: Positive = 2.5


class Strategy(Schema):
    name: str = Field(min_length=1, max_length=120)
    type: Literal[
        "buy_hold",
        "sma",
        "rsi",
        "momentum",
        "rebalance",
        "sentiment",
        "rl",
        "momentum_12_1",
        "reversal_5d",
        "tsmom",
        "random_control",
    ] = "buy_hold"
    symbols: list[Symbol] = Field(min_length=1, max_length=30)
    fast: int = Field(default=10, ge=2, le=1000)
    slow: int = Field(default=30, ge=3, le=2000)
    rsi_buy: Number = Field(default=30, ge=0, le=100)
    rsi_sell: Number = Field(default=70, ge=0, le=100)
    rebalance_every: int = Field(default=20, ge=1, le=10000)
    method: Method = "equal_weight"
    limit_offset_bps: Nonnegative | None = Field(default=None, le=1000)
    sentiment_threshold: Number = Field(default=0.2, ge=-1, le=1)
    model_id: str | None = None
    # Dual-momentum cash filter for momentum_12_1: hold a top-k name only if its 12-1 return > 0.
    absolute_filter: bool = False
    # Names held by cross-sectional strategies; None means max(1, len(symbols) // 2).
    top_k: int | None = Field(default=None, ge=1, le=30)
    # Annualized volatility target per sleeve for tsmom.
    target_vol: Positive = Field(default=0.12, le=2.0)
    # Seed for the random_control baseline.
    seed: int = Field(default=42, ge=0, le=2147483647)

    @model_validator(mode="after")
    def rules(self):
        if self.fast >= self.slow or self.rsi_buy >= self.rsi_sell:
            raise ValueError("fast must be below slow and rsi_buy below rsi_sell")
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("Symbols must be unique")
        if self.type == "rebalance" and self.method == "black_litterman":
            raise ValueError(
                "Black-Litterman requires explicit views; use the optimization interface"
            )
        if self.type == "rl" and not self.model_id:
            raise ValueError("RL strategies require a model_id")
        return self


class RiskPolicy(Schema):
    """Pre-trade caps and a drawdown circuit breaker for simulated (virtual) trading."""

    max_weight: Positive = Field(default=1.0, le=1.0)
    gross_cap: Positive = Field(default=1.0, le=1.0)
    turnover_limit: Nonnegative | None = Field(default=None, le=2.0)
    rebalance_band: Nonnegative = Field(default=0.0, le=0.5)
    d_reduce: Positive = Field(default=0.05, lt=1.0)
    d_halt: Positive = Field(default=0.10, lt=1.0)
    reduce_scale: Positive = Field(default=0.50, le=1.0)
    recover_ratio: Positive = Field(default=0.50, lt=1.0)
    daily_loss_limit: Positive = Field(default=0.03, lt=1.0)
    flatten_on_halt: bool = True
    replay_reset_policy: Literal["none", "cooldown_bars"] = "none"
    cooldown_bars: int = Field(default=20, ge=1, le=500)

    @model_validator(mode="after")
    def thresholds(self):
        if self.d_reduce >= self.d_halt:
            raise ValueError("d_reduce must be below d_halt")
        if not (0 < self.max_weight <= 1 and 0 < self.gross_cap <= 1):
            raise ValueError("max_weight and gross_cap must be in (0, 1]")
        return self


ImpactModel = Literal["fixed", "almgren"]


class Backtest(Schema):
    dataset_id: str
    strategy_id: str
    capital: Positive = 100000
    commission: Nonnegative = 0
    slippage_bps: Nonnegative = Field(default=5, le=1000)
    spread_bps: Nonnegative = Field(default=0, le=1000)
    participation: Positive = Field(default=0.01, le=1)
    benchmark: Symbol = "SPY"
    start: datetime | None = None
    end: datetime | None = None
    train_fraction: Positive = Field(default=0.6, lt=1)
    validation_fraction: Positive = Field(default=0.2, lt=1)
    evaluation: Literal["full", "train", "validation", "test", "walk_forward"] = "full"
    risk_policy: RiskPolicy | None = None
    # Annual risk-free interest on idle cash, accrued per calendar day between bars. Off by default.
    cash_yield: Nonnegative = Field(default=0.0, le=0.25)
    # "fixed": flat slippage plus half-spread (legacy). "almgren": adds the Almgren et al. (2005)
    # nonlinear permanent and temporary impact on causal trailing volatility and volume.
    impact_model: ImpactModel = "fixed"

    @model_validator(mode="after")
    def splits(self):
        if self.train_fraction + self.validation_fraction >= 1:
            raise ValueError("A held-out test period is required")
        if self.start and self.end and self.start >= self.end:
            raise ValueError("start must precede end")
        for value in (self.start, self.end):
            if value and value.tzinfo is None:
                raise ValueError("Date boundaries need timezones")
        return self


class BotEvalRequest(Schema):
    """Read-only costed baseline and walk-forward evaluation of one saved strategy."""

    dataset_id: str
    strategy_id: str
    capital: Positive = 100000
    commission: Nonnegative = 0
    slippage_bps: Nonnegative = Field(default=5, le=1000)
    spread_bps: Nonnegative = Field(default=0, le=1000)
    participation: Positive = Field(default=0.01, le=1)
    benchmark: Symbol = "SPY"
    start: datetime | None = None
    end: datetime | None = None
    risk_policy: RiskPolicy | None = None
    cash_yield: Nonnegative = Field(default=0.0, le=0.25)
    impact_model: ImpactModel = "fixed"
    include_baselines: bool = True
    # Strategy parameter overrides, e.g. [{"rebalance_every": 10}, {"rebalance_every": 20}].
    parameter_grid: list[dict] | None = Field(default=None, max_length=16)
    purge_bars: int = Field(default=5, ge=0, le=60)
    embargo_bars: int = Field(default=5, ge=0, le=60)
    seed: int = Field(default=42, ge=0, le=2147483647)

    @model_validator(mode="after")
    def window(self):
        if self.start and self.end and self.start >= self.end:
            raise ValueError("start must precede end")
        for value in (self.start, self.end):
            if value and value.tzinfo is None:
                raise ValueError("Date boundaries need timezones")
        return self


class HoldoutCreate(Schema):
    """Seal the tail of a saved dataset as a frozen holdout for later one-shot evaluation."""

    name: str = Field(min_length=2, max_length=120)
    dataset_id: str
    holdout_start: datetime
    purge_bars: int = Field(default=5, ge=0, le=60)
    embargo_bars: int = Field(default=5, ge=0, le=60)
    notes: str = Field(default="", max_length=600)

    @field_validator("holdout_start")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("holdout_start must include a timezone")
        return value.astimezone(timezone.utc)


CostLevel = Annotated[float, Field(ge=0, le=500, allow_inf_nan=False)]


class ExperimentRequest(Schema):
    """One journaled, reproducible research experiment (paper-only, never a live order)."""

    name: str = Field(min_length=2, max_length=140)
    hypothesis: str = Field(min_length=5, max_length=600)
    dataset_id: str
    strategy_id: str
    holdout_id: str | None = None
    split_mode: Literal["dev", "holdout", "full"] = "dev"
    confirm_unseal: bool = False
    allow_repeek: bool = False
    capital: Positive = 100000
    commission: Nonnegative = 0
    slippage_bps: Nonnegative = Field(default=5, le=1000)
    spread_bps: Nonnegative = Field(default=2, le=1000)
    participation: Positive = Field(default=0.01, le=1)
    cash_yield: Nonnegative = Field(default=0.0, le=0.25)
    impact_model: ImpactModel = "fixed"
    benchmark: Symbol = "SPY"
    risk_policy: RiskPolicy | None = None
    parameter_grid: list[dict] | None = Field(default=None, max_length=16)
    purge_bars: int = Field(default=5, ge=0, le=60)
    embargo_bars: int = Field(default=5, ge=0, le=60)
    # One-way cost levels (bps of traded notional) for the sensitivity sweep.
    cost_sweep_bps: list[CostLevel] | None = Field(default=None, max_length=6)
    seed: int = Field(default=42, ge=0, le=2147483647)


class ExperimentCompareRequest(Schema):
    experiment_ids: list[str] = Field(min_length=2, max_length=10)


class PitAuditRequest(Schema):
    dataset_id: str


class SupervisorPolicy(Schema):
    """Opt-in Qwen supervisor settings; shadow mode logs verdicts and never touches orders."""

    enabled: bool = True
    mode: Literal["shadow", "enforce"] = "shadow"
    timeout_seconds: Positive = Field(default=10.0, le=60.0)
    fallback: Literal["pass", "hold"] = "pass"
    cooldown_minutes: int = Field(default=60, ge=0, le=1440)
    daily_budget: int = Field(default=12, ge=1, le=200)
    verdict_ttl_minutes: int = Field(default=1440, ge=5, le=10080)
    disagreement_threshold: Positive = Field(default=0.25, le=2.0)


class PaperCreate(Schema):
    name: str = Field(min_length=1, max_length=120)
    config: Backtest
    mode: Literal["replay", "forward"] = "replay"
    feed: Literal["alpaca", "yahoo"] = "alpaca"
    risk_policy: RiskPolicy | None = None
    supervisor_policy: SupervisorPolicy | None = None


class PaperControl(Schema):
    action: Literal["start", "pause", "resume", "stop"]


class KillSwitchRequest(Schema):
    """Operator kill switch: blocks new buys and cancels open buys; pending sells still execute."""

    active: bool
    reason: str = Field(default="Operator kill switch", min_length=1, max_length=240)


# --- Interactive Brokers (Client Portal Gateway) with human approval of every order
BrokerEnvironment = Literal["paper", "live"]
BrokerOrderSide = Literal["BUY", "SELL"]
BrokerOrderType = Literal["MKT", "LMT"]


class BrokerConfigUpdate(Schema):
    """Hard safety caps for the IBKR adapter; the kill switch has its own route."""

    account_id: str | None = Field(default=None, max_length=32)
    environment: BrokerEnvironment = "paper"
    max_order_notional: Positive = Field(default=2500.0, le=1_000_000.0)
    max_daily_orders: int = Field(default=10, ge=1, le=500)
    max_daily_notional: Positive = Field(default=10000.0, le=5_000_000.0)
    allowed_symbols: list[Symbol] = Field(default_factory=list, max_length=100)
    allow_short: bool = False


class BrokerOrderProposalRequest(Schema):
    """An order proposal; nothing reaches the broker until the owner approves it."""

    symbol: Symbol  # TSX/TSXV/NEO suffixes (.TO, .V, .NE) or a plain US ticker
    side: BrokerOrderSide
    quantity: Positive = Field(le=1_000_000.0)
    order_type: BrokerOrderType = "LMT"
    limit_price: Positive | None = None
    estimated_price: Positive | None = None
    tif: Literal["DAY", "GTC"] = "DAY"
    currency: Literal["CAD", "USD"] = "CAD"
    exchange: str = Field(default="SMART", min_length=1, max_length=20)
    note: str = Field(default="", max_length=240)
    source_paper_id: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def prices(self):
        if self.order_type == "LMT" and self.limit_price is None:
            raise ValueError("A limit order needs limit_price")
        if self.order_type == "MKT" and self.estimated_price is None:
            raise ValueError("A market order needs estimated_price for the notional cap")
        return self


class BrokerKillSwitchRequest(Schema):
    active: bool
    reason: str = Field(default="Operator broker kill switch", min_length=1, max_length=240)


class BrokerRebalancePlanRequest(Schema):
    """Plan the IBKR orders that move the account toward target weights. Planning never
    places an order: staged legs still need the owner's approval one by one."""

    # When given, target weights come from this paper bot; otherwise from target_weights.
    paper_account_id: str | None = Field(default=None, max_length=80)
    target_weights: dict[Symbol, float] = Field(default_factory=dict, max_length=100)
    # Explicit reference prices; otherwise IBKR position prices or the linked dataset's latest close.
    prices: dict[Symbol, float] = Field(default_factory=dict, max_length=100)
    deadband_bps: float = Field(default=100.0, ge=0.0, le=2500.0, allow_inf_nan=False)
    order_type: BrokerOrderType = "LMT"
    currency: Literal["CAD", "USD"] = "CAD"
    daily_vol_default: float = Field(default=0.015, gt=0.0, le=0.5, allow_inf_nan=False)
    adv_default: float = Field(default=500_000.0, gt=0.0, le=1e12, allow_inf_nan=False)
    # Dry-run equity used only when the gateway is offline, so a plan can be previewed without IBKR.
    cash_override: Positive | None = None

    @model_validator(mode="after")
    def weights(self):
        for symbol, weight in self.target_weights.items():
            if not (weight == weight and weight not in (float("inf"), float("-inf"))) or weight < 0:
                raise ValueError(f"Target weight for {symbol} must be a finite number >= 0")
        if sum(self.target_weights.values()) > 1.0001:
            raise ValueError("Target weights must sum to at most 1")
        for symbol, price in self.prices.items():
            if not (price == price and price != float("inf")) or price <= 0:
                raise ValueError(f"Reference price for {symbol} must be a positive finite number")
        if self.paper_account_id is None and not self.target_weights:
            raise ValueError("Give target_weights or a paper_account_id")
        return self


class BrokerStageLeg(Schema):
    symbol: Symbol
    side: BrokerOrderSide
    quantity: Positive = Field(le=1_000_000.0)
    order_type: BrokerOrderType = "LMT"
    limit_price: Positive | None = None
    estimated_price: Positive | None = None
    currency: Literal["CAD", "USD"] = "CAD"
    note: str = Field(default="", max_length=240)
    # The planner's Almgren pre-trade estimate, kept on the order for the slippage drift tracker.
    predicted_impact_bps: Nonnegative | None = Field(default=None, le=1000.0)


class BrokerStagePlanRequest(Schema):
    """Stage reviewed plan legs as pending_approval orders; IBKR is never contacted."""

    legs: list[BrokerStageLeg] = Field(min_length=1, max_length=50)
    source_paper_id: str | None = Field(default=None, max_length=80)
    # A plan built offline (cash_override) never read IBKR holdings, so it is refused for staging.
    dry_run: bool = False


class BrokerApproveRequest(Schema):
    """Optional approval pins. Every field is optional, so an empty body still approves a
    paper order; a live order also needs the owner's Quantara password."""

    # Refuse unless the order was proposed for exactly this account and environment.
    expected_account_id: str | None = Field(default=None, max_length=32)
    expected_environment: BrokerEnvironment | None = None
    # Second approval of an order IBKR held for precautionary warnings the owner has now read.
    confirm_warnings: bool = False
    password: str | None = Field(default=None, max_length=200)


class BrokerReadinessTool(Schema):
    """The read-only `broker_readiness` assistant tool takes no arguments."""


class RiskRequest(Schema):
    dataset_id: str
    weights: dict[Symbol, Nonnegative]
    benchmark: Symbol = "SPY"
    confidence: Positive = Field(default=0.95, lt=1)
    shocks: dict[Symbol, Number] = Field(default_factory=dict)


class CashTransaction(Schema):
    external_id: str
    timestamp: datetime
    amount: Number
    category: str = Field(min_length=1, max_length=100)
    currency: Literal["USD", "CAD"] = "CAD"

    @field_validator("timestamp")
    @classmethod
    def aware(cls, value):
        return Bar.aware(value)


class Cashflow(Schema):
    transactions: list[CashTransaction] = Field(min_length=2, max_length=20000)
    balance: Number = 10000
    currency: Literal["USD", "CAD"] = "CAD"
    days: int = Field(default=30, ge=1, le=365)
    method: Literal["baseline", "prophet", "lstm"] = "baseline"
    threshold: Number = 0


class TaxRequest(Schema):
    portfolio_id: str
    as_of: datetime
    affiliated_records_complete: bool = False
    marks_cad: dict[Symbol, Positive] = Field(default_factory=dict)

    @field_validator("as_of")
    @classmethod
    def aware(cls, value):
        return Bar.aware(value)


class NewsItem(Schema):
    external_id: str
    timestamp: datetime
    available_at: datetime
    symbols: list[Symbol] = Field(min_length=1, max_length=30)
    text: str = Field(min_length=1, max_length=5000)
    source: str
    url: str = ""
    fixture: bool = False

    @field_validator("timestamp", "available_at")
    @classmethod
    def aware(cls, value):
        return Bar.aware(value)

    @model_validator(mode="after")
    def availability(self):
        if self.available_at < self.timestamp:
            raise ValueError("available_at cannot precede publication")
        return self


class NewsImport(Schema):
    items: list[NewsItem] = Field(min_length=1, max_length=10000)
    method: Literal["baseline", "distilbert"] = "baseline"


class NewsImpact(Schema):
    dataset_id: str
    horizon_bars: int = Field(default=5, ge=1, le=1000)


class TrainRequest(Schema):
    dataset_id: str
    symbols: list[Symbol] = Field(min_length=1, max_length=30)
    algorithm: Literal["DDPG", "PPO"] = "PPO"
    timesteps: int = Field(default=2000, ge=100, le=1000000)
    seed: int = Field(default=42, ge=0)
    train_fraction: Positive = Field(default=0.6, lt=0.8)
    validation_fraction: Positive = Field(default=0.2, lt=0.4)
    capital: Positive = 100000
    commission: Nonnegative = 0
    slippage_bps: Nonnegative = Field(default=5, le=1000)
    spread_bps: Nonnegative = Field(default=0, le=1000)
    participation: Positive = Field(default=0.01, le=1)
    benchmark: Symbol = "SPY"

    @model_validator(mode="after")
    def split(self):
        if self.train_fraction + self.validation_fraction >= 1:
            raise ValueError("A test partition is required")
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("Symbols must be unique")
        if self.algorithm == "DDPG" and self.timesteps <= 100:
            raise ValueError("DDPG needs more than 100 steps to learn after warmup")
        return self


Symbols = Annotated[list[Symbol], Field(min_length=1, max_length=30)]
PortfolioWeights = Annotated[dict[Symbol, Nonnegative], Field(min_length=1, max_length=30)]


class CovarianceRequest(Schema):
    dataset_id: str
    symbols: Symbols | None = None
    shrinkage: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class DistributionRequest(Schema):
    dataset_id: str
    symbols: Symbols | None = None
    weights: PortfolioWeights | None = None
    rf: Number = 0.02


class CointegrationRequest(Schema):
    dataset_id: str
    symbol_a: Symbol
    symbol_b: Symbol


class RegimeRequest(Schema):
    dataset_id: str
    symbols: Symbols | None = None
    weights: PortfolioWeights | None = None
    window: int = Field(default=20, ge=2, le=250)


class RegimeDiagnosticsRequest(Schema):
    """Causal regime diagnostics; optionally conditions one saved backtest or paper account."""

    dataset_id: str
    symbols: Symbols | None = None
    weights: PortfolioWeights | None = None
    window: int = Field(default=20, ge=5, le=252)
    trend_window: int = Field(default=60, ge=10, le=252)
    backtest_id: str | None = None
    paper_id: str | None = None

    @model_validator(mode="after")
    def one_strategy_source(self):
        if self.backtest_id is not None and self.paper_id is not None:
            raise ValueError("Specify either backtest_id or paper_id, not both")
        return self


class AttributionRequest(Schema):
    """P&L, cost drag, Brinson-Fachler and Newey-West factor attribution of one saved record."""

    backtest_id: str | None = None
    paper_id: str | None = None
    # Brinson-Fachler policy weights; equal weight across the strategy's symbols when omitted.
    benchmark_weights: dict[Symbol, Nonnegative] | None = Field(default=None, max_length=30)
    risk_free_rate: Nonnegative = Field(default=0.02, le=0.25)

    @model_validator(mode="after")
    def one_source(self):
        if bool(self.backtest_id) == bool(self.paper_id):
            raise ValueError("Specify exactly one of backtest_id or paper_id")
        return self


class ForecastCompareRequest(Schema):
    """Walk-forward forecast comparison and calibration of one symbol's h-bar forward return."""

    dataset_id: str
    symbol: Symbol
    horizon: int = Field(default=1, ge=1, le=20)
    min_train: int = Field(default=60, ge=20, le=500)
    step: int = Field(default=1, ge=1, le=20)
    nominal_coverage: float = Field(default=0.90, ge=0.50, le=0.99, allow_inf_nan=False)
    include_kronos: bool = False
    include_qwen: bool = False
    qwen_max_origins: int = Field(default=10, ge=1, le=50)
    seed: int = Field(default=42, ge=0, le=2147483647)


class ForecastCompareTool(Schema):
    """The assistant's read-only forecast comparison: Python baselines only, no nested model calls."""

    dataset_id: str
    symbol: Symbol
    horizon: int = Field(default=1, ge=1, le=20)
    min_train: int = Field(default=60, ge=20, le=500)
    step: int = Field(default=1, ge=1, le=20)
    nominal_coverage: float = Field(default=0.90, ge=0.50, le=0.99, allow_inf_nan=False)
    seed: int = Field(default=42, ge=0, le=2147483647)


class AnomalyScanRequest(Schema):
    """Read-only anomaly scan of a saved dataset's latest bar with Benjamini-Hochberg FDR control."""

    dataset_id: str
    symbols: Symbols | None = None
    fdr_q: Positive = Field(default=0.10, le=0.50)
    lookback: int = Field(default=60, ge=20, le=252)


class MonteCarloRequest(Schema):
    dataset_id: str
    weights: PortfolioWeights | None = None
    horizon_days: int = Field(default=60, ge=1, le=1260)
    paths: int = Field(default=1000, ge=100, le=20000)
    seed: int = Field(default=42, ge=0)


class HrpRequest(Schema):
    dataset_id: str
    symbols: Symbols | None = None


class AdaptiveAllocationRequest(Schema):
    """Choose HRP or Ledoit-Wolf shrunk minimum variance from conditioning and sample depth."""

    dataset_id: str
    symbols: Symbols | None = None
    condition_threshold: Positive = Field(default=50.0, le=1e6)
    min_ratio_tn: Positive = Field(default=60.0, le=5000.0)


class SecFilingsRequest(Schema):
    symbol: str = Field(min_length=1, max_length=15)
    forms: list[str] | None = Field(default=None, max_length=10)
    limit: int = Field(default=8, ge=1, le=20)


class FredSeriesRequest(Schema):
    series_id: str = Field(min_length=1, max_length=32)
    observations: int = Field(default=12, ge=1, le=120)


class ArxivPapersRequest(Schema):
    query: str = Field(min_length=1, max_length=200)
    category: str = Field(default="q-fin", min_length=1, max_length=32)
    limit: int = Field(default=5, ge=1, le=10)


class FundamentalsRequest(Schema):
    symbol: str = Field(min_length=1, max_length=15)


class InspectRecord(Schema):
    kind: Literal["portfolio", "dataset", "strategy", "backtest", "report", "paper", "model", "news", "document"]
    identifier: str | None = Field(default=None, max_length=80)
    query: str = Field(default="", max_length=160)


class SearchDocuments(Schema):
    query: str = Field(min_length=1, max_length=400)
    limit: int = Field(default=4, ge=1, le=8)


class Chat(Schema):
    message: str = Field(min_length=1, max_length=32000)
    turn_id: str | None = Field(default=None, min_length=8, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    conversation_id: str | None = None
    portfolio_id: str | None = None
    dataset_id: str | None = None
    use_rag: bool = True
    show_thinking: bool = False
    show_reflection: bool = False
    deep_research: bool = False


class DocumentInput(Schema):
    name: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=1000000)
    page: int = Field(default=1, ge=1)


class PlaidExchange(Schema):
    public_token: str = Field(min_length=1, max_length=1000)


class PaperStep(Schema):
    bars: int = Field(default=1, ge=1, le=1000)


class TransactionsInput(Schema):
    transactions: list[Transaction] = Field(min_length=1, max_length=20000)


class DatasetView(Dataset):
    id: str


class StrategyView(Strategy):
    id: str


class Balance(Schema):
    cash: Number
    holdings: dict[str, Number]
    currency: str
    accounts: dict[str, dict]


class PortfolioView(Portfolio):
    id: str
    balance: Balance


class JobView(Schema):
    id: str
    operation: str
    arguments: dict
    status: Literal["queued", "running", "complete", "failed", "cancelled"]
    progress: Number
    message: str
    created_at: str
    updated_at: str
    result: dict | list | None = None
    error: str | None = None
    attempt: str | None = None
    details: dict = Field(default_factory=dict)


class MarketInfo(Schema):
    id: str
    name: str
    interval: str
    source: str
    coverage: str
    fixture: bool
    symbols: list[str]
    start: str
    end: str
    bars_count: int
    version: str


class BuiltInSource(Schema):
    id: str
    name: str
    description: str
    endpoint: str
    requires_key: bool = False


class SourcePresets(Schema):
    fred: dict[str, str]
    built_in: list[BuiltInSource]


class SavedResult(Schema):
    id: str
    name: str
    result: dict


class NewsFetch(Schema):
    symbols: list[Symbol]
    start: datetime
    end: datetime
    method: Literal["baseline", "distilbert"] = "distilbert"
