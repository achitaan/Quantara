"""Evaluate user-defined watches on completed, regular-session bars."""

from datetime import datetime, timedelta, timezone
import logging
import os
from threading import Event, Thread

from . import market, news, timeline
from .schemas import MarketFetch
from .db import Record

log = logging.getLogger(__name__)


def sessions_due(watch, at):
    cal = market.calendar()
    first = datetime.fromisoformat(watch.get("observed_at") or watch["started_at"])
    # Yahoo's supported intraday window is finite. Surface gaps in the reported observation times.
    start = max(first.date(), (at - timedelta(days=55)).date())
    for day in cal.sessions_in_range(start.isoformat(), at.date().isoformat()):
        opening = cal.session_open(day).to_pydatetime()
        closing = cal.session_close(day).to_pydatetime()
        end = min(at.replace(second=0, microsecond=0), closing)
        end -= timedelta(minutes=end.minute % 5)
        if first < closing and end >= opening + timedelta(minutes=5) and end > first:
            yield day, opening, closing, end


def sources_for(symbol, opening, end):
    if not (os.getenv("ALPACA_KEY") and os.getenv("ALPACA_SECRET")):
        return [], "News feed is not connected."
    try:
        items = news.alpaca_news([symbol], opening.isoformat(), end.isoformat())
        return [
            item.model_dump(mode="json") for item in items if item.available_at <= end
        ], ""
    except Exception:
        log.exception("Market watch news unavailable")
        return [], "News feed unavailable for this observation."


def evaluate(store, owner, watch, day, opening, closing, end):
    cal = market.calendar()
    previous = cal.previous_session(day)
    previous_close = cal.session_close(previous).to_pydatetime()
    symbol = watch["symbol"]
    data = market.fetch_market(
        MarketFetch(
            symbols=[symbol],
            start=cal.session_open(previous).to_pydatetime(),
            end=end,
            interval="5m",
        )
    )
    bars = sorted(
        (b for b in market.completed_bars(data.bars, "5m", end) if b.symbol == symbol),
        key=lambda b: b.timestamp,
    )
    base = next(
        (b.close for b in bars if b.timestamp + timedelta(minutes=5) == previous_close),
        None,
    )
    if base is None:
        raise ValueError("Previous session closing bar unavailable")
    for action in data.actions:
        if (
            action.symbol == symbol
            and action.type == "split"
            and previous_close < action.timestamp <= end
        ):
            base /= action.amount
    cutoff = datetime.fromisoformat(watch.get("observed_at") or watch["started_at"])
    current = [
        b
        for b in bars
        if b.timestamp >= opening and b.timestamp + timedelta(minutes=5) > cutoff
    ]
    if not current or current[-1].timestamp + timedelta(minutes=5) < end:
        raise ValueError("Price feed is stale or missing a completed bar")
    session_key = day.date().isoformat()
    news_items, news_note = sources_for(symbol, opening, end)
    with store.edit("watch", watch["id"], owner, with_session=True) as (saved, session):
        if not saved["enabled"] or saved["revision"] != watch["revision"]:
            return
        observed = saved.get("observed_at", "")
        if observed and datetime.fromisoformat(observed) >= end:
            return
        crossed = (
            saved.get("crossed", False)
            if saved.get("session") == session_key
            else False
        )
        for bar in current:
            stamp = (bar.timestamp + timedelta(minutes=5)).isoformat()
            if stamp <= observed:
                continue
            move = (bar.close / base - 1) * 100
            hit = (
                move >= saved["percent"]
                if saved["direction"] == "above"
                else move <= -saved["percent"]
            )
            if hit and not crossed:
                evidence = [
                    n
                    for n in news_items
                    if datetime.fromisoformat(n["available_at"])
                    <= datetime.fromisoformat(stamp)
                ]
                body = f"{symbol} crossed your {saved['direction']} {saved['percent']:g}% watch. At {stamp}, the completed bar closed at {bar.close:.2f}, {move:+.2f}% from the previous close."
                if news_note:
                    body += " " + news_note
                elif not evidence:
                    body += " No matching headlines were available by that observation."
                key = timeline.stable_key(watch["id"], saved["revision"], stamp)
                # Only bars and headlines available at this crossing can enter its study.
                sample = [b for b in bars if opening <= b.timestamp <= bar.timestamp]
                report_id = timeline.stable_key(owner, "watch-study", key)
                study = {
                    "symbol": symbol,
                    "source": data.source,
                    "as_of": stamp,
                    "interval": "5m",
                    "previous_close": base,
                    "observed_close": bar.close,
                    "move_percent": move,
                    "session_high": max(b.high for b in sample),
                    "session_low": min(b.low for b in sample),
                    "observed_volume_shares": sum(b.volume for b in sample),
                    "completed_bars": len(sample),
                    "news": evidence[-5:],
                    "news_coverage": news_note or "Connected",
                }
                timeline.insert_once(
                    session,
                    Record,
                    dict(
                        id=report_id,
                        owner=owner,
                        kind="report",
                        version=1,
                        payload={"name": f"{symbol} market watch", "result": study},
                        created_at=stamp,
                    ),
                    ["id"],
                )
                body += f" [report:{report_id}]"
                timeline.append(
                    session,
                    owner,
                    "alert:" + key,
                    "watch",
                    body,
                    {
                        "symbol": symbol,
                        "observed_at": stamp,
                        "source": data.source,
                        "previous_close": base,
                        "close": bar.close,
                        "news": evidence[-5:],
                    },
                    stamp,
                )
            crossed = hit
            saved.update(
                observed_at=stamp,
                crossed=crossed,
                session=session_key,
                close=bar.close,
                change=move,
                status="Watching" + (" · " + news_note if news_note else ""),
            )
        if end == closing:
            saved.update(
                closed_session=session_key,
                close_news=news_items[-3:],
                news_note=news_note,
            )


def closing_brief(store, owner, day, closing):
    stamp = day.date().isoformat()
    watched = [
        w
        for w in store.list("watch", owner)
        if w["enabled"] and datetime.fromisoformat(w["started_at"]) < closing
    ]
    if not watched:
        return
    lines, articles = [], []
    for w in watched:
        if w.get("closed_session") == stamp:
            lines.append(
                f"- {w['symbol']} closed at {w['close']:.2f} ({w['change']:+.2f}% from the previous close)."
            )
            articles.extend(w.get("close_news", []))
        else:
            lines.append(f"- {w['symbol']} · {w['status']}")
    if any(w.get("news_note") for w in watched):
        lines.append("News coverage was unavailable for one or more watches.")
    with store.lock, store.sessions.begin() as session:
        timeline.append(
            session,
            owner,
            "brief:" + stamp,
            "brief",
            f"Closing brief · {stamp}\n\n" + "\n".join(lines),
            {
                "observed_at": closing.isoformat(),
                "source": "Yahoo Finance",
                "news": articles[:8],
            },
        )


def tick(store, at=None):
    at = at or datetime.now(timezone.utc)
    for user in store.list("user", "system"):
        owner = user["username"]
        watches = [w for w in store.list("watch", owner) if w["enabled"]]
        if not watches:
            continue
        timeline.import_history(store, owner)
        # A restart between committing a close and delivering its brief is recoverable.
        completed = {w["closed_session"] for w in watches if w.get("closed_session")}
        cal = market.calendar()
        for key in sorted(completed):
            if all(
                w.get("closed_session", "") >= key
                or datetime.fromisoformat(w["started_at"])
                >= cal.session_close(key).to_pydatetime()
                for w in watches
            ):
                closing_brief(
                    store,
                    owner,
                    cal.date_to_session(key),
                    cal.session_close(key).to_pydatetime(),
                )
        due = {}
        for w in watches:
            for day, opening, closing, end in sessions_due(w, at):
                due.setdefault(day, []).append((w, opening, closing, end))
        for day, batch in sorted(due.items()):
            for w, opening, closing, end in batch:
                try:
                    evaluate(store, owner, w, day, opening, closing, end)
                except Exception as exc:
                    log.warning(
                        "Market observation unavailable for %s (%s)",
                        w["symbol"],
                        type(exc).__name__,
                    )
                    with store.edit("watch", w["id"], owner) as saved:
                        if saved["revision"] == w["revision"]:
                            saved["status"] = "Price feed stale or unavailable"
            if end == closing:
                closing_brief(store, owner, day, closing)


def start_native(store):
    stopped = Event()

    def run():
        while not stopped.wait(60):
            try:
                tick(store)
            except Exception:
                log.exception("Watch scheduler tick failed")

    thread = Thread(target=run, name="quantara-market-watches", daemon=True)
    thread.start()
    return stopped
