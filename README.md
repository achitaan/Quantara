# Quantara

[![Quantara checks](https://github.com/achitaan/Quantara/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/achitaan/Quantara/actions/workflows/ci.yml)

Quantara is a local-first financial research companion. An alpine marmot keeps one ongoing conversation with you and reaches out on its own: a morning brief, price alerts, a closing brief, notices when your portfolio or cash flow needs attention, and a weekly review. Behind it are a local Qwen model and Python research tools, and every figure it reports comes from your recorded data.

![Quantara portfolio overview with holdings and simulated equity](docs/assets/current-dashboard.png)

I am building it to learn quantitative finance, machine learning, and full-stack engineering. I want to understand how a result was produced: which data a strategy could see, when an order could fill, and whether a trained model holds up against a simple baseline. That has shaped both the research engine and the interface.

## Finding your way around

The sidebar has four places. On a phone they appear as a bar along the bottom.

- **Today** opens with what the marmot has for you: what arrived since your last visit, what it is working on or watching, and suggested next steps. Below that is the conversation. Every answer can show how it was produced: the steps, the tools it ran, the sources it used, and timing.
- **Portfolio** shows recorded cash, holdings and your latest simulation.
- **Tools** lists every research tool, grouped and searchable. Typing `/` in an empty message opens the same list from anywhere.
- **Settings** controls how often the marmot reaches out, along with its routines, market watches, memory and appearance.

The marmot's pose follows what is happening: it listens while you type, researches while a job runs, presents a fresh result, and raises an alert when something new arrives. A status line always says the same thing in words.

## What you can do
- Use **View holdings** and **Manage transactions** to inspect accounts, cash, and fractional shares. **Import price history** accepts daily, one-minute, or five-minute history, with exchange-calendar checks, corporate actions, and provenance. Yahoo history and optional Alpaca feeds are supported.
- Use **Create a strategy** to define rules, then **Run a backtest** to test them. Inspect next-bar execution, market and limit orders, fees, partial fills, chronological partitions, benchmarks, and exported trades. Walk-forward evaluation uses a fixed policy without retraining per fold.
- Use **Manage paper accounts** to run virtual accounts through historical replay or forward bar polling. Orders and fills persist, with duplicate protection, restart recovery, and stale-feed indicators. Native development uses the Poll action; the container scheduler polls completed provider bars.
- Research allocations and risk, including maximum Sharpe, minimum volatility, risk parity, Black-Litterman, CVaR, VaR, expected shortfall, drawdown, benchmark-factor exposure, and stress scenarios.
- Replay timestamped news and social records with **Browse signals**, compare cash-flow forecasts on chronological holdouts, or explore Canadian adjusted cost base and provisional superficial-loss cases with **Research Canadian tax**.
- Train seeded PPO/DDPG policies with **Train a policy** and compare held-out results with buy-and-hold, SMA, momentum, and a benchmark. Learning curves and checkpoint provenance stay with the run; training rewards and held-out returns appear separately.
- Ask in the chat about saved evidence using local Qwen and validated analytical tools. It supports streamed responses, saved conversations, document excerpts, retrieval, and page citations. Optional model dependencies enable neural training, sentiment, forecasting, and document embeddings.

See [implementation status](docs/IMPLEMENTATION.md) for the detailed feature scope and [data conventions](docs/DATA_CONVENTIONS.md) before preparing an import.

## A companion that reaches out

The marmot posts to Today without being asked. Each routine follows rules you set in **Settings**:

| Routine | When it posts |
| --- | --- |
| Morning brief | On market days at a time you choose. It covers cash and holdings, watches, work finished since the last brief, and what is scheduled. |
| Closing brief | After each market close, when you have price watches. |
| Portfolio check | When a position passes your concentration limit (valued at the latest close in your recorded market data, with its date, or at the last recorded trade price), or your recorded holdings change. |
| Cash flow | When a recurring payment falls within the days you choose, and, once you enter an opening balance, when the projected balance would fall below zero. |
| Weekly review | Once a week, on a day and time you choose. |
| Follow-ups | At most once a day, for loose ends such as a failed job or a stale paper account. |

- **How often it reaches out.** Choose **Quiet** (threshold alerts only), **Balanced** (adds the briefs and the weekly review, the default) or **Engaged** (adds follow-ups). Changing a single routine makes the level **Custom**.
- **Tone and timing.** Set the tone to brief or detailed, and set your time zone, quiet hours and weekdays only. A scheduled post that falls in quiet hours arrives when they end. Price alerts keep their own market timing.
- **Try a routine first.** **Run now** shows what a routine would post before you turn it on.
- **Unread count.** The sidebar counts what arrived since you last looked at Today.
- **Grounded in your records.** Routines read only recorded data, never estimate prices they don't have, stay silent when nothing changed, and never call the language model for figures.

## Working in the conversation

- Ask **"Catch me up"** to see new price alerts, briefs and completed tool runs since your previous recap. Each update links back to its source.
- Use **Context** in the message bar to select a portfolio, market history, and document retrieval. Your selections and timeline persist across sessions. Research outputs open with their charts, assumptions, trades, and downloadable records.
- Try “Remember my reporting currency is CAD” or “Watch AMD. If it falls 3% from the previous close, check the news.” **Edit memory** supports inspection, correction, export, and removal. **Set a market watch** lets you edit, pause, or resume a watch. A request like “Let me know if AMD rises 4%” opens a prefilled trigger for review.
- While the backend is running, watches check completed five-minute bars in regular US equity sessions. A threshold crossing saves a price study and posts an alert. The closing brief combines enabled watches. Alpaca news requires configured credentials. Each observation records its time and identifies unavailable coverage.
- The lead coordinates evidence retrieval, analytical tools, and review. For complex questions, specialists use the local model in sequence. Research calculations and the action picker also work during a model outage. Portfolio edits, virtual account controls, and model training are user-initiated.
- Earlier conversations appear as labeled history. Recent dialogue, source-linked summaries, matching historical entries, preferences, and records share a token budget. Open a source link to inspect the evidence behind a reply.

## Run locally

Use Python 3.12 and Node.js 22, the versions configured in [CI](.github/workflows/ci.yml). Installing dependencies needs internet access. The core app and synthetic demo work without Ollama, optional neural-model packages, or a market-data provider.

On Windows, run these commands from the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe scripts\setup_local.py
.\.venv\Scripts\python.exe -m uvicorn app:app --app-dir backend --host 127.0.0.1 --port 8000
```

Leave the API running. Open a second terminal at the repository root:

```powershell
cd frontend
npm ci
$env:BACKEND_URL = "http://127.0.0.1:8000"
npm run dev -- --port 3100
```

Open [http://127.0.0.1:3100](http://127.0.0.1:3100). Sign in with `TEAM_USERNAME` and `TEAM_PASSWORD` from the root `.env` file. The generated username defaults to `demo`. Copy the password value without its surrounding quotes; the browser does not prefill it. Setup saves credentials without printing them. Keep this ignored file private. On a single-user machine you can set `AUTO_LOGIN=true` in `.env` to skip the sign-in screen for requests from that computer; see [local setup](docs/LOCAL_SETUP.md) for when that is safe.

Open **Tools**, search for **Load research demo** and select **Load demo data**. Then open **View holdings** or **Run a backtest**. The demo creates labeled synthetic records in the signed-in account. API documentation is at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

On later runs, start the API and frontend with the same server commands and reuse your credentials. If setup reports `Configuration exists`, continue with the existing root `.env`. See [local setup](docs/LOCAL_SETUP.md) for Linux/macOS commands, login recovery, local AI, optional models, Docker, and team configuration.

## How it fits together

| Path                | Responsibility                                                                                        |
| ------------------- | ----------------------------------------------------------------------------------------------------- |
| `frontend/`         | Next.js, React, and TypeScript interface, interactive charts, typed API client, and browser workflows |
| `backend/quantara/` | FastAPI services for accounting, analytics, simulation, retrieval, and model research                 |
| `backend/tests/`    | Numerical, accounting, API, ownership, recovery, and model-evaluation checks                          |
| `scripts/`          | Setup, demonstrations, audits, generated API contracts, and benchmarks                                |
| `docs/`             | Data conventions, setup guidance, implementation status, and recorded verification                    |
| `legacy/`           | Preserved prototypes, excluded from the supported runtime                                             |

One accounting and execution engine serves historical backtests, paper replay, and the Gymnasium environment. Cash, holdings, fees, splits, dividends, and rewards therefore follow the same rules. Training records include seeds, requested and actual steps, costs, data fingerprints, package versions, and checkpoint checksums.

Native development uses SQLite and local executors with one API process. The container configuration uses PostgreSQL and Redis/Celery. Jobs have saved IDs, polling/SSE progress, retry, and cancellation. Databases, downloaded weights, and checkpoints live under the ignored `runtime/` directory in native development.

The assistant keeps numerical calculations in Python, validates analytical tool arguments, and retrieves document passages with citation checks. The generated [OpenAPI contract](docs/openapi.json) and frontend API types are checked together in CI to catch drift between the API and its client.

## Research limits

- All orders are virtual. Real brokerage execution and public onboarding are outside the current scope.
- Evaluation separates training, validation, and test history and enforces next-bar fills. Short synthetic runs demonstrate the mechanics; they do not establish predictive accuracy or trading outperformance. Saved comparisons include cases where a neural model underperforms a simple baseline.
- Fills use bar-based assumptions for costs and volume participation. Order-book queues, market impact, settlement delays, and dividend withholding are not modeled. Supplied dividend event dates determine credit timing. The [research audit](docs/RESEARCH_ACCURACY.md) documents the execution rules and leakage checks.
- Canadian tax outputs are research calculations. Missing affiliated records, unfinished future windows, and complex overlapping transactions remain provisional or need review. The tool does not produce a tax filing.
- Seeded results are checked on the tested runtime. Hardware and library versions can affect reproducibility. Older checkpoints need retraining to record learning curves that were not saved originally.
- Assistant explanations still need comparison with the cited evidence. Valid citation identifiers alone do not establish that every statement is correct.
- Live-provider behavior, prolonged forward-feed recovery, and the full container stack need acceptance checks in their intended environment. Plaid support is Sandbox-only.

## Verify a change

From the repository root, with native dependencies installed:

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check backend\quantara backend\tests scripts
.\.venv\Scripts\python.exe scripts\export_openapi.py
cd frontend
npm run types
npm run typecheck
npm run build
npm run test:e2e
```

Browser tests start an isolated API and production frontend on ports 8101/3101, which must be free. Build the frontend first. Windows uses installed Edge by default; Linux needs Playwright's Chromium installed. The [verification guide](docs/LOCAL_SETUP.md#verification-and-walkthroughs) covers browser selection, optional model checks, PostgreSQL integration, and demo scripts.

The [verification history](docs/VERIFICATION.md), [simulation and training audit](docs/RESEARCH_ACCURACY.md), and [visualization and assistant report](docs/VISUALIZATION_AND_ASSISTANT.md) record earlier runs and their limits. Their counts and timings describe those runs, not a fresh result for every revision. The CI badge above links to the current workflow status.
