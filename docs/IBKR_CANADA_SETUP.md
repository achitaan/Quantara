# Interactive Brokers Canada: Client Portal Gateway setup

Quantara can send orders to an Interactive Brokers (IBKR) account through the **Client Portal
Gateway**, a small Java program that runs on your own computer. Every order is a proposal first;
nothing reaches IBKR until you approve it, and every approval re-checks the hard caps below.
Start with a paper account. Results are research, not investment advice.

## How the pieces fit

```text
Quantara API ── https://127.0.0.1:5000/v1/api ──> Client Portal Gateway (your PC) ──> IBKR
```

- Quantara only talks to a gateway on this machine (`127.0.0.1`, `localhost` or `::1`). Any other
  host in `IBKR_GATEWAY_URL` is refused, so your IBKR session cannot be sent elsewhere.
- The gateway uses a self-signed certificate on loopback, so `IBKR_VERIFY_SSL` defaults to `false`.
- Quantara never stores your IBKR password. You sign in to the gateway in your browser, and the
  gateway keeps that session.

## 1. Run the Client Portal Gateway on Windows

1. Install a Java runtime; the gateway needs Java (IBKR's download page names the minimum version).
2. Download the **Client Portal Gateway** (`clientportal.gw.zip`) from IBKR's Client Portal Web API
   page and unzip it, for example to `C:\IBKR\clientportal.gw`.
3. Start it from PowerShell:

   ```powershell
   cd C:\IBKR\clientportal.gw
   bin\run.bat root\conf.yaml
   ```

   Leave this window open. The gateway listens on `https://127.0.0.1:5000`.
4. Open `https://127.0.0.1:5000` in your browser, accept the self-signed certificate warning, and
   sign in. Complete two-factor authentication. The page confirms the login when done.

The gateway session times out after a period of inactivity and IBKR resets it once a day; sign in
again in the browser when Quantara shows the gateway as not authenticated.

## 2. Paper account first (`DU...`)

1. In IBKR Client Portal, open your account settings and find the paper trading account (request
   one there if you have none). Note its account id; it starts with `DU`.
2. Sign in to the gateway with the **paper** username (not your live username).
3. Keep these defaults in `.env` (they are the defaults when absent):

   ```dotenv
   IBKR_GATEWAY_URL=https://127.0.0.1:5000/v1/api
   IBKR_VERIFY_SSL=false
   IBKR_LIVE_ENABLED=false
   ```

4. Restart the Quantara API, then check the connection:
   - `GET /api/v1/broker/status` shows `gateway.reachable` and `gateway.authenticated` as `true`.
   - Save your configuration with `PUT /api/v1/broker/config`, for example
     `{"account_id": "DU1234567", "environment": "paper", "allowed_symbols": ["XIU.TO", "XEQT.TO"]}`.
   - `GET /api/v1/broker/snapshot` lists your accounts, CAD/USD/BASE balances, positions and open orders.
5. Try the approval flow:
   - `POST /api/v1/broker/orders/propose` with
     `{"symbol": "XIU.TO", "side": "BUY", "quantity": 1, "order_type": "LMT", "limit_price": 35.0}`.
     This only records a proposal; IBKR is not contacted. `preflight_warnings` shows any cap it breaks.
     The proposal is pinned to the account and environment saved at that moment and expires after
     24 hours (`expires_at`).
   - `POST /api/v1/broker/orders/{id}/approve` re-checks every cap with fresh IBKR data, resolves the
     contract and sends the order. The body is optional; it can pin `expected_account_id` and
     `expected_environment`, and the approval is refused (HTTP 409) when the proposal expired, the
     broker settings now name another account or environment, or a pin does not match.
   - If IBKR answers with a precautionary warning, nothing is confirmed for you: the order becomes
     `awaiting_confirmation` with the text in `warnings`. Read it, then approve again with
     `{"confirm_warnings": true}` to confirm exactly those warnings (or `/dismiss` the order).
   - `/dismiss` rejects a proposal; `/cancel` asks IBKR to cancel a sent order, which stays
     `cancelling` until `POST /api/v1/broker/sync` sees IBKR confirm the cancel (or a fill that beat it).

Symbols: `.TO` (TSX), `.V` (TSX Venture) and `.NE` (Cboe Canada / NEO) pick the Canadian listing,
such as `XIU.TO`, `XEQT.TO` or `RY.TO`. A plain ticker such as `SPY` or `AAPL` picks the US listing.
Paper accounts can trade both; see section 5 for the live restriction on Canadian listings.

Broker writes (saving settings, proposing, approving, dismissing, cancelling, staging and the kill
switch) need an interactive sign-in with your Quantara password; a session opened by `AUTO_LOGIN`
can read the broker pages, plan and sync, but is refused (HTTP 403) for writes.

### Order states

| State | Meaning |
| --- | --- |
| `pending_approval` | Recorded, never sent. Also where a failed approval returns when nothing reached IBKR. |
| `submitting` | Being sent right now. |
| `awaiting_confirmation` | IBKR asked to confirm warnings; approve again with `confirm_warnings`. |
| `submitted`, `partially_filled`, `filled` | Accepted by IBKR; fills come from `POST /api/v1/broker/sync`. |
| `cancelling` | Cancel requested; waits for IBKR to confirm. |
| `cancelled`, `dismissed` | Done. A cancelled order that had partly filled stays `partially_filled`. |
| `rejected` | IBKR answered and refused the order. |
| `unknown` | The request may have reached IBKR but no reply was recorded (timeout, dropped connection, HTTP 5xx or a failed local write). It still counts against the daily caps, cannot be approved or dismissed again, and the next sync matches it with IBKR by broker order id or `cOID`. |

## 3. Hard safety caps

Every approval is refused (HTTP 400, order left pending with `last_error`) when any rule fails:

| Rule | Setting | Default |
| --- | --- | --- |
| Account configured, and its prefix matches the environment (paper needs `DU...`; live needs `U...` and `IBKR_LIVE_ENABLED=true`) | `account_id`, `environment` | none, `paper` |
| Account is one of the accounts in the signed-in gateway session | — | — |
| Kill switch blocks new buys (sells stay allowed) | kill-switch route | off |
| Symbol allowlist (empty list allows any symbol in paper; live needs a non-empty list) | `allowed_symbols` | `[]` |
| Live only: limit (`LMT`) orders; market orders are refused so the notional caps are exact | — | — |
| Live only: no Canadian-exchange tickers (`.TO`, `.V`, `.NE`); see section 5 | — | — |
| Per-order notional: quantity × limit price (LMT) or × `estimated_price` (MKT) | `max_order_notional` | 2,500 |
| Orders sent per trading day, America/Toronto (risk-reducing sells are exempt) | `max_daily_orders` | 10 |
| Buy notional per trading day, America/Toronto | `max_daily_notional` | 10,000 |
| No short selling: a sell may not exceed the quantity IBKR reports as held (every positions page is read) minus the shares already committed to your other open sell orders | `allow_short` | `false` |

Orders that are being sent, awaiting confirmation or in an `unknown` state count against the daily
caps as well as sent ones. A position quantity IBKR reports as non-numeric, infinite or NaN refuses
the sell instead of being read as zero. Notional caps are in the order's own currency; set them for
your smallest-currency case.

The rebalance planner values the account with the `BASE` net liquidation value when IBKR reports it,
and converts each holding to that currency with the ledger's `exchangeRate`; a foreign-currency
holding without a rate refuses the plan. A plan built offline with `cash_override` is a dry-run and
cannot be staged, and staging the same legs twice returns the orders already pending approval.

## 4. Kill switch

`POST /api/v1/broker/kill-switch` with `{"active": true, "reason": "..."}`:

- saves the switch first, so every new buy approval is blocked until released with
  `{"active": false}`, even if the steps below fail; an approval already in progress re-checks the
  switch immediately before it sends, so a buy cannot slip past it;
- reads IBKR's open orders twice (the first read primes the gateway's cache) and asks IBKR to cancel
  every open **buy** of the configured account only. It never cancels a **sell**, so you can still
  reduce risk, and never touches another account's orders. Matching local orders become
  `cancelling` until a sync sees IBKR confirm;
- returns `sweep_verified: true` only when the gateway was reachable and signed in, the list was read
  and every cancel request was accepted. Otherwise `cancel_errors` says what to check in IBKR directly;
- posts a note to the Today timeline. If the gateway is offline the switch still engages, and the
  response lists that open orders could not be checked: cancel them in IBKR directly.

Saving the caps never releases the kill switch.

## 5. Switching to live (`U...`)

Only after the paper account behaves as you expect:

1. Sign out of the gateway and sign in again with your **live** username. Live account ids start
   with `U`; only `U...` accounts are accepted in live mode (advisor and other account types are
   refused).
2. Set the environment switch in `.env` and restart the API:

   ```dotenv
   IBKR_LIVE_ENABLED=true
   ```

   With this set, the local SQLite database also syncs every commit to disk (`synchronous=FULL`), so
   an order record acknowledged by Quantara survives a power loss.
3. Save the live configuration with tight caps and a non-empty allowlist of US listings, for example
   `{"account_id": "U1234567", "environment": "live", "max_order_notional": 1000,
   "max_daily_orders": 3, "max_daily_notional": 2000, "allowed_symbols": ["SPY", "VTI"],
   "allow_short": false}`.
4. Keep approving each order yourself and keep the kill switch at hand. A live approval also needs
   your Quantara password in the body, `{"password": "..."}` (HTTP 403 when missing or wrong). To go
   back to paper, set `IBKR_LIVE_ENABLED=false`, restart the API and save `"environment": "paper"`
   with your `DU...` account.

**Canadian-exchange listings are plan-only in live mode.** IBKR Canada does not accept orders for
Canadian-exchange stocks (TSX, TSX Venture, Cboe Canada / NEO) sent through its API from Canadian
retail accounts (CIRO Dealer Member Rule 3200 / IBKR Canada restriction). Quantara therefore refuses
live orders for `.TO`, `.V` and `.NE` tickers by default: the rebalance planner still shows those
legs, but you place them yourself in IBKR's own platforms. Paper accounts (`DU...`) can test them freely.

IBKR sometimes asks to confirm a precautionary warning (for example, no market data subscription
or a price far from the market). Quantara never confirms these for you: the order waits in
`awaiting_confirmation` with the warning text in `warnings` and on the timeline, and only your
second approval with `{"confirm_warnings": true}` (plus the password in live mode) confirms it. If
IBKR asks again, the order waits again; if IBKR still asks after three confirmations, the order is
marked `rejected` and nothing was transmitted.
