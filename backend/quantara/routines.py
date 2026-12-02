"""Proactive routines: entries the companion posts without being asked.

Every figure comes from recorded data computed here in Python; no model is called.
Each entry carries `meta.routine`, `meta.as_of` (when the records were read) and
`meta.sources` (what was read and how current it is). Scheduled routines post once per
period under a stable key; condition routines post only when there is something to say.
Both the native thread and Celery drive `tick`, so a duplicate post is impossible: the
key is unique per account and the insert is conflict-free.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import logging
from typing import Callable

from sqlalchemy import func, or_, select

from . import accounting, market, routine_settings as cfg, timeline
from .db import Record
from .schemas import CashTransaction, Portfolio
from .timeline import Entry, stable_key

log = logging.getLogger(__name__)

RETRY_AFTER_FAILURE = timedelta(minutes=10)
RENUDGE_AFTER = timedelta(days=7)
CASH_CHANGE_SHARE = 0.05
JOB_LABELS = {
    "backtest": ("backtest", "backtests"),
    "risk": ("risk analysis", "risk analyses"),
    "optimize": ("portfolio optimization", "portfolio optimizations"),
    "cashflow": ("cash-flow forecast", "cash-flow forecasts"),
    "tax": ("tax research run", "tax research runs"),
    "news": ("signal import", "signal imports"),
    "news_impact": ("news-impact evaluation", "news-impact evaluations"),
    "news_fetch": ("news fetch", "news fetches"),
    "train": ("model training run", "model training runs"),
    "market": ("market data fetch", "market data fetches"),
    "reindex": ("document reindex", "document reindexes"),
    "paper_step": ("paper-account step", "paper-account steps"),
}
NOT_RESEARCH = ("chat", "paper_poll", "paper_step")


def utcnow():
    return datetime.now(timezone.utc)


class Unavailable(Exception):
    """The routine cannot run, for a reason the user can read."""


@dataclass
class Draft:
    key: str
    role: str
    content: str
    meta: dict


@dataclass
class Outcome:
    draft: Draft | None
    message: str
    state: dict = field(default_factory=dict)


@dataclass
class Context:
    store: object
    owner: str
    settings: cfg.CompanionSettings
    routine: str
    state: dict
    at: datetime
    manual: bool = False
    period: str | None = None

    @property
    def cfg(self):
        return getattr(self.settings.routines, self.routine)

    @property
    def tz(self):
        return cfg.zone(self.settings.timezone)

    @property
    def local(self):
        return self.at.astimezone(self.tz)

    @property
    def cap(self):
        return 3 if self.settings.tone == "brief" else 10

    def meta(self, sources, **extra):
        return {
            "routine": self.routine,
            "as_of": self.at.isoformat(),
            "source": "; ".join(s["name"] for s in sources),
            "sources": sources,
            "tone": self.settings.tone,
            "manual": self.manual,
            **extra,
        }


# --- formatting and small readers ---------------------------------------------


def money(value, currency):
    return f"{value:,.2f} {currency}"


def qty(value):
    return f"{value:,.6f}".rstrip("0").rstrip(".")


def when(stamp):
    try:
        value = datetime.fromisoformat(str(stamp))
    except ValueError:
        return str(stamp)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse(stamp):
    try:
        value = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def capped(lines, cap):
    if len(lines) <= cap:
        return lines
    return lines[:cap] + [f"- …and {len(lines) - cap} more."]


def payload_of(record):
    return {k: v for k, v in record.items() if k != "id"}


def selected_portfolio(store, owner):
    try:
        chosen = store.get("selection", stable_key(owner, "selection"), owner)
    except KeyError:
        chosen = {}
    if chosen.get("portfolio_id"):
        try:
            return store.get("portfolio", chosen["portfolio_id"], owner)
        except KeyError:
            pass
    rows = store.list("portfolio", owner)
    return rows[0] if rows else None


def valuation(record):
    """Cash, holdings and their value at the last recorded trade price of each symbol.

    Live prices are not recorded. Valuing at the last recorded buy or sell price (adjusted
    for later recorded splits) is reproducible from the ledger and is labelled as such.
    """
    try:
        portfolio = Portfolio.model_validate(payload_of(record))
        balance = accounting.ledger(portfolio)
    except ValueError as exc:
        raise Unavailable(
            "The portfolio records are inconsistent: " + str(exc)
        ) from None
    prices = {}
    for tx in sorted(portfolio.transactions, key=lambda t: t.timestamp):
        if tx.affiliated or not tx.symbol:
            continue
        if tx.type in ("buy", "sell"):
            prices[tx.symbol] = [tx.price, tx.timestamp]
        elif tx.type == "split" and tx.symbol in prices:
            prices[tx.symbol][0] /= tx.quantity
    missing = [s for s in balance["holdings"] if s not in prices]
    if missing:
        raise Unavailable(
            "No trade price is recorded for "
            + ", ".join(sorted(missing))
            + ", so the holdings cannot be valued"
        )
    positions = {
        s: {
            "quantity": q,
            "price": prices[s][0],
            "price_as_of": prices[s][1].isoformat(),
            "value": q * prices[s][0],
        }
        for s, q in balance["holdings"].items()
    }
    held = sum(p["value"] for p in positions.values())
    stamps = [t.timestamp for t in portfolio.transactions if not t.affiliated]
    return {
        "id": record["id"],
        "name": record.get("name", "Portfolio"),
        "currency": balance["currency"],
        "cash": balance["cash"],
        "positions": positions,
        "held": held,
        "total": held + balance["cash"],
        "latest_record": max(stamps).isoformat() if stamps else None,
        "oldest_price": min(
            (p["price_as_of"] for p in positions.values()), default=None
        ),
    }


def portfolio_source(v):
    return {
        "name": "Recorded portfolio transactions",
        "as_of": v["latest_record"],
        "detail": "Holdings are valued at the last recorded trade price per symbol, not live market prices.",
    }


def local_session(day: date, tz):
    """US exchange session open/close in the account's time zone, or None."""
    try:
        cal = market.calendar()
        iso = day.isoformat()
        if not cal.is_session(iso):
            return None
        return (
            cal.session_open(iso).to_pydatetime().astimezone(tz),
            cal.session_close(iso).to_pydatetime().astimezone(tz),
        )
    except Exception:
        return None


def window_entries(store, owner, role, start, end, limit=500):
    with store.sessions() as session:
        rows = session.scalars(
            select(Entry)
            .where(
                Entry.owner == owner,
                Entry.role == role,
                Entry.created_at >= (start - timedelta(days=1)).isoformat(),
            )
            .order_by(Entry.id.desc())
            .limit(limit)
        ).all()
    return [r for r in rows if (p := parse(r.created_at)) and start < p <= end]


def job_rows(
    store, owner, statuses, since, until=None, created=False, operation=None, exclude=()
):
    """Light job summaries; stored results can be large, so only scalar fields are read."""
    p = Record.payload
    with store.sessions() as session:
        rows = session.execute(
            select(
                Record.id,
                Record.created_at,
                p["operation"].as_string(),
                p["status"].as_string(),
                p["updated_at"].as_string(),
                p["error"].as_string(),
            ).where(
                Record.kind == "job",
                Record.owner == owner,
                p["status"].as_string().in_(statuses),
                (Record.created_at if created else p["updated_at"].as_string())
                >= (since - timedelta(days=1)).isoformat(),
                *([p["operation"].as_string() == operation] if operation else []),
                *([p["operation"].as_string().not_in(exclude)] if exclude else []),
            )
        ).all()
    out = []
    for ident, created_at, op, status, updated, error in rows:
        stamp = parse(created_at if created else updated)
        if stamp and since < stamp and (until is None or stamp <= until):
            out.append(
                dict(
                    id=ident,
                    operation=op,
                    status=status,
                    updated_at=updated,
                    error=error,
                    created_at=created_at,
                )
            )
    return out


def label(op, count=1):
    one, many = JOB_LABELS.get(op, (op.replace("_", " "),) * 2)
    return one if count == 1 else many


def counted(rows):
    counts = {}
    for row in rows:
        counts[row["operation"]] = counts.get(row["operation"], 0) + 1
    return ", ".join(f"{n} {label(op, n)}" for op, n in sorted(counts.items()))


def paper_in_window(store, owner, start, end):
    out = []
    for account in store.list("paper", owner):
        state = account.get("state", {})
        fills = [
            f
            for f in state.get("fills", [])
            if (p := parse(f.get("timestamp"))) and start < p <= end
        ]
        equity = (state.get("equity") or [None])[-1]
        out.append(dict(account=account, fills=len(fills), equity=equity))
    return out


# --- morning brief -------------------------------------------------------------


def upcoming_cash(store, owner, today, days, balance_start=0.0):
    """Recurring cash-flow items due from `today` through `days` days ahead."""
    from .forecast import recurring_payments

    try:
        book = store.get("cashbook", "cashbook:" + owner, owner)
    except KeyError:
        return None
    transactions = [CashTransaction.model_validate(t) for t in book["transactions"]]
    if not transactions:
        return None
    currency_of = {}
    for t in transactions:
        currency_of[t.category] = t.currency
    currencies = sorted({t.currency for t in transactions})
    horizon = today + timedelta(days=days)
    occurrences = []
    for item in recurring_payments(transactions):
        period = max(1, round(item["period_days"]))
        due = date.fromisoformat(item["next_date"])
        if (today - due).days > period:
            continue  # more than one cycle has gone unrecorded; it may have lapsed
        while due < today:
            due += timedelta(days=period)
        while due <= horizon:
            occurrences.append(
                dict(
                    key=f"payment:{item['category']}:{due.isoformat()}",
                    date=due,
                    category=item["category"],
                    amount=item["amount"],
                    currency=currency_of[item["category"]],
                    period=period,
                )
            )
            due += timedelta(days=period)
    occurrences.sort(key=lambda o: (o["date"], o["category"]))
    recorded = sum(t.amount for t in transactions)
    shortfall = None
    if len(currencies) == 1:
        balance = balance_start + recorded
        running = balance
        if balance < 0 and any(o["amount"] < 0 for o in occurrences):
            shortfall = dict(
                key=f"shortfall:{currencies[0]}:negative",
                date=today,
                balance=balance,
                already=True,
            )
        for o in occurrences:
            running += o["amount"]
            if running < 0 and shortfall is None:
                shortfall = dict(
                    key=f"shortfall:{currencies[0]}:{o['date'].isoformat()}",
                    date=o["date"],
                    balance=running,
                    already=False,
                )
        shortfall_basis = dict(
            currency=currencies[0],
            recorded_flows=recorded,
            starting_balance=balance_start,
            balance=balance,
        )
    else:
        shortfall_basis = None
    return dict(
        occurrences=occurrences,
        shortfall=shortfall,
        basis=shortfall_basis,
        currencies=currencies,
        recorded_through=max(t.timestamp for t in transactions).isoformat(),
        count=len(transactions),
    )


def morning_brief(ctx):
    local, tz, store, owner = ctx.local, ctx.tz, ctx.store, ctx.owner
    previous = parse(ctx.state.get("covered_through"))
    since = max(previous or ctx.at - timedelta(days=1), ctx.at - timedelta(days=7))
    sections, sources, substance = [], [], False
    meta = {}

    record = selected_portfolio(store, owner)
    if record:
        try:
            v = valuation(record)
        except Unavailable as exc:
            sections.append(f"**Portfolio**\n- {exc}.")
            substance = True
        else:
            substance = True
            held = sorted(v["positions"].items(), key=lambda kv: -kv[1]["value"])
            lines = [
                f"- {s}: {qty(p['quantity'])} · last recorded trade price {p['price']:,.2f} on {p['price_as_of'][:10]}"
                for s, p in held
            ]
            head = f"**{v['name']}** · recorded cash {money(v['cash'], v['currency'])}"
            head += (
                f"; {len(held)} holding{'s' if len(held) != 1 else ''}"
                if held
                else "; no holdings"
            )
            body = [head, *capped(lines, ctx.cap)]
            if held:
                body.append(
                    f"Holdings at last recorded trade prices: {money(v['held'], v['currency'])}. Live market prices are not recorded."
                )
            sections.append("\n".join(body))
            sources.append(portfolio_source(v))
            meta.update(
                portfolio_id=v["id"],
                recorded_cash=v["cash"],
                holdings={s: p["quantity"] for s, p in held},
            )

    watches = [w for w in store.list("watch", owner) if w.get("enabled")]
    if watches:
        substance = True
        lines = []
        for w in watches:
            line = f"- {w['symbol']} {w['direction']} {w['percent']:g}% · {w.get('status', 'Waiting for market data')}"
            if w.get("observed_at") and w.get("close") is not None:
                line += f" · last observed close {w['close']:.2f} ({w['change']:+.2f}% from the previous close) at {when(w['observed_at'])}"
            lines.append(line)
        sections.append("\n".join(["**Watches**", *capped(lines, ctx.cap + 2)]))
        stamps = [w["observed_at"] for w in watches if w.get("observed_at")]
        sources.append(
            {
                "name": "Price watch observations",
                "as_of": max(stamps) if stamps else None,
                "detail": "Completed five-minute bars.",
            }
        )
        meta["watches"] = [w["id"] for w in watches]

    done = job_rows(store, owner, ("complete",), since, ctx.at, exclude=NOT_RESEARCH)
    failed = job_rows(
        store, owner, ("failed",), since, ctx.at, exclude=("chat", "paper_poll")
    )
    activity = []
    if done:
        activity.append(f"- Completed: {counted(done)}.")
    for j in failed[: ctx.cap]:
        activity.append(
            f"- Failed: {label(j['operation'])}"
            + (f" ({j['error'][:120]})" if j["error"] else "")
            + "."
        )
    for item in paper_in_window(store, owner, since, ctx.at):
        if item["fills"]:
            account = item["account"]
            line = f"- Paper account {account['name']} ({account['status']}): {item['fills']} fill{'s' if item['fills'] != 1 else ''} recorded"
            if item["equity"]:
                line += f"; latest recorded equity {item['equity']['equity']:,.2f} as of {when(item['equity']['timestamp'])}"
            activity.append(line + ".")
    if activity:
        substance = True
        sections.append(
            "\n".join([f"**Since {since.astimezone(tz):%Y-%m-%d %H:%M}**", *activity])
        )
        sources.append(
            {
                "name": "Saved jobs and paper accounts",
                "as_of": ctx.at.isoformat(),
                "detail": "Finished since the previous brief.",
            }
        )
        meta.update(since=since.isoformat(), completed=len(done), failed=len(failed))

    today = []
    session = local_session(local.date(), tz)
    if session:
        today.append(
            f"- US markets open {session[0]:%H:%M}–{session[1]:%H:%M} ({ctx.settings.timezone})."
        )
    else:
        today.append("- US markets are closed today.")
    settings = ctx.settings.routines
    if session and settings.closing_brief.enabled and watches:
        today.append(
            "- A closing brief follows the market close, covering your watches."
        )
    review = settings.weekly_review
    if review.enabled and cfg.WEEKDAYS[local.weekday()] == review.weekday:
        today.append(f"- Weekly review at {review.time}.")
    try:
        cash = upcoming_cash(store, owner, local.date(), 0)
    except ValueError:
        cash = None
    if cash:
        for o in cash["occurrences"]:
            substance = True
            today.append(
                f"- Recurring payment due: {o['category']} {money(o['amount'], o['currency'])}."
            )
        sources.append(
            {
                "name": "Recorded cash-flow transactions",
                "as_of": cash["recorded_through"],
                "detail": "Recurring items inferred from recorded history.",
            }
        )
    sections.append("\n".join(["**Today**", *today]))

    if not substance:
        return Outcome(
            None,
            "Nothing is recorded yet: no portfolio, watches, finished work or payments.",
            {"covered_through": ctx.at.isoformat()},
        )
    key = "routine:morning_brief:" + (ctx.period or local.date().isoformat())
    day = local.date().isoformat()
    return Outcome(
        Draft(
            key,
            "brief",
            f"Morning brief · {day}\n\n" + "\n\n".join(sections),
            ctx.meta(sources, period=ctx.period, **meta),
        ),
        "Posted the morning brief.",
        {"covered_through": ctx.at.isoformat()},
    )


# --- portfolio check -----------------------------------------------------------


def snapshot(v):
    return {
        "portfolio_id": v["id"],
        "holdings": {s: p["quantity"] for s, p in v["positions"].items()},
        "cash": v["cash"],
    }


def portfolio_changes(old, v):
    """Differences between the last reported holdings and the recorded ones now."""
    changes = []
    new = {s: p["quantity"] for s, p in v["positions"].items()}
    for symbol in sorted(set(old["holdings"]) | set(new)):
        before, after = old["holdings"].get(symbol, 0), new.get(symbol, 0)
        if abs(before - after) <= 1e-6:
            continue
        if not before:
            text = f"{symbol}: new position of {qty(after)}"
        elif not after:
            text = f"{symbol}: position closed (was {qty(before)})"
        else:
            text = f"{symbol}: {qty(before)} → {qty(after)}"
        changes.append(dict(symbol=symbol, before=before, after=after, text=text))
    if abs(old["cash"] - v["cash"]) >= CASH_CHANGE_SHARE * max(v["total"], 1):
        changes.append(
            dict(
                symbol=None,
                before=old["cash"],
                after=v["cash"],
                text=f"Recorded cash: {money(old['cash'], v['currency'])} → {money(v['cash'], v['currency'])}",
            )
        )
    return changes


def portfolio_check(ctx):
    record = selected_portfolio(ctx.store, ctx.owner)
    if not record:
        return Outcome(None, "No portfolio is recorded.")
    v = valuation(record)
    limit = ctx.cfg.concentration_limit_percent
    state = ctx.state
    top = max(v["positions"].items(), key=lambda kv: kv[1]["value"], default=None)
    share = top[1]["value"] / v["total"] * 100 if top and v["total"] > 0 else None
    breach = share is not None and share > limit
    breach_key = f"{v['id']}:{top[0]}:{limit:g}" if breach else None
    reported = state.get("reported")
    comparable = reported and reported.get("portfolio_id") == v["id"]
    changes = (
        portfolio_changes(reported, v) if comparable and ctx.cfg.report_changes else []
    )
    new_breach = breach and (ctx.manual or breach_key != state.get("breach_key"))
    new_state = {"breach_key": breach_key}
    if not comparable:
        new_state["reported"] = snapshot(v)
    if not (new_breach or changes):
        if share is None:
            status = "No holdings are recorded."
        else:
            status = (
                f"The largest position, {top[0]}, is {share:.1f}% of the portfolio, within your {limit:g}% limit."
                if not breach
                else f"{top[0]} is {share:.1f}% of the portfolio, above your {limit:g}% limit; this was already reported."
            )
        return Outcome(
            None,
            status + " No changes since the last check." if comparable else status,
            new_state,
        )

    lines = []
    if new_breach:
        lines.append(
            f"- {top[0]} is {share:.1f}% of the portfolio, above your {limit:g}% limit."
        )
    if changes:
        lines.append("- Recorded holdings changed since the last check:")
        lines += [f"  - {c['text']}" for c in changes]
    if ctx.settings.tone == "detailed" and share is not None:
        ranked = sorted(v["positions"].items(), key=lambda kv: -kv[1]["value"])[:5]
        lines.append("- Largest positions:")
        lines += [
            f"  - {s}: {p['value'] / v['total'] * 100:.1f}% ({qty(p['quantity'])} × {p['price']:,.2f})"
            for s, p in ranked
        ]
    basis = f"Value is holdings at their last recorded trade prices (the oldest is dated {v['oldest_price'][:10] if v['oldest_price'] else 'n/a'}) plus recorded cash {money(v['cash'], v['currency'])}; these are not live market prices."
    content = f"Portfolio check · {v['name']}\n\n" + "\n".join(lines) + "\n\n" + basis
    reports = int(state.get("reports", 0))
    fingerprint = stable_key(
        v["id"],
        repr(sorted(snapshot(v)["holdings"].items())),
        f"{v['cash']:.2f}",
        f"{limit:g}",
        str(reports),
    )
    new_state.update(reported=snapshot(v), reports=reports + 1)
    meta = ctx.meta(
        [portfolio_source(v)],
        portfolio_id=v["id"],
        limit_percent=limit,
        largest_position={"symbol": top[0], "share_percent": share} if top else None,
        breach=bool(new_breach),
        changes=[{k: c[k] for k in ("symbol", "before", "after")} for c in changes],
    )
    return Outcome(
        Draft("routine:portfolio_check:" + fingerprint, "watch", content, meta),
        "Posted a portfolio check.",
        new_state,
    )


# --- cash flow -----------------------------------------------------------------


def cash_flow(ctx):
    days = ctx.cfg.days_ahead
    today = ctx.local.date()
    try:
        info = upcoming_cash(
            ctx.store, ctx.owner, today, days, ctx.cfg.starting_balance
        )
    except ValueError:
        raise Unavailable(
            "The recorded cash-flow transactions could not be read"
        ) from None
    if info is None:
        return Outcome(None, "No cash-flow transactions are recorded.")
    payments = [o for o in info["occurrences"] if o["amount"] < 0]
    items = {o["key"]: o for o in payments}
    if info["shortfall"]:
        items[info["shortfall"]["key"]] = info["shortfall"]
    announced = ctx.state.get("announced", {})
    new = sorted(k for k in items if ctx.manual or k not in announced)
    kept = {k: announced.get(k, ctx.at.isoformat()) for k in items}
    if not new:
        message = (
            f"No recurring payment or shortfall falls within the next {days} day{'s' if days != 1 else ''}."
            if not items
            else "Everything due in this window has already been reported."
        )
        return Outcome(None, message, {"announced": kept})
    lines = []
    if payments:
        lines.append(
            f"Recurring payments due in the next {days} day{'s' if days != 1 else ''}:"
        )
        lines += capped(
            [
                f"- {o['date']} · {o['category']} · {money(o['amount'], o['currency'])}"
                for o in payments
            ],
            ctx.cap,
        )
    shortfall = info["shortfall"]
    if shortfall:
        cur = info["currencies"][0]
        if shortfall["already"]:
            lines.append(
                f"The recorded balance is already below zero ({money(shortfall['balance'], cur)})."
            )
        else:
            lines.append(
                f"If these recurring items continue on their recorded schedule, the balance would fall below zero on {shortfall['date']} (about {money(shortfall['balance'], cur)})."
            )
    if ctx.settings.tone == "detailed":
        income = [o for o in info["occurrences"] if o["amount"] > 0]
        lines += [
            f"- Expected income: {o['date']} · {o['category']} · {money(o['amount'], o['currency'])}"
            for o in income
        ]
    basis = info["basis"]
    if basis:
        lines.append(
            f"Basis: {info['count']} recorded transactions through {info['recorded_through'][:10]}, starting balance {money(basis['starting_balance'], basis['currency'])}; only recurring items are projected."
        )
    else:
        lines.append(
            "A shortfall cannot be projected because the recorded transactions use more than one currency."
        )
    meta = ctx.meta(
        [
            {
                "name": "Recorded cash-flow transactions",
                "as_of": info["recorded_through"],
                "detail": "Recurring items are inferred from recorded history.",
            }
        ],
        days_ahead=days,
        payments=[
            {
                "date": o["date"].isoformat(),
                "category": o["category"],
                "amount": o["amount"],
                "currency": o["currency"],
            }
            for o in payments
        ],
        shortfall=(
            {
                "date": shortfall["date"].isoformat(),
                "balance": shortfall["balance"],
                "already_negative": shortfall["already"],
            }
            if shortfall
            else None
        ),
        starting_balance=ctx.cfg.starting_balance,
        recorded_through=info["recorded_through"],
    )
    key = "routine:cash_flow:" + stable_key(*new)
    return Outcome(
        Draft(
            key,
            "watch",
            f"Cash flow · next {days} day{'s' if days != 1 else ''}\n\n"
            + "\n".join(lines),
            meta,
        ),
        "Posted a cash-flow notice.",
        {"announced": kept},
    )


# --- weekly review -------------------------------------------------------------


def weekly_review(ctx):
    store, owner, tz = ctx.store, ctx.owner, ctx.tz
    end, start = ctx.at, ctx.at - timedelta(days=7)
    sections, sources, meta = [], [], {}

    done = job_rows(store, owner, ("complete",), start, end, exclude=NOT_RESEARCH)
    failed = job_rows(
        store, owner, ("failed",), start, end, exclude=("chat", "paper_poll")
    )
    if done or failed:
        text = f"{len(done)} completed" + (f" ({counted(done)})" if done else "")
        if failed:
            text += f"; {len(failed)} failed ({counted(failed)})"
        sections.append("**Research**\n- " + text + ".")
        sources.append(
            {
                "name": "Saved jobs",
                "as_of": end.isoformat(),
                "detail": "Finished within the week.",
            }
        )
        meta.update(completed=len(done), failed=len(failed))

    alerts = window_entries(store, owner, "watch", start, end)
    price = [a for a in alerts if a.meta.get("symbol")]
    if price:
        counts = {}
        for a in price:
            counts[a.meta["symbol"]] = counts.get(a.meta["symbol"], 0) + 1
        lines = [
            f"- {s}: {n} alert{'s' if n != 1 else ''}"
            for s, n in sorted(counts.items())
        ]
        sections.append(
            "\n".join(["**Watches triggered**", *capped(lines, ctx.cap + 2)])
        )
        sources.append(
            {
                "name": "Price alerts in the timeline",
                "as_of": max(a.created_at for a in price),
                "detail": "Completed five-minute bars.",
            }
        )
        meta["alerts"] = counts

    paper = [p for p in paper_in_window(store, owner, start, end) if p["fills"]]
    if paper:
        lines = []
        for p in paper:
            line = f"- {p['account']['name']} ({p['account']['status']}): {p['fills']} fill{'s' if p['fills'] != 1 else ''}"
            if p["equity"]:
                line += f"; latest recorded equity {p['equity']['equity']:,.2f} as of {when(p['equity']['timestamp'])}"
            lines.append(line)
        sections.append("\n".join(["**Paper trading**", *capped(lines, ctx.cap)]))
        sources.append(
            {
                "name": "Paper accounts",
                "as_of": end.isoformat(),
                "detail": "Fills recorded within the week.",
            }
        )

    changes = []
    for record in store.list("portfolio", owner)[:5]:
        try:
            now = Portfolio.model_validate(payload_of(record))
            before = now.model_copy(
                update={
                    "transactions": [
                        t for t in now.transactions if t.timestamp <= start
                    ]
                }
            )
            after, previous = accounting.ledger(now), accounting.ledger(before)
        except ValueError:
            continue
        week = [
            t
            for t in now.transactions
            if start < t.timestamp <= end and not t.affiliated
        ]
        if not week:
            continue
        parts = []
        for symbol in sorted(set(after["holdings"]) | set(previous["holdings"])):
            a, b = after["holdings"].get(symbol, 0), previous["holdings"].get(symbol, 0)
            if abs(a - b) > 1e-6:
                parts.append(f"{symbol} {qty(b)} → {qty(a)}")
        if abs(after["cash"] - previous["cash"]) > 0.005:
            parts.append(
                f"cash {money(previous['cash'], now.currency)} → {money(after['cash'], now.currency)}"
            )
        text = "; ".join(parts) or "no change to holdings or cash"
        changes.append(
            f"- {record['name']}: {len(week)} transaction{'s' if len(week) != 1 else ''} recorded; {text}."
        )
    if changes:
        sections.append("\n".join(["**Holdings**", *capped(changes, ctx.cap)]))
        sources.append(
            {
                "name": "Recorded portfolio transactions",
                "as_of": end.isoformat(),
                "detail": "Transactions dated within the week.",
            }
        )

    if not sections:
        return Outcome(None, "Nothing was recorded this week.")
    label_ = f"{start.astimezone(tz):%Y-%m-%d} to {end.astimezone(tz):%Y-%m-%d}"
    key = "routine:weekly_review:" + (
        ctx.period or stable_key(owner, start.isoformat())
    )
    return Outcome(
        Draft(
            key,
            "brief",
            f"Weekly review · {label_}\n\n" + "\n\n".join(sections),
            ctx.meta(
                sources,
                period=ctx.period,
                window_start=start.isoformat(),
                window_end=end.isoformat(),
                **meta,
            ),
        ),
        "Posted the weekly review.",
    )


# --- follow-up -----------------------------------------------------------------


def paper_light(store, owner):
    p = Record.payload
    with store.sessions() as session:
        rows = session.execute(
            select(
                Record.id,
                p["name"].as_string(),
                p["status"].as_string(),
                p["mode"].as_string(),
                p["stale"].as_boolean(),
                p["last_feed_timestamp"].as_string(),
                p["polled_at"].as_string(),
            ).where(Record.kind == "paper", Record.owner == owner)
        ).all()
    return [
        dict(
            id=r[0],
            name=r[1],
            status=r[2],
            mode=r[3],
            stale=bool(r[4]),
            last_feed=r[5],
            polled_at=r[6],
        )
        for r in rows
    ]


def follow_up(ctx):
    store, owner, at = ctx.store, ctx.owner, ctx.at
    grace = timedelta(days=ctx.cfg.after_days)
    nudged = ctx.state.get("nudged", {})
    seen = dict(ctx.state.get("seen", {}))
    items = []

    for job in job_rows(store, owner, ("failed",), at - timedelta(days=60), at - grace):
        if job["operation"] in ("chat", "paper_poll"):
            continue
        arguments = store.get("job", job["id"], owner)["arguments"]
        later = job_rows(
            store,
            owner,
            ("complete", "queued", "running"),
            parse(job["created_at"]),
            created=True,
            operation=job["operation"],
        )
        if any(
            store.get("job", row["id"], owner)["arguments"] == arguments
            for row in later
        ):
            continue  # the same request ran again
        text = (
            f"A {label(job['operation'])} failed on {job['updated_at'][:10]} and has not been retried"
            + (f": {job['error'][:140]}" if job["error"] else "")
            + "."
        )
        items.append(
            dict(
                key=f"job:{job['id']}",
                kind="failed_job",
                id=job["id"],
                since=job["updated_at"],
                text=text,
            )
        )

    present = set()
    for account in paper_light(store, owner):
        if account["status"] == "paused":
            key = f"paper:{account['id']}:paused"
            present.add(key)
            first = parse(seen.setdefault(key, at.isoformat()))
            if at - first >= grace:
                items.append(
                    dict(
                        key=key,
                        kind="paper_paused",
                        id=account["id"],
                        since=first.isoformat(),
                        text=f"Paper account {account['name']} has been paused since at least {first:%Y-%m-%d}; the pause time itself is not recorded.",
                    )
                )
        elif (
            account["status"] == "running"
            and account["mode"] == "forward"
            and account["stale"]
        ):
            last = parse(account["last_feed"] or account["polled_at"])
            if last and at - last >= grace:
                items.append(
                    dict(
                        key=f"paper:{account['id']}:stale",
                        kind="paper_stale",
                        id=account["id"],
                        since=last.isoformat(),
                        text=f"Paper account {account['name']} has had no fresh market data since {last:%Y-%m-%d}.",
                    )
                )
    seen = {k: v for k, v in seen.items() if k in present}

    for watch in store.list("watch", owner):
        if watch.get("enabled") and watch.get("status", "").startswith(
            "Price feed stale"
        ):
            last = parse(watch.get("observed_at") or watch.get("started_at"))
            if last and at - last >= grace:
                items.append(
                    dict(
                        key=f"watch:{watch['id']}:{watch.get('revision', '')}",
                        kind="watch_feed",
                        id=watch["id"],
                        since=last.isoformat(),
                        text=f"The price watch for {watch['symbol']} has had no available price feed since {last:%Y-%m-%d}.",
                    )
                )

    if not ctx.manual:
        items = [
            i
            for i in items
            if not (n := parse(nudged.get(i["key"]))) or at - n >= RENUDGE_AFTER
        ]
    if not items:
        return Outcome(None, "Nothing has been left unresolved.", {"seen": seen})
    chosen = items[: ctx.cap + 2]
    lines = capped([f"- {i['text']}" for i in chosen], 10)
    if len(items) > len(chosen):
        lines.append(f"- …and {len(items) - len(chosen)} more.")
    content = "A few loose ends:\n\n" + "\n".join(lines)
    day = ctx.local.date().isoformat()
    meta = ctx.meta(
        [
            {
                "name": "Saved jobs, paper accounts and watches",
                "as_of": at.isoformat(),
                "detail": "Items unresolved for at least the configured number of days.",
            }
        ],
        items=[{k: i[k] for k in ("kind", "id", "since")} for i in chosen],
        period=day,
    )
    state = {
        "seen": seen,
        "last_post_day": day,
        "nudged": {**nudged, **{i["key"]: at.isoformat() for i in chosen}},
    }
    return Outcome(
        Draft("routine:follow_up:" + day, "assistant", content, meta),
        "Posted a follow-up.",
        state,
    )


# --- registry and scheduling -----------------------------------------------------


@dataclass
class Routine:
    id: str
    title: str
    description: str
    kind: str  # scheduled | condition | market
    compose: Callable | None
    schedule: Callable
    interval: timedelta = timedelta(0)
    window: timedelta = timedelta(0)


def suffix(settings):
    return " (weekdays only)" if settings.weekdays_only else ""


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


ROUTINES = {
    r.id: r
    for r in [
        Routine(
            "morning_brief",
            "Morning brief",
            "A short picture of where things stand: your recorded cash and holdings, your watches, anything that finished since the last brief, and what is scheduled today.",
            "scheduled",
            morning_brief,
            lambda s: f"Market days at {s.routines.morning_brief.time}",
            window=timedelta(hours=6),
        ),
        Routine(
            "closing_brief",
            "Closing brief",
            "A combined note after the market closes with where each of your price watches ended the session.",
            "market",
            None,
            lambda s: "After each market close, when you have price watches",
        ),
        Routine(
            "portfolio_check",
            "Portfolio check",
            "Tells you when one position grows past your concentration limit or the recorded holdings change, and stays quiet otherwise.",
            "condition",
            portfolio_check,
            lambda s: (
                f"When a position passes {s.routines.portfolio_check.concentration_limit_percent:g}% of the portfolio"
                + (
                    ", or your holdings change"
                    if s.routines.portfolio_check.report_changes
                    else ""
                )
                + suffix(s)
            ),
            interval=timedelta(minutes=15),
        ),
        Routine(
            "cash_flow",
            "Cash flow",
            "Lets you know about recurring payments coming up and any projected shortfall, based on your recorded cash-flow transactions.",
            "condition",
            cash_flow,
            lambda s: (
                f"When a recurring payment or shortfall falls within the next {plural(s.routines.cash_flow.days_ahead, 'day')}"
                + suffix(s)
            ),
            interval=timedelta(hours=1),
        ),
        Routine(
            "weekly_review",
            "Weekly review",
            "A weekly summary of research run, watches triggered, paper trading and changes to your holdings.",
            "scheduled",
            weekly_review,
            lambda s: (
                f"{s.routines.weekly_review.weekday.title()}s at {s.routines.weekly_review.time}"
            ),
            window=timedelta(hours=24),
        ),
        Routine(
            "follow_up",
            "Follow-ups",
            "Gentle nudges about loose ends, such as a failed job nobody retried, a paused or stale paper account, or a watch with no price feed.",
            "condition",
            follow_up,
            lambda s: (
                f"At most once a day, for items unresolved for {plural(s.routines.follow_up.after_days, 'day')}"
                + suffix(s)
            ),
            interval=timedelta(hours=1),
        ),
    ]
}
CLOSING_LATE = timedelta(hours=36)


def state_key(owner):
    return stable_key(owner, "routine-state")


def load_state(store, owner):
    try:
        return payload_of(store.get("routine_state", state_key(owner), owner))
    except KeyError:
        return {}


def record(store, owner, routine, **changes):
    ident = state_key(owner)
    for _ in range(2):
        try:
            with store.edit("routine_state", ident, owner) as saved:
                saved[routine] = {**saved.get(routine, {}), **changes}
            return
        except KeyError:
            store.create_once("routine_state", owner, {}, ident)


def result(status, message, at, entry_id=None):
    return {
        "status": status,
        "message": message,
        "at": at.isoformat(),
        "entry_id": entry_id,
    }


def post(store, owner, draft, at):
    timeline.import_history(store, owner)
    with store.lock, store.sessions.begin() as session:
        timeline.append(
            session,
            owner,
            draft.key,
            draft.role,
            draft.content,
            draft.meta,
            at.isoformat(),
        )
        row = session.scalar(
            select(Entry).where(Entry.owner == owner, Entry.key == draft.key)
        )
        return timeline.serialize(row)


def manual_key(routine, draft, at):
    return f"routine:{routine}:manual:" + stable_key(
        at.replace(second=0, microsecond=0).isoformat(), draft.content
    )


def execute(store, owner, routine, settings, state, at, manual=False, period=None):
    """Compose and post one routine. Returns the result dict and the posted entry, if any."""
    ctx = Context(
        store,
        owner,
        settings,
        routine.id,
        state.get(routine.id, {}),
        at,
        manual,
        period,
    )
    try:
        outcome = routine.compose(ctx)
    except Unavailable as exc:
        message = str(exc)
        record(
            store,
            owner,
            routine.id,
            last_run_at=at.isoformat(),
            last_result=result("could_not_run", message, at),
            failed_period=period,
            failed_at=at.isoformat(),
        )
        return result("could_not_run", message, at), None
    entry = None
    changes = {} if manual else dict(outcome.state)
    if outcome.draft:
        draft = outcome.draft
        if manual:
            draft.key = manual_key(routine.id, draft, at)
        entry = post(store, owner, draft, at)
        status, message = "posted", outcome.message
    else:
        status, message = "nothing_to_report", outcome.message
    if not manual:
        changes.update(failed_period=None, failed_at=None)
        if routine.kind == "scheduled":
            changes["last_period"] = period
    record(
        store,
        owner,
        routine.id,
        last_run_at=at.isoformat(),
        last_result=result(status, message, at, entry["id"] if entry else None),
        **changes,
    )
    return result(status, message, at, entry["id"] if entry else None), entry


def candidate(routine, settings, day):
    """(period, due moment in UTC) of a scheduled routine for a local date, if it applies."""
    tz = cfg.zone(settings.timezone)
    if routine.id == "morning_brief":
        if local_session(day, tz) is None:
            return None
        return day.isoformat(), cfg.at_local(
            day, cfg.clock(settings.routines.morning_brief.time), tz
        )
    review = settings.routines.weekly_review
    if cfg.WEEKDAYS[day.weekday()] != review.weekday:
        return None
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}", cfg.at_local(day, cfg.clock(review.time), tz)


def run_scheduled(store, owner, routine, settings, state, at):
    config = getattr(settings.routines, routine.id)
    st = state.get(routine.id, {})
    if not config.enabled:
        if st.get("armed_at"):
            record(store, owner, routine.id, armed_at=None)
        return
    if not st.get("armed_at"):
        record(store, owner, routine.id, armed_at=at.isoformat())
        st = {**st, "armed_at": at.isoformat()}
    armed = parse(st["armed_at"])
    tz = cfg.zone(settings.timezone)
    today = at.astimezone(tz).date()
    for day in (today - timedelta(days=1), today):
        found = candidate(routine, settings, day)
        if not found:
            continue
        period, due = found
        if period == st.get("last_period") or due < armed:
            continue
        if settings.weekdays_only and due.astimezone(tz).weekday() > 4:
            continue
        ready = cfg.quiet_end_after(settings.quiet_hours, due, tz)
        if not (ready <= at <= ready + routine.window) or cfg.in_quiet(
            settings.quiet_hours, at.astimezone(tz)
        ):
            continue
        failed = parse(st.get("failed_at"))
        if (
            st.get("failed_period") == period
            and failed
            and at - failed < RETRY_AFTER_FAILURE
        ):
            continue
        execute(store, owner, routine, settings, state, at, period=period)
        return


def run_condition(store, owner, routine, settings, state, at):
    config = getattr(settings.routines, routine.id)
    st = state.get(routine.id, {})
    local = at.astimezone(cfg.zone(settings.timezone))
    if (
        not config.enabled
        or (settings.weekdays_only and local.weekday() > 4)
        or cfg.in_quiet(settings.quiet_hours, local)
    ):
        return
    last = parse(st.get("last_run_at"))
    if last and at - last < routine.interval:
        return
    if (
        routine.id == "follow_up"
        and st.get("last_post_day") == local.date().isoformat()
    ):
        return
    execute(store, owner, routine, settings, state, at)


def run_owner(store, owner, at):
    settings = cfg.load(store, owner)
    state = load_state(store, owner)
    for routine in ROUTINES.values():
        if routine.kind == "market":
            continue
        try:
            (run_scheduled if routine.kind == "scheduled" else run_condition)(
                store, owner, routine, settings, state, at
            )
        except Exception:
            log.exception("Routine %s failed", routine.id)
            try:
                record(
                    store,
                    owner,
                    routine.id,
                    last_run_at=at.isoformat(),
                    last_result=result(
                        "could_not_run",
                        "Something went wrong preparing this routine; the details are in the server log.",
                        at,
                    ),
                    failed_at=at.isoformat(),
                )
            except Exception:
                log.exception("Routine %s state could not be saved", routine.id)


def tick(store, at=None):
    at = at or utcnow()
    for user in store.list("user", "system"):
        try:
            run_owner(store, user["username"], at)
        except Exception:
            log.exception("Routine scheduler failed for one account")


# --- the closing brief (driven by the market scheduler) ------------------------------


def closing_allowed(store, owner, closing, at):
    """Whether the closing brief may be delivered now, and the settings to build it with."""
    settings = cfg.load(store, owner)
    if not settings.routines.closing_brief.enabled:
        return settings, False
    if at - closing > CLOSING_LATE:
        return settings, False
    tz = cfg.zone(settings.timezone)
    if cfg.in_quiet(settings.quiet_hours, at.astimezone(tz)):
        return settings, False
    return settings, True


def note_closing(store, owner, stamp, at):
    record(
        store,
        owner,
        "closing_brief",
        last_run_at=at.isoformat(),
        last_result=result("posted", f"Posted the closing brief for {stamp}.", at),
    )


# --- on-demand runs and the listing ------------------------------------------------------


def run_now(store, owner, routine_id, at=None):
    """Run one routine now, ignoring its schedule, quiet hours and weekday limits.

    A manual run never uses up a scheduled period and never changes what the scheduled run
    treats as already reported: it posts under its own key (one per minute and content) and
    reports the current situation in full.
    """
    at = at or utcnow()
    routine = ROUTINES[routine_id]
    settings = cfg.load(store, owner)
    state = load_state(store, owner)
    if routine.kind == "market":
        from . import watches

        outcome, entry = watches.manual_closing_brief(store, owner, settings, at)
        if outcome["status"] != "posted":
            record(
                store,
                owner,
                routine_id,
                last_run_at=at.isoformat(),
                last_result=result(outcome["status"], outcome["message"], at),
            )
        else:
            record(
                store,
                owner,
                routine_id,
                last_run_at=at.isoformat(),
                last_result=result("posted", outcome["message"], at, entry["id"]),
            )
    else:
        outcome, entry = execute(
            store, owner, routine, settings, state, at, manual=True
        )
    return {
        "routine": routine_id,
        "status": outcome["status"],
        "message": outcome["message"],
        "entry": entry,
    }


def next_due(routine, settings, state, now):
    config = getattr(settings.routines, routine.id)
    if not config.enabled:
        return None
    tz = cfg.zone(settings.timezone)
    if routine.kind == "market":
        try:
            import pandas as pd

            close = market.calendar().next_close(pd.Timestamp(now)).to_pydatetime()
        except Exception:
            return None
        return cfg.quiet_end_after(settings.quiet_hours, close, tz).isoformat()
    if routine.kind != "scheduled":
        return None
    st = state.get(routine.id, {})
    armed = parse(st.get("armed_at")) or now
    today = now.astimezone(tz).date()
    for offset in range(-1, 15):
        found = candidate(routine, settings, today + timedelta(days=offset))
        if not found:
            continue
        period, due = found
        if period == st.get("last_period") or due < armed:
            continue
        if settings.weekdays_only and due.astimezone(tz).weekday() > 4:
            continue
        ready = cfg.quiet_end_after(settings.quiet_hours, due, tz)
        if ready + routine.window < now:
            continue
        return max(ready, now).isoformat()
    return None


def listing(store, owner, now=None):
    now = now or utcnow()
    settings = cfg.load(store, owner)
    state = load_state(store, owner)
    out = []
    for routine in ROUTINES.values():
        st = state.get(routine.id, {})
        out.append(
            {
                "id": routine.id,
                "title": routine.title,
                "description": routine.description,
                "enabled": getattr(settings.routines, routine.id).enabled,
                "schedule": routine.schedule(settings),
                "last_run_at": st.get("last_run_at"),
                "next_due_at": next_due(routine, settings, state, now),
                "last_result": st.get("last_result"),
            }
        )
    return out


# --- inbox -----------------------------------------------------------------------


def proactive():
    return or_(
        Entry.role.in_(("watch", "brief")),
        Entry.meta["routine"].as_string().is_not(None),
    )


def inbox_key(owner):
    return stable_key(owner, "inbox")


def seen_through(store, owner):
    try:
        return (
            int(store.get("inbox", inbox_key(owner), owner).get("seen_through", 0))
            or None
        )
    except KeyError:
        return None


def inbox(store, owner, limit=5):
    seen = seen_through(store, owner)
    with store.sessions() as session:
        where = (Entry.owner == owner, Entry.id > (seen or 0), proactive())
        count = session.scalar(select(func.count(Entry.id)).where(*where))
        rows = session.scalars(
            select(Entry).where(*where).order_by(Entry.id.desc()).limit(limit)
        ).all()
        return {
            "unseen_count": count,
            "last_seen_id": seen,
            "entries": [timeline.serialize(r) for r in rows],
        }


def mark_seen(store, owner, entry_id):
    """Record the last seen entry. The marker only moves forward."""
    with store.sessions() as session:
        row = session.get(Entry, entry_id)
        if row is None or row.owner != owner:
            raise KeyError("Message not found")
    ident = inbox_key(owner)
    store.create_once("inbox", owner, {"seen_through": 0}, ident)
    with store.edit("inbox", ident, owner) as saved:
        saved["seen_through"] = max(int(saved.get("seen_through", 0)), entry_id)
    return inbox(store, owner)
