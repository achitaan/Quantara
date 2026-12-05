"""Evaluate user-defined watches on completed, regular-session bars."""

from datetime import datetime, timedelta, timezone
import logging
import os
from threading import Event, Thread

from . import market, monitors, news, paper_bots, quant_stats, routines, timeline
from .schemas import DatasetView, MarketFetch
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


def regime_snapshot(store, owner, symbol, window=20):
    """Where `symbol`'s volatility sits in its own recorded history, or None.

    Read from the owner's recorded datasets (real data and daily bars preferred, then the
    longest history), using the same `quant_stats.regime_analysis` as the regime tool. Any
    shortage of data simply means no note: an alert never fails because of it."""
    try:
        best, best_key = None, None
        for row in store.list("dataset", owner):
            count = sum(1 for b in row["bars"] if b["symbol"] == symbol)
            if count <= window + 5:
                continue
            key = (not row.get("fixture"), row.get("interval") == "1d", count)
            if best_key is None or key > best_key:
                best, best_key = row, key
        if best is None:
            return None
        result = quant_stats.regime_analysis(DatasetView.model_validate(best), [symbol], window=window)
        through = max(b["timestamp"] for b in best["bars"] if b["symbol"] == symbol)[:10]
        return {
            "symbol": symbol,
            "dataset_id": best["id"],
            "dataset_name": best.get("name"),
            "fixture": bool(best.get("fixture")),
            "window": result["window"],
            "regime": result["regime"],
            "vol_percentile": result["vol_percentile"],
            "current_vol": result["current_vol"],
            "full_sample_vol": result["full_sample_vol"],
            "data_through": through,
        }
    except Exception:
        log.debug("No regime snapshot for %s", symbol, exc_info=True)
        return None


def regime_sentence(snap):
    return (
        f"Context: {snap['symbol']}'s {snap['window']}-day annualized volatility is "
        f"{snap['current_vol'] * 100:.1f}% in your recorded {'synthetic fixture ' if snap['fixture'] else ''}data "
        f"(through {snap['data_through']}), at the {snap['vol_percentile']:.0f}th percentile of its own history "
        f"({snap['regime']} regime)."
    )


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
    # Read outside the edit below (it holds the store lock): only when this pass could alert.
    snapshot = None
    moves = [(b.close / base - 1) * 100 for b in current]
    could_alert = any(
        m >= watch["percent"] if watch["direction"] == "above" else m <= -watch["percent"]
        for m in moves
    )
    if could_alert and not (watch.get("crossed") and watch.get("session") == session_key):
        snapshot = regime_snapshot(store, owner, symbol)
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
                if snapshot:
                    body += " " + regime_sentence(snapshot)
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
                if snapshot:
                    study["regime"] = snapshot
                    study["regime_note"] = regime_sentence(snapshot)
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
                        **({"regime": snapshot} if snapshot else {}),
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


def closing_content(store, owner, stamp, closing, tone="detailed"):
    """The closing brief's text and metadata for one session, or None without watches."""
    watched = [
        w
        for w in store.list("watch", owner)
        if w["enabled"] and datetime.fromisoformat(w["started_at"]) < closing
    ]
    if not watched:
        return None
    lines, articles = [], []
    for w in watched:
        if w.get("closed_session") == stamp:
            lines.append(
                f"- {w['symbol']} closed at {w['close']:.2f} ({w['change']:+.2f}% from the previous close)."
            )
            articles.extend(w.get("close_news", []))
        else:
            lines.append(f"- {w['symbol']} · {w['status']}")
    if tone == "brief" and len(lines) > 5:
        lines[5:] = [f"- …and {len(lines) - 5} more watches."]
    if any(w.get("news_note") for w in watched):
        lines.append("News coverage was unavailable for one or more watches.")
    return f"Closing brief · {stamp}\n\n" + "\n".join(lines), {
        "observed_at": closing.isoformat(),
        "source": "Yahoo Finance",
        "news": articles[:8],
        "routine": "closing_brief",
        "as_of": closing.isoformat(),
        "period": stamp,
        "sources": [
            {
                "name": "Yahoo Finance",
                "as_of": closing.isoformat(),
                "detail": "Completed five-minute bars from the regular session.",
            }
        ],
        "tone": tone,
    }


def closing_brief(store, owner, day, closing, at=None):
    at = at or datetime.now(timezone.utc)
    settings, allowed = routines.closing_allowed(store, owner, closing, at)
    if not allowed:
        # Disabled, inside quiet hours or too stale: the tick retries until it is allowed or expires.
        return
    if routines.closing_backing_off(store, owner, at):
        return
    stamp = day.date().isoformat()
    try:
        built = closing_content(store, owner, stamp, closing, settings.tone)
        if not built:
            return
        content, meta = built
        with store.lock, store.sessions.begin() as session:
            posted = timeline.append(
                session, owner, "brief:" + stamp, "brief", content, meta, at.isoformat()
            )
    except Exception:
        log.exception("Closing brief for %s failed", stamp)
        routines.note_closing_failure(store, owner, stamp, at)
        return
    if posted:
        routines.note_closing(store, owner, stamp, at)


def manual_closing_brief(store, owner, settings, at):
    """Run now: the brief for the latest session any enabled watch has closed."""
    sessions = [
        w["closed_session"]
        for w in store.list("watch", owner)
        if w["enabled"] and w.get("closed_session")
    ]
    if not sessions:
        return {
            "status": "nothing_to_report",
            "message": "No enabled price watch has observed a market close yet.",
        }, None
    stamp = max(sessions)
    closing = market.calendar().session_close(stamp).to_pydatetime()
    built = closing_content(store, owner, stamp, closing, settings.tone)
    if not built:
        return {"status": "nothing_to_report", "message": "No price watches were active for that session."}, None
    content, meta = built
    meta["manual"] = True
    draft = routines.Draft("", "brief", content, meta)
    draft.key = routines.manual_key("closing_brief", draft, at)
    entry = routines.post(store, owner, draft, at)
    return {"status": "posted", "message": f"Posted the closing brief for {stamp}."}, entry


def watch_user(store, owner, at):
    watches = [w for w in store.list("watch", owner) if w["enabled"]]
    if not watches:
        return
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
                at,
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
            closing_brief(store, owner, day, closing, at)


def tick(store, at=None):
    """One scheduler pass: price watches first, then statistical monitors, then the companion's routines.

    An account or routine that fails is logged and skipped so the others still run.
    """
    at = at or datetime.now(timezone.utc)
    for user in store.list("user", "system"):
        owner = user["username"]
        try:
            watch_user(store, owner, at)
        except Exception:
            log.exception("Market watch pass failed for one account")
    try:
        monitors.tick(store, at)
    except Exception:
        log.exception("Statistical monitor pass failed")
    routines.tick(store, at)


def start_native(store, jobs=None):
    """The native 60-second loop: watches, and forward paper polls when ``jobs`` is given.

    ``tick`` itself never schedules paper polls: Celery runs ``watches.tick`` and the paper
    poll as separate beat tasks, so only this loop pairs them.
    """
    stopped = Event()

    def run():
        while not stopped.wait(60):
            try:
                tick(store)
            except Exception:
                log.exception("Watch scheduler tick failed")
            if jobs is not None:
                try:
                    paper_bots.tick(store, jobs)
                except Exception:
                    log.exception("Paper poll scheduler tick failed")

    thread = Thread(target=run, name="quantara-market-watches", daemon=True)
    thread.start()
    return stopped
