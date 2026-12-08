"""Interactive Brokers (Canada) adapter for the local Client Portal Gateway.

Nothing in this module decides to trade. An order starts as an owner-scoped proposal
(`broker_order`, status `pending_approval`) and is written without contacting IBKR. It reaches
the broker only when the owner approves it, after the hard caps in `check_order_safety` pass a
second time with the gateway's own account list and, for sells, its current positions.

Safety rules, in the order they are checked:

* The gateway URL must be loopback (`validate_gateway_url`), so the session cookie the gateway
  holds can never be sent to another machine, and HTTP redirects and proxy variables are ignored.
* A `paper` configuration accepts only paper accounts (`DU...`); a `live` configuration needs
  `IBKR_LIVE_ENABLED=true` in the environment and refuses paper accounts.
* The broker kill switch blocks new buys and, when engaged, cancels every open buy at IBKR.
  Sells are never blocked by it and never cancelled by it (cancel-exempt), so risk can always
  be reduced.
* Symbol allowlist, per-order notional cap, daily order count (buys and any sell that could
  open a short) and daily buy notional cap.
* With `allow_short=False` a sell may not exceed the quantity IBKR reports as held.

Approval claims the order atomically (`pending_approval` -> `submitting`) before any network
call, so a second approval is refused. A refused or failed submission returns the order to
`pending_approval` with `last_error`; the client order id (`cOID`) is derived from the record
id, so IBKR itself rejects a duplicate if a retried approval follows a submission whose reply
was lost. Every figure here comes from the owner's inputs and IBKR's own responses.
"""

from datetime import datetime, timezone
import re
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from . import telemetry, timeline
from .db import now

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_REPLY_HOPS = 3
PAPER_PREFIX = "DU"
KILL_SWITCH_VIOLATION = (
    "Broker kill switch is active: new buys are blocked; sells remain allowed."
)
# Symbol suffix -> IBKR exchange codes for that Canadian venue.
CANADIAN_SUFFIXES = {
    ".TO": ("TSE", "TSX"),
    ".V": ("VENTURE", "TSXV"),
    ".NE": ("AEQUITAS", "NEO"),
}
CANADIAN_EXCHANGES = frozenset({"TSE", "TSX", "VENTURE", "TSXV", "AEQUITAS", "NEO", "CSE"})
US_EXCHANGES = frozenset({"SMART", "NYSE", "NASDAQ", "ARCA", "AMEX", "BATS", "IEX", "NYSEARCA"})
CLOSED_ORDER_STATUSES = frozenset(
    {"filled", "cancelled", "canceled", "inactive", "apicancelled", "pendingcancel", "expired", "rejected"}
)
ACCOUNT_PATTERN = re.compile(r"^[A-Z0-9]{2,32}$")
SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9._:\-]{1,80}$")
DEFAULT_CONFIG = {
    "account_id": None,
    "environment": "paper",
    "max_order_notional": 2500.0,
    "max_daily_orders": 10,
    "max_daily_notional": 10000.0,
    "allowed_symbols": [],
    "allow_short": False,
    "kill_switch": False,
    "kill_switch_reason": None,
    "kill_switch_at": None,
}
EPSILON = 1e-9


class GatewayError(RuntimeError):
    """The gateway could not be reached, refused the call, or answered something unusable."""

    def __init__(self, message, *, status=None, reachable=True):
        super().__init__(message)
        self.status = status
        self.reachable = reachable


class BrokerSafetyError(ValueError):
    """A hard safety check refused the order; nothing was transmitted."""

    def __init__(self, violations):
        self.violations = list(violations)
        super().__init__("Order blocked by safety checks: " + " ".join(self.violations))


class OrderStateError(ValueError):
    """The order is not in a state that allows the requested transition."""


def validate_gateway_url(url: str) -> str:
    """Return the URL when it is an http(s) URL on a loopback host; raise ValueError otherwise."""
    try:
        parts = urlsplit(str(url).strip())
        parts.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError as exc:
        raise ValueError(f"Invalid IBKR gateway URL: {exc}") from None
    if parts.scheme not in ("http", "https"):
        raise ValueError("The IBKR gateway URL must use http or https")
    if parts.username or parts.password:
        raise ValueError("The IBKR gateway URL must not contain credentials")
    if (parts.hostname or "").lower() not in LOOPBACK_HOSTS:
        raise ValueError(
            "The IBKR gateway must run on this machine (127.0.0.1, localhost or ::1); "
            "remote gateway hosts are refused"
        )
    if parts.query or parts.fragment:
        raise ValueError("The IBKR gateway URL must not contain a query or fragment")
    return str(url).strip().rstrip("/")


def _segment(value, label):
    text = str(value or "").strip()
    if not SEGMENT_PATTERN.match(text):
        raise GatewayError(f"Unexpected IBKR {label}: {text[:40]!r}")
    return text


def _quantity(value):
    value = float(value)
    return int(value) if value.is_integer() else value


def split_symbol(symbol):
    """`XIU.TO` -> (`XIU`, `.TO`); a US ticker keeps an empty suffix."""
    upper = str(symbol).strip().upper()
    for suffix in CANADIAN_SUFFIXES:
        if upper.endswith(suffix) and len(upper) > len(suffix):
            return upper[: -len(suffix)], suffix
    return upper, ""


def _exchange_names(item):
    names = set()
    texts = [item.get("description"), item.get("exchange"), item.get("listingExchange")]
    for section in item.get("sections") or []:
        if isinstance(section, dict) and section.get("secType") in (None, "STK"):
            texts.append(section.get("exchange"))
    for text in texts:
        if text:
            names.update(p.strip().upper() for p in re.split(r"[;,\s]+", str(text)) if p.strip())
    return names


class IbkrClient:
    """Thin client for the Client Portal Gateway REST API (`/v1/api`).

    `transport` accepts any `httpx.BaseTransport`, so tests run against `httpx.MockTransport`.
    Proxy environment variables and redirects are ignored, so calls stay on loopback.
    """

    def __init__(self, base_url, *, verify=False, transport=None, timeout=10.0):
        self.base_url = validate_gateway_url(base_url)
        self.verify = verify
        self.transport = transport
        self.timeout = timeout

    def _request(self, method, path, body=None):
        try:
            with httpx.Client(
                base_url=self.base_url,
                verify=self.verify,
                transport=self.transport,
                timeout=self.timeout,
                trust_env=False,
                follow_redirects=False,
            ) as http:
                response = http.request(method, path, json=body)
        except httpx.TransportError as exc:
            raise GatewayError(
                f"IBKR gateway is not reachable at {self.base_url} ({exc.__class__.__name__})",
                reachable=False,
            ) from None
        except httpx.HTTPError as exc:
            raise GatewayError(f"IBKR gateway request failed ({exc.__class__.__name__})") from None
        if response.status_code >= 400:
            raise GatewayError(
                f"IBKR gateway returned HTTP {response.status_code}: {response.text[:200]}",
                status=response.status_code,
            )
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise GatewayError("IBKR gateway returned a response that is not JSON") from None

    def auth_status(self):
        try:
            data = self._request("POST", "/iserver/auth/status")
        except GatewayError as exc:
            return {
                "reachable": exc.reachable,
                "authenticated": False,
                "connected": False,
                "competing": False,
                "message": None,
                "error": str(exc),
            }
        data = data if isinstance(data, dict) else {}
        return {
            "reachable": True,
            "authenticated": bool(data.get("authenticated")),
            "connected": bool(data.get("connected")),
            "competing": bool(data.get("competing")),
            "message": data.get("message") or None,
            "error": None,
        }

    def tickle(self):
        return self._request("POST", "/tickle")

    def iserver_accounts(self):
        """Trading accounts of the signed-in session; IBKR wants this before order calls."""
        data = self._request("GET", "/iserver/accounts")
        accounts = data.get("accounts") if isinstance(data, dict) else None
        return [str(a) for a in accounts or []]

    def accounts(self):
        """Portfolio accounts; IBKR wants this before other /portfolio calls."""
        data = self._request("GET", "/portfolio/accounts")
        return [a for a in data or [] if isinstance(a, dict)] if isinstance(data, list) else []

    def ledger(self, account_id):
        data = self._request("GET", f"/portfolio/{_segment(account_id, 'account')}/ledger")
        return data if isinstance(data, dict) else {}

    def positions(self, account_id):
        data = self._request("GET", f"/portfolio/{_segment(account_id, 'account')}/positions/0")
        return [p for p in data if isinstance(p, dict)] if isinstance(data, list) else []

    def open_orders(self):
        data = self._request("GET", "/iserver/account/orders")
        orders = data.get("orders") if isinstance(data, dict) else data
        return [o for o in orders or [] if isinstance(o, dict)] if isinstance(orders, list) else []

    def resolve_conid(self, symbol, currency="CAD"):
        """Find the stock contract for a symbol: `.TO`/`.V`/`.NE` pick the Canadian listing,
        a plain ticker picks the US listing. Raises ValueError when nothing matches."""
        base, suffix = split_symbol(symbol)
        data = self._request("POST", "/iserver/secdef/search", {"symbol": base, "secType": "STK"})
        candidates = data if isinstance(data, list) else []
        best, best_score = None, 0
        for item in candidates:
            if not isinstance(item, dict) or item.get("conid") in (None, "", -1):
                continue
            listed = str(item.get("symbol") or base).upper()
            if listed != base:
                continue
            names = _exchange_names(item)
            primary = str(item.get("description") or "").strip().upper()
            item_currency = str(item.get("currency") or "").upper()
            if suffix:
                wanted = CANADIAN_SUFFIXES[suffix]
                if primary in wanted:
                    score = 4
                elif names & set(wanted):
                    score = 3
                elif names & CANADIAN_EXCHANGES or item_currency == "CAD":
                    score = 2
                else:
                    continue
            else:
                if primary in CANADIAN_EXCHANGES or item_currency == "CAD":
                    continue
                if primary in US_EXCHANGES:
                    score = 4
                elif names & US_EXCHANGES or item_currency == "USD":
                    score = 3
                else:
                    continue
            if item_currency and item_currency == str(currency).upper():
                score += 0.5
            if score > best_score:
                best, best_score = item, score
        if best is None:
            venue = "a Canadian listing" if suffix else "a US listing"
            raise ValueError(f"No IBKR stock contract found for {symbol} on {venue}")
        try:
            return int(best["conid"])
        except (TypeError, ValueError):
            raise ValueError(f"IBKR returned an invalid contract id for {symbol}") from None

    def place_order(
        self,
        account_id,
        *,
        conid,
        side,
        quantity,
        order_type,
        tif,
        c_oid,
        limit_price=None,
        auto_confirm_warnings=True,
    ):
        account = _segment(account_id, "account")
        ticket = {
            "acctId": account,
            "conid": int(conid),
            "cOID": c_oid,
            "orderType": order_type,
            "side": side,
            "quantity": _quantity(quantity),
            "tif": tif,
        }
        if order_type == "LMT":
            if limit_price is None:
                raise ValueError("A limit order needs limit_price")
            ticket["price"] = float(limit_price)
        data = self._request("POST", f"/iserver/account/{account}/orders", {"orders": [ticket]})
        raw, warnings = [data], []
        for hop in range(MAX_REPLY_HOPS + 1):
            item = data[0] if isinstance(data, list) and data else data
            if not isinstance(item, dict):
                raise GatewayError("IBKR returned an empty or unrecognised order response")
            if item.get("error"):
                raise GatewayError(f"IBKR rejected the order: {str(item['error'])[:240]}")
            broker_id = item.get("order_id") or item.get("orderId")
            if broker_id is not None:
                return {
                    "broker_order_id": str(broker_id),
                    "order_status": item.get("order_status") or item.get("status"),
                    "c_oid": c_oid,
                    "warnings": warnings,
                    "raw": raw,
                }
            if item.get("id") is not None and "message" in item:
                messages = item["message"] if isinstance(item["message"], list) else [item["message"]]
                warnings.extend(str(m) for m in messages)
                if not auto_confirm_warnings:
                    raise GatewayError(
                        "IBKR asked for confirmation and the order was not transmitted: "
                        + " ".join(str(m) for m in messages)
                    )
                if hop >= MAX_REPLY_HOPS:
                    raise GatewayError(
                        f"IBKR asked for more than {MAX_REPLY_HOPS} confirmations; "
                        "the order was not transmitted"
                    )
                reply = _segment(item["id"], "reply id")
                data = self._request("POST", f"/iserver/reply/{reply}", {"confirmed": True})
                raw.append(data)
                continue
            raise GatewayError("IBKR returned an unrecognised order response")
        raise GatewayError("IBKR order submission did not complete")  # pragma: no cover

    def cancel_order(self, account_id, broker_order_id):
        account = _segment(account_id, "account")
        order = _segment(broker_order_id, "order id")
        data = self._request("DELETE", f"/iserver/account/{account}/order/{order}")
        if isinstance(data, dict) and data.get("error"):
            raise GatewayError(f"IBKR refused the cancellation: {str(data['error'])[:240]}")
        return data if isinstance(data, dict) else {"response": data}


# --- Pure safety gate ------------------------------------------------------------------


def reference_price(order):
    """Limit price for LMT, the owner's estimate for MKT; None when missing or not positive."""
    value = order.get("limit_price") if order.get("order_type") == "LMT" else order.get("estimated_price")
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 and value == value and value != float("inf") else None


def current_held_qty(positions, symbol, conid=None):
    """Quantity held in IBKR positions: matched by contract id when known, else by ticker
    and listing currency (CAD for .TO/.V/.NE, otherwise not CAD)."""
    base, suffix = split_symbol(symbol)
    total = 0.0
    for p in positions or []:
        if not isinstance(p, dict):
            continue
        if conid is not None and p.get("conid") not in (None, ""):
            try:
                if int(p["conid"]) != int(conid):
                    continue
            except (TypeError, ValueError):
                continue
        else:
            ticker = str(p.get("ticker") or p.get("contractDesc") or "").strip().upper()
            ticker = ticker.split()[0] if ticker else ""
            if ticker != base:
                continue
            currency = str(p.get("currency") or "").upper()
            if currency and (currency == "CAD") != bool(suffix):
                continue
        try:
            total += float(p.get("position") or 0)
        except (TypeError, ValueError):
            continue
    return total


def check_order_safety(config, order, *, live_env_enabled, daily_stats=None, broker_positions=None):
    """Every hard rule for one order; returns violation messages (empty means safe)."""
    violations = []
    account = str(config.get("account_id") or "").strip().upper()
    side = str(order.get("side") or "").upper()
    symbol = str(order.get("symbol") or "").upper()
    if not account:
        violations.append("No IBKR account is configured; set account_id in broker settings.")
    environment = config.get("environment", "paper")
    if environment == "live":
        if not live_env_enabled:
            violations.append(
                "Live trading is disabled: set IBKR_LIVE_ENABLED=true in .env and restart the API."
            )
        if account.startswith(PAPER_PREFIX):
            violations.append(
                f"The live environment refuses paper account {account}; paper accounts start with DU."
            )
        elif account and not account.startswith("U"):
            violations.append(
                f"The live environment only accepts live accounts (U...); {account} is not one."
            )
    elif environment == "paper":
        if account and not account.startswith(PAPER_PREFIX):
            violations.append(
                f"The paper environment only accepts paper accounts (DU...); {account} is not one."
            )
    else:
        violations.append(f"Unknown broker environment {environment!r}.")
    if side not in ("BUY", "SELL"):
        violations.append(f"Unknown order side {side!r}.")
    if config.get("kill_switch") and side == "BUY":
        violations.append(KILL_SWITCH_VIOLATION)
    allowed = {str(s).upper() for s in config.get("allowed_symbols") or []}
    if allowed and symbol not in allowed:
        violations.append(f"{symbol} is not in the broker symbol allowlist.")
    try:
        quantity = float(order.get("quantity") or 0)
    except (TypeError, ValueError):
        quantity = 0.0
    if not quantity > 0:
        violations.append("Order quantity must be positive.")
    price = reference_price(order)
    notional = None
    if price is None:
        violations.append(
            "The order needs a positive reference price (limit_price for LMT, estimated_price for MKT)."
        )
    else:
        notional = quantity * price
        cap = float(config.get("max_order_notional", DEFAULT_CONFIG["max_order_notional"]))
        if notional > cap + EPSILON:
            violations.append(
                f"Order notional {notional:,.2f} exceeds the per-order cap of {cap:,.2f}."
            )
    stats = daily_stats or {}
    allow_short = bool(config.get("allow_short"))
    held = None
    if broker_positions is not None:
        held = current_held_qty(broker_positions, symbol, order.get("conid"))
    # A sell that cannot open a short only reduces risk, so it skips the daily order count.
    risk_reducing = side == "SELL" and (
        not allow_short or (held is not None and quantity <= held + EPSILON)
    )
    max_orders = int(config.get("max_daily_orders", DEFAULT_CONFIG["max_daily_orders"]))
    if not risk_reducing and int(stats.get("orders_today") or 0) >= max_orders:
        violations.append(f"The daily cap of {max_orders} broker orders has been reached.")
    if side == "BUY" and notional is not None:
        spent = float(stats.get("buy_notional_today") or 0.0)
        limit = float(config.get("max_daily_notional", DEFAULT_CONFIG["max_daily_notional"]))
        if spent + notional > limit + EPSILON:
            violations.append(
                f"Buys today would total {spent + notional:,.2f}, above the daily cap of {limit:,.2f}."
            )
    if side == "SELL" and not allow_short and held is not None and quantity > held + EPSILON:
        violations.append(
            f"Short selling is disabled: selling {quantity:g} {symbol} exceeds the {held:g} held at IBKR."
        )
    return violations


def daily_stats(orders, day, exclude=None):
    """Orders transmitted (or being transmitted) on a UTC day, and their buy notional."""
    count, buys = 0, 0.0
    for o in orders:
        if o.get("id") == exclude:
            continue
        stamp = o.get("submitted_at") or (o.get("claimed_at") if o.get("status") == "submitting" else None)
        if not stamp:
            continue
        try:
            when = datetime.fromisoformat(str(stamp)).astimezone(timezone.utc).date()
        except ValueError:
            continue
        if when != day:
            continue
        count += 1
        if o.get("side") == "BUY":
            buys += float(o.get("estimated_notional") or 0.0)
    return {"orders_today": count, "buy_notional_today": round(buys, 6)}


# --- Owner-scoped workflows ------------------------------------------------------------


def _config_id(owner):
    return "broker_config:" + owner


def get_config(store, owner):
    try:
        saved = store.get("broker_config", _config_id(owner), owner)
    except KeyError:
        saved = {}
    saved.pop("id", None)
    return {**DEFAULT_CONFIG, **saved}


def _edit_config(store, owner, with_session=False):
    store.create_once("broker_config", owner, dict(DEFAULT_CONFIG), _config_id(owner))
    return store.edit("broker_config", _config_id(owner), owner, with_session=with_session)


def update_config(store, owner, body):
    """Save the caps and account; the kill switch is changed only by `set_kill_switch`."""
    values = body.model_dump(mode="json")
    account = str(values.get("account_id") or "").strip().upper() or None
    if account is not None and not ACCOUNT_PATTERN.match(account):
        raise ValueError("account_id must be letters and digits only, such as DU1234567")
    values["account_id"] = account
    values["allowed_symbols"] = sorted({s.upper() for s in values["allowed_symbols"]})
    with _edit_config(store, owner) as saved:
        saved.update(values)
        saved["updated_at"] = now()
    return get_config(store, owner)


def list_orders(store, owner):
    return list(reversed(store.list("broker_order", owner)))


def propose_order(store, owner, body, *, live_env_enabled, at=None):
    """Record an order for approval. Never contacts IBKR."""
    if body.order_type == "LMT" and body.limit_price is None:
        raise ValueError("A limit order needs limit_price")
    if body.order_type == "MKT" and body.estimated_price is None:
        raise ValueError("A market order needs estimated_price for the notional cap")
    moment = at or datetime.now(timezone.utc)
    order_id = str(uuid4())
    draft = body.model_dump(mode="json")
    price = reference_price(draft)
    config = get_config(store, owner)
    stats = daily_stats(store.list("broker_order", owner), moment.date())
    stamp = now()
    record = {
        **draft,
        "status": "pending_approval",
        "c_oid": "quantara-" + order_id.replace("-", "")[:20],
        "reference_price": price,
        "estimated_notional": round(draft["quantity"] * price, 6) if price else None,
        "preflight_warnings": check_order_safety(
            config, draft, live_env_enabled=live_env_enabled, daily_stats=stats
        ),
        "environment": config["environment"],
        "account_id": config["account_id"],
        "created_at": stamp,
        "updated_at": stamp,
        "last_error": None,
        "broker_order_id": None,
        "broker_status": None,
        "conid": None,
        "submitted_at": None,
        "warnings": [],
    }
    return store.create("broker_order", owner, record, order_id)


def _transmit(store, owner, order, client, live_env_enabled, moment):
    config = get_config(store, owner)
    stats = daily_stats(store.list("broker_order", owner), moment.date(), exclude=order["id"])
    first = check_order_safety(config, order, live_env_enabled=live_env_enabled, daily_stats=stats)
    if first:
        raise BrokerSafetyError(first)
    account = config["account_id"]
    if account not in client.iserver_accounts():
        raise BrokerSafetyError(
            [f"Account {account} is not available in the signed-in IBKR gateway session."]
        )
    conid = client.resolve_conid(order["symbol"], order.get("currency", "CAD"))
    draft = {**order, "conid": conid}
    positions = None
    if order["side"] == "SELL" and not config.get("allow_short"):
        client.accounts()  # IBKR serves /portfolio data only after the account list
        positions = client.positions(account)
    final = check_order_safety(
        config,
        draft,
        live_env_enabled=live_env_enabled,
        daily_stats=stats,
        broker_positions=positions,
    )
    if final:
        raise BrokerSafetyError(final)
    with telemetry.span_timer("broker", "ibkr_place_order"):
        placed = client.place_order(
            account,
            conid=conid,
            side=order["side"],
            quantity=order["quantity"],
            order_type=order["order_type"],
            tif=order["tif"],
            c_oid=order["c_oid"],
            limit_price=order.get("limit_price") if order["order_type"] == "LMT" else None,
        )
    return config, conid, placed


def approve_order(store, owner, order_id, client, *, live_env_enabled, at=None):
    """Human approval: re-check every cap with fresh broker data, then transmit once."""
    moment = at or datetime.now(timezone.utc)
    with store.edit("broker_order", order_id, owner) as saved:
        if saved.get("status") != "pending_approval":
            raise OrderStateError(
                f"Order is {saved.get('status')}; only a pending_approval order can be approved"
            )
        saved.update(status="submitting", claimed_at=moment.isoformat(), updated_at=now())
        order = {"id": order_id, **saved}
    try:
        config, conid, placed = _transmit(store, owner, order, client, live_env_enabled, moment)
    except Exception as exc:
        with store.edit("broker_order", order_id, owner) as saved:
            saved.update(status="pending_approval", claimed_at=None, last_error=str(exc), updated_at=now())
        if isinstance(exc, (ValueError, GatewayError)):
            raise
        raise GatewayError(f"IBKR submission failed: {exc}") from exc
    account, environment = config["account_id"], config["environment"]
    price = order.get("limit_price") if order["order_type"] == "LMT" else None
    text = (
        f"Approved order sent to IBKR {environment} account {account}: {order['side']} "
        f"{order['quantity']:g} {order['symbol']} {order['order_type']}"
        + (f" at {price:g}" if price else "")
        + f" ({order['tif']}). Broker order {placed['broker_order_id']}, "
        f"status {placed['order_status'] or 'unknown'}."
        + (f" IBKR warnings confirmed: {len(placed['warnings'])}." if placed["warnings"] else "")
    )
    with store.edit("broker_order", order_id, owner, with_session=True) as (saved, session):
        saved.update(
            status="submitted",
            broker_order_id=placed["broker_order_id"],
            broker_status=placed["order_status"],
            conid=conid,
            submitted_at=moment.isoformat(),
            warnings=placed["warnings"],
            account_id=account,
            environment=environment,
            last_error=None,
            updated_at=now(),
        )
        timeline.append(
            session,
            owner,
            f"broker_order_submitted:{order_id}",
            "action",
            text,
            {
                "operation": "broker_order_submitted",
                "order_id": order_id,
                "broker_order_id": placed["broker_order_id"],
                "symbol": order["symbol"],
                "side": order["side"],
                "quantity": order["quantity"],
                "environment": environment,
                "account_id": account,
                "warnings": placed["warnings"],
            },
        )
    return store.get("broker_order", order_id, owner)


def dismiss_order(store, owner, order_id):
    with store.edit("broker_order", order_id, owner) as saved:
        if saved.get("status") != "pending_approval":
            raise OrderStateError(
                f"Order is {saved.get('status')}; only a pending_approval order can be dismissed"
            )
        saved.update(status="dismissed", dismissed_at=now(), updated_at=now())
    return store.get("broker_order", order_id, owner)


def cancel_order(store, owner, order_id, client):
    order = store.get("broker_order", order_id, owner)
    if order.get("status") != "submitted" or not order.get("broker_order_id"):
        raise OrderStateError(
            f"Order is {order.get('status')}; only a submitted order can be cancelled at IBKR"
        )
    response = client.cancel_order(order["account_id"], order["broker_order_id"])
    with store.edit("broker_order", order_id, owner) as saved:
        saved.update(
            status="cancelled",
            cancelled_at=now(),
            cancel_response={k: v for k, v in response.items() if k in ("msg", "order_id", "conid")},
            updated_at=now(),
        )
    return store.get("broker_order", order_id, owner)


def _is_open(order):
    status = str(order.get("status") or order.get("order_ccp_status") or "").replace(" ", "").lower()
    return status not in CLOSED_ORDER_STATUSES


def _side(order):
    side = str(order.get("side") or "").upper()
    return {"B": "BUY", "S": "SELL"}.get(side, side)


def set_kill_switch(store, owner, active, reason, client):
    """Engage or release the broker kill switch. Engaging cancels every open BUY at IBKR and
    never touches a SELL; new buys stay blocked until it is released."""
    stamp = now()
    with _edit_config(store, owner) as saved:
        saved.update(
            kill_switch=bool(active),
            kill_switch_reason=reason if active else None,
            kill_switch_at=stamp,
        )
        account = saved.get("account_id")
    cancelled, errors = [], []
    if active:
        status = client.auth_status()
        if not (status["reachable"] and status["authenticated"]):
            errors.append(
                "IBKR gateway is not reachable or not signed in, so open orders could not be "
                "checked; cancel any open buys in IBKR directly."
            )
        else:
            try:
                client.iserver_accounts()
                open_orders = client.open_orders()
            except GatewayError as exc:
                open_orders = []
                errors.append(f"Could not list open IBKR orders: {exc}")
            for item in open_orders:
                if _side(item) != "BUY" or not _is_open(item):
                    continue
                broker_id = item.get("orderId") or item.get("order_id")
                target = item.get("acct") or item.get("account") or account
                try:
                    client.cancel_order(target, broker_id)
                    cancelled.append(
                        {
                            "broker_order_id": str(broker_id),
                            "symbol": item.get("ticker") or item.get("symbol"),
                            "account_id": target,
                        }
                    )
                except GatewayError as exc:
                    errors.append(f"Order {broker_id}: {exc}")
    cancelled_ids = {c["broker_order_id"] for c in cancelled}
    for order in store.list("broker_order", owner):
        if order.get("status") == "submitted" and order.get("broker_order_id") in cancelled_ids:
            with store.edit("broker_order", order["id"], owner) as saved:
                saved.update(
                    status="cancelled",
                    cancelled_at=stamp,
                    cancel_reason=f"Kill switch: {reason}",
                    updated_at=now(),
                )
    text = (
        f"Broker kill switch engaged: {reason}. {len(cancelled)} open IBKR buy order(s) "
        "cancelled and new buys are blocked; sells remain allowed and were not cancelled."
        + (f" {len(errors)} problem(s) need attention." if errors else "")
        if active
        else "Broker kill switch released; new buy approvals may resume within the hard caps."
    )
    with _edit_config(store, owner, with_session=True) as (saved, session):
        saved["kill_switch_last_cancelled"] = len(cancelled)
        timeline.append(
            session,
            owner,
            timeline.stable_key(owner, "broker_kill_switch", str(bool(active)), stamp),
            "watch",
            text,
            {
                "operation": "broker_kill_switch",
                "active": bool(active),
                "reason": reason if active else None,
                "buys_cancelled": len(cancelled),
                "cancel_errors": errors,
                "at": stamp,
            },
        )
    return {
        "kill_switch": bool(active),
        "reason": reason if active else None,
        "at": stamp,
        "cancelled_broker_orders": cancelled,
        "cancel_errors": errors,
        "config": get_config(store, owner),
    }


def _balances(ledger):
    keys = ("cashbalance", "settledcash", "netliquidationvalue", "stockmarketvalue",
            "unrealizedpnl", "realizedpnl", "exchangerate")
    result = {}
    for currency, row in (ledger or {}).items():
        if isinstance(row, dict):
            result[str(currency)] = {k: row.get(k) for k in keys if k in row} | {
                "currency": row.get("currency") or str(currency)
            }
    return result


def _position_view(p):
    return {
        "conid": p.get("conid"),
        "symbol": p.get("ticker") or p.get("contractDesc"),
        "position": p.get("position"),
        "mkt_price": p.get("mktPrice"),
        "mkt_value": p.get("mktValue"),
        "avg_cost": p.get("avgCost"),
        "currency": p.get("currency"),
        "unrealized_pnl": p.get("unrealizedPnl"),
    }


def _open_order_view(o):
    return {
        "broker_order_id": str(o.get("orderId") or o.get("order_id") or ""),
        "account_id": o.get("acct"),
        "conid": o.get("conid"),
        "symbol": o.get("ticker") or o.get("symbol"),
        "side": _side(o),
        "status": o.get("status"),
        "order_type": o.get("orderType") or o.get("origOrderType"),
        "quantity": o.get("totalSize"),
        "remaining": o.get("remainingQuantity"),
        "price": o.get("price"),
        "open": _is_open(o),
    }


def snapshot(store, owner, client, *, live_env_enabled):
    """Everything the broker surface shows; degrades cleanly when the gateway is offline."""
    config = get_config(store, owner)
    gateway = client.auth_status()
    result = {
        "gateway": gateway,
        "config": config,
        "live_env_enabled": live_env_enabled,
        "accounts": [],
        "balances": {},
        "positions": [],
        "open_orders": [],
        "orders": list_orders(store, owner),
        "errors": [],
    }
    if not (gateway["reachable"] and gateway["authenticated"]):
        return result
    account = config.get("account_id")
    try:
        result["accounts"] = [
            {"id": a.get("accountId") or a.get("id"), "type": a.get("type"),
             "currency": a.get("currency"), "title": a.get("accountTitle") or a.get("desc")}
            for a in client.accounts()
        ]
    except GatewayError as exc:
        result["errors"].append(f"accounts: {exc}")
    if account:
        try:
            result["balances"] = _balances(client.ledger(account))
        except GatewayError as exc:
            result["errors"].append(f"balances: {exc}")
        try:
            result["positions"] = [_position_view(p) for p in client.positions(account)]
        except GatewayError as exc:
            result["errors"].append(f"positions: {exc}")
    try:
        client.iserver_accounts()
        result["open_orders"] = [_open_order_view(o) for o in client.open_orders()]
    except GatewayError as exc:
        result["errors"].append(f"open orders: {exc}")
    return result
