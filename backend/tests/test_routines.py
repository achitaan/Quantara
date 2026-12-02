"""Proactive routines and the settings that control them."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
import os
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import pytest

from quantara import routine_settings as cfg
from quantara import routines, timeline, watches
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Record, Store
from quantara.market import calendar

BASE = "/api/v1/companion/"
OWNER = "demo"


@pytest.fixture
def ws(tmp_path):
    config = replace(
        Settings(),
        runtime=tmp_path,
        database_url="sqlite:///" + str(tmp_path / "routines.db"),
    )
    with TestClient(create_app(config)) as client:
        client.post(
            "/api/v1/auth/login",
            json={"username": OWNER, "password": os.environ["TEAM_PASSWORD"]},
        ).raise_for_status()
        yield client, client.app.state.store


def local(y, m, d, h=0, mi=0, name="America/Toronto"):
    return datetime(y, m, d, h, mi, tzinfo=ZoneInfo(name)).astimezone(timezone.utc)


def put(client, **body):
    response = client.put(BASE + "settings", json=body)
    assert response.is_success, response.text
    return response.json()


def posted(client, routine=None):
    rows = client.get(BASE + "timeline?limit=100").json()["entries"]
    return [e for e in rows if routine is None or e["meta"].get("routine") == routine]


def tx(ident, kind, stamp, **fields):
    return {"external_id": ident, "timestamp": stamp, "type": kind, **fields}


def portfolio(store, transactions, owner=OWNER, name="Core"):
    return store.create(
        "portfolio",
        owner,
        {"name": name, "currency": "USD", "transactions": transactions},
    )


def add_tx(store, record, transaction):
    with store.edit("portfolio", record["id"], OWNER) as saved:
        saved["transactions"] = [*saved["transactions"], transaction]


CONCENTRATED = [
    tx("d1", "deposit", "2025-01-02T14:30:00Z", amount=10000),
    tx("b1", "buy", "2025-01-03T14:30:00Z", symbol="AAPL", quantity=80, price=100),
]


def add_job(
    store, owner, op, status, updated, error=None, arguments=None, created=None
):
    value = {
        "operation": op,
        "arguments": arguments or {},
        "status": status,
        "progress": 1,
        "message": status,
        "created_at": created or updated,
        "updated_at": updated,
        "result": None,
        "error": error,
        "details": {},
    }
    ident = timeline.stable_key(owner, op, status, updated, str(arguments))
    with store.sessions.begin() as session:
        session.add(
            Record(
                id=ident,
                kind="job",
                owner=owner,
                payload=value,
                created_at=created or updated,
            )
        )
    return ident


# --- settings -----------------------------------------------------------------


def test_new_accounts_get_balanced_defaults(ws):
    client, _ = ws
    saved = client.get(BASE + "settings").json()
    assert saved == cfg.CompanionSettings().model_dump(mode="json")
    assert saved["proactivity"] == "balanced"
    assert saved["timezone"] == "America/Toronto" and saved["tone"] == "brief"
    enabled = {k for k, v in saved["routines"].items() if v["enabled"]}
    assert enabled == cfg.PRESETS["balanced"]
    assert saved["quiet_hours"] == {"enabled": True, "start": "22:00", "end": "07:00"}


def test_presets_apply_and_individual_toggles_turn_the_level_to_custom(ws):
    client, _ = ws

    def enabled(saved):
        return {k for k, v in saved["routines"].items() if v["enabled"]}

    quiet = put(client, proactivity="quiet")
    assert quiet["proactivity"] == "quiet"
    assert enabled(quiet) == {"portfolio_check", "cash_flow"}
    custom = put(client, routines={"morning_brief": {"enabled": True}})
    assert custom["proactivity"] == "custom"
    assert enabled(custom) == {"portfolio_check", "cash_flow", "morning_brief"}
    # Turning on exactly the balanced set again reads as balanced.
    back = put(
        client,
        routines={
            "closing_brief": {"enabled": True},
            "weekly_review": {"enabled": True},
        },
    )
    assert back["proactivity"] == "balanced"
    engaged = put(client, proactivity="engaged")
    assert engaged["proactivity"] == "engaged" and enabled(engaged) == set(
        cfg.ROUTINE_IDS
    )
    # A named level wins over older toggles but not over toggles in the same request.
    mixed = put(client, proactivity="quiet", routines={"follow_up": {"enabled": True}})
    assert mixed["proactivity"] == "custom" and "follow_up" in enabled(mixed)
    # "custom" leaves the flags alone.
    assert put(client, proactivity="custom")["routines"] == mixed["routines"]
    assert client.get(BASE + "settings").json() == put(client, tone="brief")


def test_partial_updates_keep_the_rest_and_bad_values_are_rejected_clearly(ws):
    client, _ = ws
    before = client.get(BASE + "settings").json()
    changed = put(
        client,
        tone="detailed",
        quiet_hours={"end": "06:30"},
        routines={
            "cash_flow": {"days_ahead": 14},
            "weekly_review": {"weekday": "monday"},
        },
    )
    assert changed["tone"] == "detailed"
    assert changed["quiet_hours"] == {"enabled": True, "start": "22:00", "end": "06:30"}
    assert changed["routines"]["cash_flow"]["days_ahead"] == 14
    assert changed["routines"]["cash_flow"]["starting_balance"] == 0
    assert changed["routines"]["weekly_review"] == {
        "enabled": True,
        "weekday": "monday",
        "time": "17:00",
    }
    assert changed["timezone"] == before["timezone"]
    saved = client.get(BASE + "settings").json()

    rejected = [
        {"routines": {"daily_poem": {"enabled": True}}},
        {"routines": {"cash_flow": {"days_ahead": 0}}},
        {"routines": {"cash_flow": {"days_ahead": 91}}},
        {"routines": {"portfolio_check": {"concentration_limit_percent": 0}}},
        {"routines": {"portfolio_check": {"concentration_limit_percent": 101}}},
        {"routines": {"follow_up": {"after_days": 31}}},
        {"routines": {"morning_brief": {"time": "25:00"}}},
        {"routines": {"morning_brief": {"time": "8:30"}}},
        {"routines": {"morning_brief": {"enabled": "maybe"}}},
        {"quiet_hours": {"start": "07:00", "end": "07:00"}},
        {"timezone": "Mars/Olympus"},
        {"timezone": "../etc/passwd"},
        {"tone": "chatty"},
        {"tone": None},
        {"surprise": 1},
        {"weekdays_only": True, "routines": {"weekly_review": {"weekday": "sunday"}}},
    ]
    for body in rejected:
        response = client.put(BASE + "settings", json=body)
        assert response.status_code == 422, body
    unknown = client.put(BASE + "settings", json={"routines": {"daily_poem": {}}}).text
    assert "Unknown routine 'daily_poem'" in unknown and "morning_brief" in unknown
    assert (
        "Unknown time zone"
        in client.put(BASE + "settings", json={"timezone": "Mars/Olympus"}).text
    )
    assert client.get(BASE + "settings").json() == saved


def test_time_zone_data_is_available_and_validated():
    # tzdata ships with pandas, which the app already requires; Windows has no system zone data.
    assert cfg.zone_data_available()
    assert cfg.CompanionSettings(timezone="Asia/Tokyo").timezone == "Asia/Tokyo"
    with pytest.raises(ValueError, match="Unknown time zone"):
        cfg.CompanionSettings(timezone="Nowhere/City")


def test_quiet_hours_windows_may_wrap_midnight():
    wrap = cfg.QuietHours(start="22:00", end="07:00")
    flat = cfg.QuietHours(start="12:00", end="14:00")
    zone = ZoneInfo("America/Toronto")

    def probe(quiet, h, m=0):
        return cfg.in_quiet(quiet, datetime(2025, 3, 3, h, m, tzinfo=zone))

    assert [probe(wrap, h) for h in (21, 22, 23, 2, 6)] == [
        False,
        True,
        True,
        True,
        True,
    ]
    assert [probe(wrap, 7), probe(wrap, 12)] == [False, False]
    assert [
        probe(flat, 11, 59),
        probe(flat, 12),
        probe(flat, 13, 59),
        probe(flat, 14),
    ] == [False, True, True, False]
    assert not cfg.in_quiet(
        cfg.QuietHours(enabled=False), datetime(2025, 3, 3, 23, tzinfo=zone)
    )
    due = local(2025, 3, 3, 23, 30)
    assert cfg.quiet_end_after(wrap, due, zone) == local(2025, 3, 4, 7)
    assert cfg.quiet_end_after(wrap, local(2025, 3, 4, 3), zone) == local(2025, 3, 4, 7)
    assert cfg.quiet_end_after(wrap, local(2025, 3, 4, 8), zone) == local(2025, 3, 4, 8)


def test_local_times_follow_daylight_saving_changes():
    zone = ZoneInfo("America/Toronto")
    eight_thirty = time(8, 30)
    assert cfg.at_local(date(2025, 3, 7), eight_thirty, zone) == datetime(
        2025, 3, 7, 13, 30, tzinfo=timezone.utc
    )
    assert cfg.at_local(date(2025, 3, 10), eight_thirty, zone) == datetime(
        2025, 3, 10, 12, 30, tzinfo=timezone.utc
    )
    # 02:30 does not exist on 9 March 2025; it lands just after the gap, once.
    assert cfg.at_local(date(2025, 3, 9), time(2, 30), zone) == datetime(
        2025, 3, 9, 7, 30, tzinfo=timezone.utc
    )
    # 01:30 happens twice on 2 November 2025; the first one is used.
    assert cfg.at_local(date(2025, 11, 2), time(1, 30), zone) == datetime(
        2025, 11, 2, 5, 30, tzinfo=timezone.utc
    )


def test_theme_defaults_to_light_without_overwriting_a_saved_choice(ws):
    client, _ = ws
    assert client.get("/api/v1/settings").json() == {"watchlist": [], "theme": "light"}
    assert (
        client.put("/api/v1/settings", json={"watchlist": ["AAPL"]}).json()["theme"]
        == "light"
    )
    assert (
        client.put("/api/v1/settings", json={"watchlist": [], "theme": "dark"}).json()[
            "theme"
        ]
        == "dark"
    )
    # Leaving the theme out no longer resets it to the default.
    kept = client.put("/api/v1/settings", json={"watchlist": ["MSFT"]}).json()
    assert (kept["watchlist"], kept["theme"]) == (["MSFT"], "dark")


# --- scheduled routines ------------------------------------------------------------


def morning(client):
    return posted(client, "morning_brief")


def test_morning_brief_posts_once_per_session_across_repeated_and_overlapping_ticks(
    ws, tmp_path
):
    client, store = ws
    portfolio(store, CONCENTRATED)
    store.create(
        "watch",
        OWNER,
        {
            "symbol": "AMD",
            "direction": "below",
            "percent": 3,
            "enabled": True,
            "status": "Watching",
            "revision": "r",
            "started_at": "2025-01-01T00:00:00+00:00",
        },
    )
    assert morning(client) == []
    routines.tick(
        store, local(2025, 3, 3, 7, 50)
    )  # first sight: the routine is armed, nothing is late-delivered
    routines.tick(store, local(2025, 3, 3, 8, 29))
    assert morning(client) == []
    routines.tick(store, local(2025, 3, 3, 8, 31))
    routines.tick(store, local(2025, 3, 3, 8, 32))
    routines.tick(store, local(2025, 3, 3, 10, 0))
    # The native thread and a Celery worker each have their own store on the same database.
    other = Store("sqlite:///" + str(tmp_path / "routines.db"))
    with ThreadPoolExecutor(4) as pool:
        list(
            pool.map(
                lambda s: routines.tick(s, local(2025, 3, 3, 8, 40)),
                [store, other, store, other],
            )
        )
    [entry] = morning(client)
    assert entry["role"] == "brief"
    assert entry["key"] == "routine:morning_brief:2025-03-03"
    assert "recorded cash 2,000.00 USD" in entry["content"]
    assert "AAPL: 80" in entry["content"] and "AMD below 3%" in entry["content"]
    assert "Live market prices are not recorded" in entry["content"]
    meta = entry["meta"]
    assert meta["routine"] == "morning_brief" and meta["period"] == "2025-03-03"
    assert meta["as_of"] == local(2025, 3, 3, 8, 31).isoformat()
    assert {s["name"] for s in meta["sources"]} >= {
        "Recorded portfolio transactions",
        "Price watch observations",
    }
    assert meta["holdings"] == {"AAPL": 80}
    # Next session. The weekend and a market holiday (Good Friday) have none.
    routines.tick(store, local(2025, 3, 4, 8, 31))
    routines.tick(store, local(2025, 3, 8, 8, 31))
    routines.tick(store, local(2025, 3, 9, 8, 31))
    assert [e["meta"]["period"] for e in morning(client)] == [
        "2025-03-03",
        "2025-03-04",
    ]
    routines.tick(store, local(2025, 4, 16, 8, 31))
    routines.tick(store, local(2025, 4, 17, 8, 31))
    routines.tick(store, local(2025, 4, 18, 8, 31))
    routines.tick(store, local(2025, 4, 18, 9, 0))
    periods = [e["meta"]["period"] for e in morning(client)]
    assert periods[-2:] == ["2025-04-16", "2025-04-17"] and "2025-04-18" not in periods
    other.engine.dispose()


def test_morning_brief_is_never_delivered_for_a_time_before_it_was_armed_or_long_after(
    ws,
):
    client, store = ws
    portfolio(store, CONCENTRATED)
    routines.tick(store, local(2025, 3, 3, 15, 0))  # first sight is after 08:30
    assert morning(client) == []
    routines.tick(store, local(2025, 3, 4, 15, 0))  # more than six hours late
    assert morning(client) == []
    routines.tick(store, local(2025, 3, 5, 8, 30))
    assert len(morning(client)) == 1


def test_morning_brief_says_what_finished_since_the_last_brief_and_when_nothing_is_recorded(
    ws,
):
    client, store = ws
    routines.tick(store, local(2025, 3, 3, 7, 0))
    routines.tick(store, local(2025, 3, 3, 8, 31))
    assert morning(client) == []  # nothing recorded: stay silent instead of padding
    assert (
        client.get(BASE + "routines").json()[0]["last_result"]["status"]
        == "nothing_to_report"
    )
    add_job(store, OWNER, "backtest", "complete", "2025-03-03T15:00:00+00:00")
    add_job(
        store,
        OWNER,
        "risk",
        "failed",
        "2025-03-03T16:00:00+00:00",
        error="Dataset is missing",
    )
    add_job(store, OWNER, "backtest", "complete", "2025-02-20T15:00:00+00:00")
    routines.tick(store, local(2025, 3, 4, 8, 31))
    [entry] = morning(client)
    assert "Completed: 1 backtest." in entry["content"]
    assert "Failed: risk analysis (Dataset is missing)." in entry["content"]
    assert "US markets open 09:30–16:00" in entry["content"]


def test_morning_brief_defers_through_quiet_hours_that_wrap_midnight(ws):
    client, store = ws
    portfolio(store, CONCENTRATED)
    put(client, routines={"morning_brief": {"time": "23:30"}})
    routines.tick(store, local(2025, 3, 3, 12, 0))
    routines.tick(store, local(2025, 3, 3, 23, 40))  # due 23:30, inside 22:00-07:00
    routines.tick(store, local(2025, 3, 4, 6, 59))
    assert morning(client) == []
    routines.tick(store, local(2025, 3, 4, 7, 0))
    routines.tick(store, local(2025, 3, 4, 7, 1))
    [entry] = morning(client)
    assert entry["meta"]["period"] == "2025-03-03"
    # With the window off, the same brief goes out at its own time.
    put(client, quiet_hours={"enabled": False})
    routines.tick(store, local(2025, 3, 4, 23, 29))
    routines.tick(store, local(2025, 3, 4, 23, 31))
    assert [e["meta"]["period"] for e in morning(client)] == [
        "2025-03-03",
        "2025-03-04",
    ]


def test_quiet_hours_inside_one_day_defer_to_their_end(ws):
    client, store = ws
    portfolio(store, CONCENTRATED)
    put(client, quiet_hours={"start": "08:00", "end": "09:15"})
    routines.tick(store, local(2025, 3, 3, 7, 0))
    routines.tick(store, local(2025, 3, 3, 8, 45))
    assert morning(client) == []
    routines.tick(store, local(2025, 3, 3, 9, 15))
    assert len(morning(client)) == 1


def test_morning_brief_follows_the_time_zone_across_a_daylight_saving_change(ws):
    client, store = ws
    portfolio(store, CONCENTRATED)
    routines.tick(store, local(2025, 3, 7, 7, 0))
    routines.tick(store, datetime(2025, 3, 7, 13, 29, tzinfo=timezone.utc))  # 08:29 EST
    assert morning(client) == []
    routines.tick(store, datetime(2025, 3, 7, 13, 31, tzinfo=timezone.utc))
    assert len(morning(client)) == 1
    # After the clocks change 08:30 is 12:30 UTC, an hour earlier.
    routines.tick(store, datetime(2025, 3, 10, 12, 29, tzinfo=timezone.utc))
    assert len(morning(client)) == 1
    routines.tick(store, datetime(2025, 3, 10, 12, 31, tzinfo=timezone.utc))
    assert [e["meta"]["period"] for e in morning(client)] == [
        "2025-03-07",
        "2025-03-10",
    ]
    # A different zone moves the same wall-clock time.
    put(client, timezone="Asia/Tokyo")
    routines.tick(store, local(2025, 3, 11, 7, 0, "Asia/Tokyo"))
    routines.tick(store, local(2025, 3, 11, 8, 31, "Asia/Tokyo"))
    assert morning(client)[-1]["meta"]["period"] == "2025-03-11"


def seed_week(store):
    add_job(store, OWNER, "backtest", "complete", "2025-03-05T15:00:00+00:00")
    add_job(store, OWNER, "cashflow", "complete", "2025-03-06T15:00:00+00:00")
    add_job(
        store,
        OWNER,
        "train",
        "failed",
        "2025-03-06T16:00:00+00:00",
        error="Out of memory",
    )
    with store.sessions.begin() as session:
        timeline.append(
            session,
            OWNER,
            "alert:1",
            "watch",
            "AMD crossed.",
            {"symbol": "AMD"},
            "2025-03-04T15:00:00+00:00",
        )
        timeline.append(
            session,
            OWNER,
            "alert:2",
            "watch",
            "AMD crossed.",
            {"symbol": "AMD"},
            "2025-03-05T15:00:00+00:00",
        )
        timeline.append(
            session,
            OWNER,
            "alert:3",
            "watch",
            "NVDA crossed.",
            {"symbol": "NVDA"},
            "2025-02-20T15:00:00+00:00",
        )
    portfolio(
        store,
        [
            tx("d1", "deposit", "2025-01-02T14:30:00Z", amount=10000),
            tx(
                "b1",
                "buy",
                "2025-01-03T14:30:00Z",
                symbol="AAPL",
                quantity=10,
                price=100,
            ),
            tx(
                "b2",
                "buy",
                "2025-03-04T14:30:00Z",
                symbol="AAPL",
                quantity=5,
                price=110,
            ),
            tx(
                "b3",
                "buy",
                "2025-03-05T14:30:00Z",
                symbol="MSFT",
                quantity=2,
                price=400,
            ),
        ],
    )
    store.create(
        "paper",
        OWNER,
        {
            "name": "Alpha",
            "status": "running",
            "mode": "forward",
            "stale": False,
            "state": {
                "fills": [
                    {"timestamp": "2025-03-05T15:00:00+00:00"},
                    {"timestamp": "2025-03-06T15:00:00+00:00"},
                    {"timestamp": "2025-01-06T15:00:00+00:00"},
                ],
                "equity": [
                    {"timestamp": "2025-03-06T15:00:00+00:00", "equity": 100250.5}
                ],
            },
        },
    )


def test_weekly_review_posts_once_a_week_and_summarises_the_recorded_week(ws):
    client, store = ws
    seed_week(store)

    def review():
        return posted(client, "weekly_review")

    routines.tick(store, local(2025, 3, 7, 9, 0))
    routines.tick(store, local(2025, 3, 7, 16, 59))
    assert review() == []
    routines.tick(store, local(2025, 3, 7, 17, 1))
    routines.tick(store, local(2025, 3, 7, 17, 2))
    routines.tick(store, local(2025, 3, 7, 20, 0))
    [entry] = review()
    assert entry["role"] == "brief" and entry["key"] == "routine:weekly_review:2025-W10"
    text = entry["content"]
    assert (
        "2 completed (1 backtest, 1 cash-flow forecast); 1 failed (1 model training run)"
        in text
    )
    assert "AMD: 2 alerts" in text and "NVDA" not in text
    assert "Alpha (running): 2 fills; latest recorded equity 100,250.50" in text
    assert (
        "Core: 2 transactions recorded; AAPL 10 → 15; MSFT 0 → 2; cash 9,000.00 USD → 7,650.00 USD"
        in text
    )
    assert entry["meta"]["routine"] == "weekly_review"
    assert (
        entry["meta"]["window_start"]
        == (local(2025, 3, 7, 17, 1) - timedelta(days=7)).isoformat()
    )
    routines.tick(store, local(2025, 3, 8, 12, 0))
    assert len(review()) == 1
    routines.tick(
        store, local(2025, 3, 14, 17, 5)
    )  # armed since, nothing recorded: no padding
    assert len(review()) == 1
    assert (
        client.get(BASE + "routines").json()[4]["last_result"]["status"]
        == "nothing_to_report"
    )


def test_weekly_review_on_a_daylight_saving_gap_and_with_weekdays_only(ws):
    client, store = ws
    seed_week(store)
    put(
        client,
        routines={"weekly_review": {"weekday": "sunday", "time": "02:30"}},
        quiet_hours={"enabled": False},
    )
    routines.tick(store, local(2025, 3, 8, 12, 0))
    # 02:30 does not exist on Sunday 9 March; the review is due at 03:30 EDT (07:30 UTC).
    routines.tick(store, datetime(2025, 3, 9, 7, 29, tzinfo=timezone.utc))
    assert posted(client, "weekly_review") == []
    routines.tick(store, datetime(2025, 3, 9, 7, 31, tzinfo=timezone.utc))
    routines.tick(store, datetime(2025, 3, 9, 8, 31, tzinfo=timezone.utc))
    assert len(posted(client, "weekly_review")) == 1
    # Weekdays only refuses a weekend review outright instead of silently never posting it.
    assert (
        client.put(BASE + "settings", json={"weekdays_only": True}).status_code == 422
    )
    put(client, weekdays_only=True, routines={"weekly_review": {"weekday": "friday"}})


def test_weekdays_only_holds_condition_routines_until_the_next_weekday(ws):
    client, store = ws
    portfolio(store, CONCENTRATED)
    put(client, weekdays_only=True)
    routines.tick(store, local(2025, 3, 8, 12, 0))  # Saturday
    routines.tick(store, local(2025, 3, 9, 12, 0))  # Sunday
    assert posted(client, "portfolio_check") == []
    routines.tick(store, local(2025, 3, 10, 12, 0))
    assert len(posted(client, "portfolio_check")) == 1


# --- the closing brief -----------------------------------------------------------------


def closed_watch(store, session="2025-03-03"):
    closing = calendar().session_close(session).to_pydatetime()
    watch = store.create(
        "watch",
        OWNER,
        {
            "symbol": "AMD",
            "direction": "below",
            "percent": 3,
            "enabled": True,
            "status": "Watching",
            "revision": "r1",
            "started_at": "2025-03-01T00:00:00+00:00",
            "observed_at": closing.isoformat(),
            "closed_session": session,
            "close": 99.5,
            "change": -0.5,
        },
    )
    return watch, closing


def test_closing_brief_keeps_its_behaviour_but_respects_enabled_quiet_hours_and_staleness(
    ws, monkeypatch
):
    client, store = ws
    monkeypatch.setattr(
        watches.market,
        "fetch_market",
        lambda *_: pytest.fail("no market fetch expected"),
    )
    watch, closing = closed_watch(store)
    put(client, routines={"closing_brief": {"enabled": False}})
    watches.tick(store, closing + timedelta(minutes=1))
    assert posted(client, "closing_brief") == []
    put(
        client,
        routines={"closing_brief": {"enabled": True}},
        quiet_hours={"start": "15:00", "end": "18:00"},
    )
    watches.tick(
        store, closing + timedelta(minutes=1)
    )  # 16:01 Toronto: inside quiet hours
    assert posted(client, "closing_brief") == []
    watches.tick(store, local(2025, 3, 3, 18, 0))
    watches.tick(store, local(2025, 3, 3, 18, 1))
    [brief] = posted(client, "closing_brief")
    assert brief["role"] == "brief" and brief["key"] == "brief:2025-03-03"
    assert "AMD closed at 99.50 (-0.50% from the previous close)." in brief["content"]
    assert (
        brief["meta"]["source"] == "Yahoo Finance"
        and brief["meta"]["period"] == "2025-03-03"
    )
    assert client.get(BASE + "routines").json()[1]["last_result"]["status"] == "posted"
    # A brief held back for more than a day and a half is dropped, not delivered stale.
    cal = calendar()
    tuesday = cal.session_close("2025-03-04").to_pydatetime()
    with store.edit("watch", watch["id"], OWNER) as saved:
        saved["closed_session"] = "2025-03-04"
    watches.closing_brief(
        store,
        OWNER,
        cal.date_to_session("2025-03-04"),
        tuesday,
        tuesday + timedelta(hours=40),
    )
    assert len(posted(client, "closing_brief")) == 1
    watches.closing_brief(
        store,
        OWNER,
        cal.date_to_session("2025-03-04"),
        tuesday,
        tuesday + timedelta(hours=10),
    )
    assert len(posted(client, "closing_brief")) == 2


def test_balanced_accounts_still_get_one_closing_brief_per_session(ws, monkeypatch):
    client, store = ws
    monkeypatch.setattr(
        watches.market,
        "fetch_market",
        lambda *_: pytest.fail("no market fetch expected"),
    )
    _, closing = closed_watch(store)
    for minutes in (1, 2, 30):
        watches.tick(store, closing + timedelta(minutes=minutes))
    assert len(posted(client, "closing_brief")) == 1


# --- condition routines ------------------------------------------------------------------


def checks(client):
    return posted(client, "portfolio_check")


def test_portfolio_check_reports_a_breach_once_and_then_only_real_changes(ws):
    client, store = ws
    record = portfolio(store, CONCENTRATED)
    t = local(2025, 3, 3, 12, 0)
    routines.tick(store, t)
    [first] = checks(client)
    assert (
        first["role"] == "watch"
        and "AAPL is 80.0% of the portfolio, above your 35% limit." in first["content"]
    )
    assert "not live market prices" in first["content"]
    assert (
        first["meta"]["largest_position"]["symbol"] == "AAPL"
        and first["meta"]["routine"] == "portfolio_check"
    )
    assert first["meta"]["sources"][0]["name"] == "Recorded portfolio transactions"
    for minutes in (5, 16, 40, 120):
        routines.tick(store, t + timedelta(minutes=minutes))
    assert len(checks(client)) == 1
    add_tx(
        store,
        record,
        tx("b2", "buy", "2025-03-04T14:30:00Z", symbol="MSFT", quantity=10, price=100),
    )
    routines.tick(store, t + timedelta(hours=3))
    routines.tick(store, t + timedelta(hours=4))
    first, second = checks(client)
    assert (
        "MSFT: new position of 10" in second["content"]
        and "Recorded cash: 2,000.00 USD → 1,000.00 USD" in second["content"]
    )
    assert "above your 35% limit" not in second["content"]  # already reported
    assert [e["meta"]["breach"] for e in checks(client)] == [True, False]


def test_portfolio_check_stays_silent_when_nothing_is_wrong_or_changed(ws):
    client, store = ws
    record = portfolio(
        store,
        [
            tx("d1", "deposit", "2025-01-02T14:30:00Z", amount=10000),
            tx(
                "b1",
                "buy",
                "2025-01-03T14:30:00Z",
                symbol="AAPL",
                quantity=20,
                price=100,
            ),
            tx(
                "b2",
                "buy",
                "2025-01-03T14:30:00Z",
                symbol="MSFT",
                quantity=20,
                price=100,
            ),
            tx(
                "b3",
                "buy",
                "2025-01-03T14:30:00Z",
                symbol="NVDA",
                quantity=20,
                price=100,
            ),
        ],
    )
    t = local(2025, 3, 3, 12, 0)
    routines.tick(store, t)
    result = client.get(BASE + "routines").json()[2]["last_result"]
    assert checks(client) == [] and result["status"] == "nothing_to_report"
    assert "within your 35% limit" in result["message"]
    add_tx(store, record, tx("d2", "deposit", "2025-03-04T14:30:00Z", amount=100))
    routines.tick(store, t + timedelta(hours=1))
    assert checks(client) == []  # a 1% cash change is not material
    add_tx(store, record, tx("d3", "deposit", "2025-03-04T15:30:00Z", amount=3000))
    routines.tick(store, t + timedelta(hours=2))
    [entry] = checks(client)
    assert "Recorded cash: 4,000.00 USD → 7,100.00 USD" in entry["content"]
    # A lower limit than the largest position's share now matters; raising it later is silent.
    put(client, routines={"portfolio_check": {"concentration_limit_percent": 10}})
    routines.tick(store, t + timedelta(hours=3))
    assert (
        len(checks(client)) == 2
        and "above your 10% limit" in checks(client)[-1]["content"]
    )
    put(client, routines={"portfolio_check": {"concentration_limit_percent": 90}})
    routines.tick(store, t + timedelta(hours=4))
    assert len(checks(client)) == 2


def test_holdings_are_valued_at_the_last_recorded_trade_price_adjusted_for_splits(ws):
    _, store = ws
    record = portfolio(
        store,
        [
            tx("d1", "deposit", "2025-01-02T14:30:00Z", amount=5000),
            tx(
                "b1",
                "buy",
                "2025-01-03T14:30:00Z",
                symbol="AAPL",
                quantity=10,
                price=100,
            ),
            tx("s1", "split", "2025-02-03T14:30:00Z", symbol="AAPL", quantity=2),
        ],
    )
    v = routines.valuation(record)
    assert (
        v["positions"]["AAPL"]["quantity"] == 20
        and v["positions"]["AAPL"]["price"] == 50
    )
    assert (
        v["held"] == 1000
        and v["total"] == 5000
        and v["latest_record"].startswith("2025-02-03")
    )
    broken = store.create(
        "portfolio",
        OWNER,
        {
            "name": "Bad",
            "currency": "USD",
            "transactions": [
                tx(
                    "s",
                    "sell",
                    "2025-01-03T14:30:00Z",
                    symbol="AAPL",
                    quantity=5,
                    price=1,
                )
            ],
        },
    )
    with pytest.raises(routines.Unavailable, match="Insufficient AAPL"):
        routines.valuation(broken)


def seed_cashbook(store, owner=OWNER):
    rows = []
    for i, day in enumerate(("2025-01-05", "2025-02-04", "2025-03-06")):
        rows.append(
            {
                "external_id": f"rent{i}",
                "timestamp": day + "T12:00:00+00:00",
                "amount": -1500,
                "category": "rent",
                "currency": "CAD",
            }
        )
    for i, day in enumerate(("2025-01-01", "2025-01-31", "2025-03-02")):
        rows.append(
            {
                "external_id": f"pay{i}",
                "timestamp": day + "T12:00:00+00:00",
                "amount": 3000,
                "category": "salary",
                "currency": "CAD",
            }
        )
    store.create(
        "cashbook",
        owner,
        {"transactions": sorted(rows, key=lambda r: r["timestamp"])},
        "cashbook:" + owner,
    )


def test_cash_flow_announces_each_upcoming_payment_and_shortfall_once(ws):
    client, store = ws
    seed_cashbook(store)

    def flows():
        return posted(client, "cash_flow")

    put(client, routines={"cash_flow": {"starting_balance": -4000}})
    t = local(2025, 4, 3, 12, 0)  # rent is next due on 5 April
    routines.tick(store, t)
    [entry] = flows()
    assert entry["role"] == "watch"
    assert "2025-04-05 · rent · -1,500.00 CAD" in entry["content"]
    assert (
        "balance would fall below zero on 2025-04-05 (about -1,000.00 CAD)"
        in entry["content"]
    )
    assert "starting balance -4,000.00 CAD" in entry["content"]
    assert entry["meta"]["shortfall"]["date"] == "2025-04-05" and entry["meta"][
        "recorded_through"
    ].startswith("2025-03-06")
    for hours in (2, 5, 20):
        routines.tick(store, t + timedelta(hours=hours))
    assert len(flows()) == 1
    # The next month's rent and shortfall are new items and are announced when they enter the window.
    routines.tick(store, local(2025, 5, 3, 12, 0))
    assert len(flows()) == 2


def test_cash_flow_stays_silent_without_anything_due_and_says_when_nothing_is_recorded(
    ws,
):
    client, store = ws
    t = local(2025, 4, 3, 12, 0)
    routines.tick(store, t)
    info = client.get(BASE + "routines").json()[3]
    assert info["last_result"] == {
        "status": "nothing_to_report",
        "message": "No cash-flow transactions are recorded.",
        "at": t.isoformat(),
        "entry_id": None,
    }
    seed_cashbook(store)
    put(client, routines={"cash_flow": {"days_ahead": 1}})
    routines.tick(store, t + timedelta(hours=2))
    assert posted(client, "cash_flow") == []
    assert (
        "No recurring payment or shortfall"
        in client.get(BASE + "routines").json()[3]["last_result"]["message"]
    )


def test_follow_up_nudges_each_loose_end_and_at_most_once_a_day(ws):
    client, store = ws
    put(client, proactivity="engaged")

    def follow():
        return posted(client, "follow_up")

    add_job(
        store,
        OWNER,
        "backtest",
        "failed",
        "2025-03-03T10:00:00+00:00",
        error="Dataset missing",
        arguments={"a": 1},
    )
    add_job(
        store,
        OWNER,
        "risk",
        "failed",
        "2025-03-03T10:00:00+00:00",
        error="Bad weights",
        arguments={"b": 1},
    )
    # The same request was run again and finished, so the risk failure is not a loose end.
    add_job(
        store,
        OWNER,
        "risk",
        "complete",
        "2025-03-04T10:00:00+00:00",
        arguments={"b": 1},
        created="2025-03-04T10:00:00+00:00",
    )
    add_job(store, OWNER, "train", "failed", "2025-03-05T10:00:00+00:00")  # too recent
    t = local(2025, 3, 6, 12, 0)
    routines.tick(store, t)
    [entry] = follow()
    assert (
        entry["role"] == "assistant" and entry["key"] == "routine:follow_up:2025-03-06"
    )
    assert (
        "A backtest failed on 2025-03-03 and has not been retried: Dataset missing."
        in entry["content"]
    )
    assert "risk" not in entry["content"] and "training" not in entry["content"]
    routines.tick(store, t + timedelta(hours=1, minutes=30))
    # A new loose end later the same day waits for tomorrow.
    add_job(
        store,
        OWNER,
        "cashflow",
        "failed",
        "2025-03-03T11:00:00+00:00",
        error="Too short",
    )
    routines.tick(store, t + timedelta(hours=3))
    assert len(follow()) == 1
    routines.tick(store, t + timedelta(days=1))
    second = follow()[-1]
    assert (
        len(follow()) == 2
        and "cash-flow forecast failed" in second["content"]
        and "backtest" not in second["content"]
    )
    routines.tick(store, t + timedelta(days=2))
    assert len(follow()) == 2
    # An unresolved item is mentioned again after a week.
    routines.tick(store, t + timedelta(days=9))
    assert len(follow()) == 3


def test_follow_up_covers_paused_paper_accounts_and_watches_without_a_price_feed(ws):
    client, store = ws
    put(client, proactivity="engaged", routines={"follow_up": {"after_days": 2}})
    store.create(
        "paper",
        OWNER,
        {"name": "Alpha", "status": "paused", "mode": "replay", "stale": False},
    )
    store.create(
        "paper",
        OWNER,
        {
            "name": "Beta",
            "status": "running",
            "mode": "forward",
            "stale": True,
            "last_feed_timestamp": "2025-03-01T21:00:00+00:00",
        },
    )
    store.create(
        "watch",
        OWNER,
        {
            "symbol": "AMD",
            "direction": "below",
            "percent": 3,
            "enabled": True,
            "status": "Price feed stale or unavailable",
            "revision": "r",
            "started_at": "2025-03-01T00:00:00+00:00",
            "observed_at": "2025-03-01T21:00:00+00:00",
        },
    )
    routines.tick(store, local(2025, 3, 6, 12, 0))
    [first] = posted(client, "follow_up")
    # A pause has no recorded time, so it is counted from when it was first noticed.
    assert "Alpha" not in first["content"]
    assert (
        "Paper account Beta has had no fresh market data since 2025-03-01."
        in first["content"]
    )
    assert (
        "price watch for AMD has had no available price feed since 2025-03-01"
        in first["content"]
    )
    routines.tick(store, local(2025, 3, 8, 12, 0))
    second = posted(client, "follow_up")[-1]
    assert (
        "Paper account Alpha has been paused since at least 2025-03-06"
        in second["content"]
    )


def test_follow_up_is_off_for_balanced_accounts(ws):
    client, store = ws
    add_job(store, OWNER, "backtest", "failed", "2025-03-03T10:00:00+00:00")
    routines.tick(store, local(2025, 3, 6, 12, 0))
    assert posted(client, "follow_up") == []


def test_condition_routines_wait_out_quiet_hours_without_dropping_the_item(ws):
    client, store = ws
    portfolio(store, CONCENTRATED)
    routines.tick(store, local(2025, 3, 3, 23, 0))
    routines.tick(store, local(2025, 3, 4, 6, 0))
    assert posted(client, "portfolio_check") == []
    routines.tick(store, local(2025, 3, 4, 7, 0))
    assert len(posted(client, "portfolio_check")) == 1


# --- run now ----------------------------------------------------------------------------


@pytest.fixture
def at_noon(monkeypatch):
    moment = local(2025, 3, 8, 12, 0)  # a Saturday, so no schedule is near
    monkeypatch.setattr(routines, "utcnow", lambda: moment)
    return moment


def run(client, routine):
    response = client.post(BASE + f"routines/{routine}/run")
    assert response.is_success, response.text
    return response.json()


def test_run_now_posts_regardless_of_schedule_quiet_hours_and_enabled_flag(
    ws, at_noon, monkeypatch
):
    client, store = ws
    portfolio(store, CONCENTRATED)
    put(
        client,
        routines={"morning_brief": {"enabled": False}},
        quiet_hours={"start": "11:00", "end": "13:00"},
    )
    result = run(client, "morning_brief")
    assert result["status"] == "posted" and result["routine"] == "morning_brief"
    entry = result["entry"]
    assert (
        entry["role"] == "brief"
        and entry["meta"]["manual"] is True
        and "Morning brief" in entry["content"]
    )
    assert "US markets are closed today." in entry["content"]
    again = run(
        client, "morning_brief"
    )  # a double click in the same minute is not a second post
    assert again["entry"]["id"] == entry["id"]
    monkeypatch.setattr(routines, "utcnow", lambda: at_noon + timedelta(minutes=2))
    assert run(client, "morning_brief")["entry"]["id"] != entry["id"]
    state = client.get(BASE + "routines").json()[0]
    assert (
        state["last_result"]["status"] == "posted"
        and state["last_result"]["entry_id"] is not None
    )
    assert state["enabled"] is False and state["next_due_at"] is None


def test_run_now_does_not_use_up_the_scheduled_period(ws):
    client, store = ws
    portfolio(store, CONCENTRATED)
    routines.tick(store, local(2025, 3, 3, 7, 0))
    routines.run_now(store, OWNER, "morning_brief", local(2025, 3, 3, 8, 0))
    routines.tick(store, local(2025, 3, 3, 8, 31))
    keys = [e["key"] for e in posted(client, "morning_brief")]
    assert len(keys) == 2 and "routine:morning_brief:2025-03-03" in keys


def test_run_now_reports_nothing_to_report_with_the_reason(ws, at_noon):
    client, store = ws
    for routine in (
        "morning_brief",
        "portfolio_check",
        "cash_flow",
        "weekly_review",
        "follow_up",
        "closing_brief",
    ):
        result = run(client, routine)
        assert (
            result["status"] == "nothing_to_report"
            and result["entry"] is None
            and result["message"]
        ), routine
    assert client.get(BASE + "timeline").json()["entries"] == []
    portfolio(
        store,
        [
            tx("d1", "deposit", "2025-01-02T14:30:00Z", amount=10000),
            tx(
                "b1",
                "buy",
                "2025-01-03T14:30:00Z",
                symbol="AAPL",
                quantity=10,
                price=100,
            ),
            tx(
                "b2",
                "buy",
                "2025-01-03T14:30:00Z",
                symbol="MSFT",
                quantity=10,
                price=100,
            ),
            tx(
                "b3",
                "buy",
                "2025-01-03T14:30:00Z",
                symbol="NVDA",
                quantity=10,
                price=100,
            ),
        ],
    )
    result = run(client, "portfolio_check")
    assert result["entry"] is None and "within your 35% limit" in result["message"]


def test_run_now_reports_the_current_condition_even_if_it_was_already_announced(
    ws, at_noon
):
    client, store = ws
    portfolio(store, CONCENTRATED)
    routines.tick(store, at_noon)
    assert len(posted(client, "portfolio_check")) == 1
    result = run(client, "portfolio_check")
    assert (
        result["status"] == "posted"
        and "above your 35% limit" in result["entry"]["content"]
    )
    routines.tick(store, at_noon + timedelta(hours=1))
    assert len(posted(client, "portfolio_check")) == 2  # the scheduled one stays quiet


def test_run_now_says_why_a_routine_could_not_run(ws, at_noon):
    client, store = ws
    store.create(
        "portfolio",
        OWNER,
        {
            "name": "Bad",
            "currency": "USD",
            "transactions": [
                tx(
                    "s",
                    "sell",
                    "2025-01-03T14:30:00Z",
                    symbol="AAPL",
                    quantity=5,
                    price=1,
                )
            ],
        },
    )
    result = run(client, "portfolio_check")
    assert (
        result["status"] == "could_not_run"
        and "Insufficient AAPL" in result["message"]
        and result["entry"] is None
    )
    last = client.get(BASE + "routines").json()[2]["last_result"]
    assert last["status"] == "could_not_run"


def test_run_now_closing_brief_and_unknown_routines(ws, at_noon, monkeypatch):
    client, store = ws
    closed_watch(store)
    result = run(client, "closing_brief")
    assert (
        result["status"] == "posted"
        and "AMD closed at 99.50" in result["entry"]["content"]
    )
    assert (
        result["entry"]["meta"]["routine"] == "closing_brief"
        and result["entry"]["key"] != "brief:2025-03-03"
    )
    assert client.post(BASE + "routines/daily_poem/run").status_code == 422


def test_routine_listing_describes_each_routine_and_its_next_due_time(ws, at_noon):
    client, store = ws
    portfolio(store, CONCENTRATED)
    items = client.get(BASE + "routines").json()
    assert [i["id"] for i in items] == list(cfg.ROUTINE_IDS)
    for item in items:
        assert item["title"] and item["description"].endswith(".") and item["schedule"]
    by = {i["id"]: i for i in items}
    assert by["morning_brief"]["schedule"] == "Market days at 08:30"
    assert by["weekly_review"]["schedule"] == "Fridays at 17:00"
    assert (
        by["portfolio_check"]["schedule"]
        == "When a position passes 35% of the portfolio, or your holdings change"
    )
    assert (
        by["cash_flow"]["schedule"]
        == "When a recurring payment or shortfall falls within the next 7 days"
    )
    assert by["follow_up"]["enabled"] is False
    assert (
        by["morning_brief"]["next_due_at"] == local(2025, 3, 10, 8, 30).isoformat()
    )  # Monday after the Saturday
    assert by["weekly_review"]["next_due_at"] == local(2025, 3, 14, 17, 0).isoformat()
    assert (
        by["closing_brief"]["next_due_at"]
        == calendar().session_close("2025-03-10").to_pydatetime().isoformat()
    )
    assert (
        by["portfolio_check"]["next_due_at"] is None
        and by["cash_flow"]["next_due_at"] is None
    )
    assert all(i["last_run_at"] is None and i["last_result"] is None for i in items)
    routines.tick(store, at_noon)
    ran = {i["id"]: i for i in client.get(BASE + "routines").json()}
    assert ran["portfolio_check"]["last_run_at"] == at_noon.isoformat()
    assert ran["portfolio_check"]["last_result"]["status"] == "posted"
    put(client, weekdays_only=True)
    assert (
        "(weekdays only)"
        in {i["id"]: i for i in client.get(BASE + "routines").json()}["cash_flow"][
            "schedule"
        ]
    )


# --- inbox ----------------------------------------------------------------------------


def seed_entries(store, owner=OWNER):
    with store.sessions.begin() as session:
        timeline.append(session, owner, "u", "user", "hello")
        timeline.append(session, owner, "a", "assistant", "plain reply")
        timeline.append(session, owner, "w", "watch", "AMD crossed.", {"symbol": "AMD"})
        timeline.append(session, owner, "b", "brief", "Closing brief")
        timeline.append(
            session, owner, "n", "assistant", "Nudge", {"routine": "follow_up"}
        )
        timeline.append(session, owner, "x", "action", "Backtest completed.")
    return {e["key"]: e["id"] for e in timeline.page(store, owner)["entries"]}


def test_inbox_counts_proactive_entries_after_the_last_seen_one_and_never_moves_back(
    ws,
):
    client, store = ws
    ids = seed_entries(store)
    inbox = client.get(BASE + "inbox").json()
    assert inbox["unseen_count"] == 3 and inbox["last_seen_id"] is None
    assert [e["key"] for e in inbox["entries"]] == ["n", "b", "w"]  # newest first
    seen = client.post(BASE + "inbox/seen", json={"entry_id": ids["b"]}).json()
    assert seen["last_seen_id"] == ids["b"] and seen["unseen_count"] == 1
    assert [e["key"] for e in seen["entries"]] == ["n"]
    backwards = client.post(BASE + "inbox/seen", json={"entry_id": ids["u"]}).json()
    assert backwards["last_seen_id"] == ids["b"] and backwards["unseen_count"] == 1
    assert client.get(BASE + "inbox").json() == backwards
    assert (
        client.post(BASE + "inbox/seen", json={"entry_id": ids["x"]}).json()[
            "unseen_count"
        ]
        == 0
    )
    assert client.post(BASE + "inbox/seen", json={"entry_id": 0}).status_code == 422
    assert client.post(BASE + "inbox/seen", json={"entry_id": 99999}).status_code == 404
    with store.sessions.begin() as session:
        timeline.append(session, OWNER, "w2", "watch", "Another.", {"symbol": "AMD"})
    assert client.get(BASE + "inbox").json()["unseen_count"] == 1


def test_inbox_returns_only_the_latest_few(ws):
    client, store = ws
    with store.sessions.begin() as session:
        for i in range(8):
            timeline.append(
                session, OWNER, f"w{i}", "watch", f"Alert {i}", {"symbol": "AMD"}
            )
    inbox = client.get(BASE + "inbox").json()
    assert inbox["unseen_count"] == 8 and [e["key"] for e in inbox["entries"]] == [
        f"w{i}" for i in (7, 6, 5, 4, 3)
    ]


# --- isolation and resilience -----------------------------------------------------------


@pytest.fixture
def two_users(ws):
    client, store = ws
    store.team_user("alice", "alice-password-123")
    other = TestClient(client.app)
    other.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": "alice-password-123"},
    ).raise_for_status()
    return client, other, store


def test_settings_routines_runs_and_inbox_are_private_to_each_account(
    two_users, monkeypatch
):
    mine, theirs, store = two_users
    monkeypatch.setattr(routines, "utcnow", lambda: local(2025, 3, 8, 12, 0))
    put(mine, tone="detailed", proactivity="quiet")
    assert theirs.get(BASE + "settings").json()["tone"] == "brief"
    assert theirs.get(BASE + "settings").json()["proactivity"] == "balanced"
    portfolio(store, CONCENTRATED)
    routines.tick(store, local(2025, 3, 3, 12, 0))
    assert len(posted(mine, "portfolio_check")) == 1
    assert posted(theirs) == []
    assert run(theirs, "portfolio_check")["status"] == "nothing_to_report"
    assert theirs.get(BASE + "inbox").json()["unseen_count"] == 0
    mine_entry = posted(mine, "portfolio_check")[0]
    assert (
        theirs.post(
            BASE + "inbox/seen", json={"entry_id": mine_entry["id"]}
        ).status_code
        == 404
    )
    assert mine.get(BASE + "inbox").json()["unseen_count"] == 1
    last = {i["id"]: i for i in theirs.get(BASE + "routines").json()}[
        "portfolio_check"
    ]["last_result"]
    assert last["status"] == "nothing_to_report"
    assert {i["id"]: i for i in mine.get(BASE + "routines").json()}["portfolio_check"][
        "last_result"
    ]["status"] == "posted"


def test_one_failing_routine_or_account_does_not_stop_the_others(
    two_users, monkeypatch
):
    mine, theirs, store = two_users
    portfolio(store, CONCENTRATED)
    portfolio(store, CONCENTRATED, owner="alice")
    original = routines.ROUTINES["morning_brief"]

    def broken(_):
        raise RuntimeError("boom")

    monkeypatch.setitem(
        routines.ROUTINES, "morning_brief", replace(original, compose=broken)
    )
    routines.tick(store, local(2025, 3, 3, 7, 0))
    routines.tick(store, local(2025, 3, 3, 8, 31))
    assert (
        len(posted(mine, "portfolio_check")) == 1
        and len(posted(theirs, "portfolio_check")) == 1
    )
    info = {i["id"]: i for i in mine.get(BASE + "routines").json()}["morning_brief"]
    assert (
        info["last_result"]["status"] == "could_not_run"
        and "server log" in info["last_result"]["message"]
    )
    monkeypatch.setitem(routines.ROUTINES, "morning_brief", original)

    # A broken account (its settings cannot be read) is skipped; the other still gets its brief.
    real_load = cfg.load

    def load(store_, owner):
        if owner == "alice":
            raise RuntimeError("unreadable")
        return real_load(store_, owner)

    monkeypatch.setattr(cfg, "load", load)
    routines.tick(store, local(2025, 3, 4, 7, 0))
    routines.tick(store, local(2025, 3, 4, 8, 31))
    assert (
        len(posted(mine, "morning_brief")) >= 1
        and posted(theirs, "morning_brief") == []
    )


def test_a_failing_watch_pass_does_not_stop_the_routines(ws, monkeypatch):
    client, store = ws
    portfolio(store, CONCENTRATED)

    def fail(*_):
        raise RuntimeError("market data exploded")

    monkeypatch.setattr(watches, "watch_user", fail)
    watches.tick(store, local(2025, 3, 3, 12, 0))
    assert len(posted(client, "portfolio_check")) == 1


def test_both_schedulers_run_the_routines(tmp_path, monkeypatch):
    from quantara import worker

    url = "sqlite:///" + str(tmp_path / "celery.db")
    monkeypatch.setattr(
        worker, "settings", replace(Settings(), database_url=url, runtime=tmp_path)
    )
    calls = []
    monkeypatch.setattr(routines, "tick", lambda store, at=None: calls.append(at))
    worker.watch_market()
    watches.tick(Store(url))
    assert len(calls) == 2
