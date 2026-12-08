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
   - `POST /api/v1/broker/orders/{id}/approve` re-checks every cap with fresh IBKR data, resolves the
     contract and sends the order. `/dismiss` rejects a proposal; `/cancel` cancels a sent order.

Symbols: `.TO` (TSX), `.V` (TSX Venture) and `.NE` (Cboe Canada / NEO) pick the Canadian listing,
such as `XIU.TO`, `XEQT.TO` or `RY.TO`. A plain ticker such as `SPY` or `AAPL` picks the US listing.

## 3. Hard safety caps

Every approval is refused (HTTP 400, order left pending with `last_error`) when any rule fails:

| Rule | Setting | Default |
| --- | --- | --- |
| Account configured, and its prefix matches the environment (paper needs `DU...`; live needs `U...` and `IBKR_LIVE_ENABLED=true`) | `account_id`, `environment` | none, `paper` |
| Account is one of the accounts in the signed-in gateway session | — | — |
| Kill switch blocks new buys (sells stay allowed) | kill-switch route | off |
| Symbol allowlist (empty list allows any symbol) | `allowed_symbols` | `[]` |
| Per-order notional: quantity × limit price (LMT) or × `estimated_price` (MKT) | `max_order_notional` | 2,500 |
| Orders sent per UTC day (risk-reducing sells are exempt) | `max_daily_orders` | 10 |
| Buy notional per UTC day | `max_daily_notional` | 10,000 |
| No short selling: a sell may not exceed the quantity IBKR reports as held | `allow_short` | `false` |

Notional caps are in the order's own currency; set them for your smallest-currency case.

## 4. Kill switch

`POST /api/v1/broker/kill-switch` with `{"active": true, "reason": "..."}`:

- blocks every new buy approval until released with `{"active": false}`;
- cancels every open **buy** order at IBKR and never cancels a **sell**, so you can still reduce risk;
- posts a note to the Today timeline. If the gateway is offline the switch still engages, and the
  response lists that open orders could not be checked: cancel them in IBKR directly.

Saving the caps never releases the kill switch.

## 5. Switching to live (`U...`)

Only after the paper account behaves as you expect:

1. Sign out of the gateway and sign in again with your **live** username. Live account ids start with
   `U` (or `F` for advisor accounts).
2. Set the environment switch in `.env` and restart the API:

   ```dotenv
   IBKR_LIVE_ENABLED=true
   ```

3. Save the live configuration with tight caps and an allowlist, for example
   `{"account_id": "U1234567", "environment": "live", "max_order_notional": 1000,
   "max_daily_orders": 3, "max_daily_notional": 2000, "allowed_symbols": ["XIU.TO", "XEQT.TO"],
   "allow_short": false}`.
4. Keep approving each order yourself and keep the kill switch at hand. To go back to paper, set
   `IBKR_LIVE_ENABLED=false`, restart the API and save `"environment": "paper"` with your `DU...`
   account.

IBKR sometimes asks to confirm a precautionary warning (for example, no market data subscription
or a price far from the market). Approval confirms up to three such prompts automatically and
records their text in the order's `warnings` and on the timeline.
