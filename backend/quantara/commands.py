"""Explicit workspace commands that also work with the model offline."""

import re
from uuid import uuid4

from . import timeline
from .companion import Preference, Watch
from .db import now


# Keep the original action label for previously supported clients. The tool ID
# points to the specific inline form in the current client.
TOOL_COMMANDS = (
    ("Portfolio", "ledger", r"(?:import|edit) (?:a |my |the )?(?:portfolio|holdings)"),
    ("Portfolio", "portfolio-create", r"create (?:a |my |the )?portfolio"),
    (
        "Portfolio",
        "ledger",
        r"(?:import|edit|open|show) (?:a |my |the )?(?:holdings csv|transactions?|ledger)",
    ),
    ("Portfolio", "risk", r"(?:open|configure) (?:a |my |the )?(?:risk|allocation)"),
    (
        "Portfolio",
        "holdings",
        r"(?:open|view|show|edit) (?:a |my |the )?(?:portfolio|holdings)",
    ),
    (
        "Market data",
        "market-import",
        r"(?:import|upload) (?:a |my |the )?(?:market|price|dataset|bars|csv)",
    ),
    (
        "Market data",
        "market-fetch",
        r"fetch (?:a |my |the )?(?:market data|price|dataset|bars)",
    ),
    (
        "Market data",
        "market-library",
        r"(?:open|browse) (?:a |my |the )?(?:market data|price histor|dataset|bars)",
    ),
    ("Market data", "watchlist", r"(?:edit|open|show) (?:my |the )?watchlist"),
    (
        "Strategies",
        "strategy-create",
        r"(?:create|edit|define) (?:a |my |the )?strateg",
    ),
    ("Strategies", "strategies", r"(?:open|browse|show) (?:a |my |the )?strateg"),
    ("Paper trading", "paper-create", r"create (?:a |my |the )?(?:virtual |paper)"),
    (
        "Paper trading",
        "paper",
        r"(?:start|stop|pause|open|control) (?:a |my |the )?(?:virtual |paper)",
    ),
    ("Models", "train", r"(?:train|retrain) (?:a |my |the )?(?:model|policy|ppo|ddpg)"),
    (
        "Models",
        "models",
        r"(?:open|browse|review) (?:a |my |the )?(?:trained |saved )?(?:model|polic)",
    ),
    (
        "Cash flow",
        "forecast",
        r"(?:open|configure) (?:a |my |the )?(?:cash.flow )?forecast",
    ),
    (
        "Cash flow",
        "cash-import",
        r"(?:connect|import|open) (?:a |my |the )?(?:cash|plaid)",
    ),
    (
        "Signals",
        "news",
        r"fetch (?:a |my |the )?(?:market |provider )?(?:news|headlines)",
    ),
    (
        "Signals",
        "headline",
        r"(?:import|classify) (?:a |my |the )?(?:headline|signal|news|social)",
    ),
    ("Signals", "signals", r"(?:open|browse) (?:a |my |the )?(?:signal|news|social)"),
    (
        "Simulator",
        "backtest",
        r"(?:open|configure) (?:a |my |the )?(?:simulat|backtest)",
    ),
    (
        "Simulator",
        "experiments",
        r"(?:review|browse|show) (?:my |the )?(?:saved )?(?:backtests|experiments)",
    ),
    (
        "Documents",
        "documents",
        r"(?:upload|attach|import|open|show) (?:a |my |the )?(?:pdf|documents?|library)",
    ),
    ("Tax research", "tax", r"(?:open|export) (?:a |my |the )?tax"),
    (
        "Review saved analyses",
        "reports",
        r"(?:open|browse|review) (?:my |the )?saved (?:analyses|reports)",
    ),
)


def command(store, owner, request):
    text = request.message.strip()

    def reply(content, **extra):
        return {
            "role": "assistant",
            "content": content,
            "mode": "action",
            "tools": [],
            "sources": [],
            "conversation_id": "companion",
            **extra,
        }

    if re.fullmatch(
        r"(?:catch me up|what did I miss|what(?:'s| is) new in my research)[.!?]?",
        text,
        re.I,
    ):
        summary = timeline.catch_up(store, owner, request.turn_id)
        return reply(**summary)

    watch_request = re.match(
        r"^(?:watch|monitor|keep an eye on|(?:alert me|let me know|notify me) (?:if|when))\b\s*",
        text,
        re.I,
    )
    if watch_request:
        symbol = re.match(
            r"\$?([A-Za-z][A-Za-z0-9.-]{0,14})(?=[\s,.!?]|$)",
            text[watch_request.end() :],
        )
        ticker = symbol[1].rstrip(".").upper() if symbol else ""
        if ticker in {"MY", "THE", "IF", "IT", "FOR", "WHEN", "A", "ME", "THIS"}:
            ticker = ""
        threshold = re.search(
            r"\b(falls?|drops?|declines?|rises?|gains?|climbs?|above|below)(?:\s+by)?\s+(\d+(?:\.\d+)?)\s*%",
            text,
            re.I,
        )
        preset = {"symbol": ticker} if ticker else {}
        if threshold:
            direction = (
                "above"
                if threshold[1].lower().startswith(("ris", "gain", "climb", "above"))
                else "below"
            )
            percent = float(threshold[2])
            if 0 < percent <= 100:
                preset.update(direction=direction, percent=percent)
        if (
            not ticker
            or "percent" not in preset
            or not re.search(
                r"prev(?:ious)?\s+close|prior\s+close|yesterday.s close", text, re.I
            )
        ):
            return reply(
                "Market watches measure a percentage move from the previous close. Review the trigger below to start the watch.",
                open_action="Market watches",
                tool_id="watches",
                watch_draft=preset,
            )
        watch = Watch(**preset)
        ident = timeline.stable_key(owner, "watch", request.turn_id)
        store.create_once(
            "watch",
            owner,
            {
                **watch.model_dump(),
                "status": "Waiting for market data",
                "revision": uuid4().hex,
                "started_at": now(),
            },
            ident,
        )
        return reply(
            f"I’ll watch {watch.symbol} for a move {watch.direction} {watch.percent:g}% from its previous close. Alerts and the closing brief will appear here.",
            open_action="Market watches",
            tool_id="watches",
        )

    preference = re.fullmatch(
        r"remember\s+(?:that\s+)?(?:my\s+)?(.{1,80}?)\s*(?:=|\bis\b)\s*(.{1,500})",
        text,
        re.I,
    )
    if preference:
        data = Preference(
            name=preference[1].strip(), value=preference[2].strip().rstrip(".")
        )
        ident = timeline.stable_key(owner, "preference", data.name.casefold())
        store.create_once("preference", owner, data.model_dump(), ident)
        with store.edit("preference", ident, owner) as saved:
            saved.update(data.model_dump())
        return reply(
            f"Saved your preference for {data.name}.",
            open_action="Memory",
            tool_id="memory",
            memory_command=True,
        )
    forget = re.fullmatch(r"forget\s+(?:my\s+)?(.{1,80})", text, re.I)
    if forget:
        name = forget[1].strip().rstrip(".")
        try:
            store.delete(
                "preference",
                timeline.stable_key(owner, "preference", name.casefold()),
                owner,
            )
        except KeyError:
            return reply(
                f"I couldn’t find a saved preference named {name}.",
                open_action="Memory",
                tool_id="memory",
                memory_command=True,
            )
        return reply(
            f"Removed the saved preference for {name}.",
            open_action="Memory",
            tool_id="memory",
            memory_command=True,
        )
    for action, tool, pattern in TOOL_COMMANDS:
        if re.match(pattern, text, re.I):
            return reply(
                "Open the tool below to work with it here.",
                open_action=action,
                tool_id=tool,
            )
    return None
