# Quantara: notes for coding agents

Quantara is a local-first financial research workspace with a companion character, an alpine marmot. A Next.js frontend talks to a FastAPI backend through a same-origin proxy. Research calculations run in Python. A local Qwen model (through Ollama) explains recorded results and never produces the numbers itself. All trading is virtual.

Read `README.md` for the product, `docs/LOCAL_SETUP.md` for setup and `docs/DATA_CONVENTIONS.md` before touching imports.

## Environment

- Development machine: Windows, PowerShell. `rg` is not installed, so use the editor's search tools or `Select-String`.
- Python 3.12 in `.venv` at the repository root. Use `.\.venv\Scripts\python.exe`.
- Node.js 22. The frontend lives in `frontend/`.
- `.env` at the root holds the login (`TEAM_USERNAME`, `TEAM_PASSWORD`) and runtime settings. It is private and ignored. Never print, commit or copy its secrets into other files.
- `runtime/` (ignored) holds the SQLite database, model checkpoints, embeddings and the Ollama install. Do not delete it: it is the owner's research data.

## Run

```powershell
# API, from the repository root
.\.venv\Scripts\python.exe -m uvicorn app:app --app-dir backend --host 127.0.0.1 --port 8000
# Frontend, from frontend/
$env:BACKEND_URL = "http://127.0.0.1:8000"; npm run dev -- --port 3100
```

The owner usually previews a production build on port 3100 (`next start`). After any `npm run build`, that server must be restarted: it keeps serving the old HTML, whose script and style chunks no longer exist, and the page renders blank (the chunks return HTTP 400).

While agents have uncommitted frontend work in the main tree, serve the owner's preview from a clean worktree of the latest commit instead, so they never see half-finished changes. The worktree is at `C:\Users\Achita\AppData\Local\Temp\opencode\quantara-preview`, with `frontend\node_modules` as a junction to the main tree's. Run `git worktree add --detach <path> HEAD`, build there, then `next start --hostname 127.0.0.1 -p 3100` from its `frontend` folder with `BACKEND_URL=http://127.0.0.1:8000`. The API runs from the main tree, because backend changes are committed before restarting it.

## Verify

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check backend\quantara backend\tests scripts
.\.venv\Scripts\python.exe scripts\export_openapi.py
```

From `frontend/`: `npm run types`, `npm run typecheck`, `npm run build`, `npm run test:e2e`.

- Browser tests start their own API on port 8101 and production frontend on 3101, with a throwaway SQLite database (`runtime/e2e-<pid>.db`), a random password, and Ollama pointed at an unused port so the model-outage path is exercised deterministically. Build before running them, and keep those ports free.
- Windows runs Playwright with the installed Edge (`channel: "msedge"`).
- `QUANTARA_MODEL_TESTS=1` enables the optional neural-model tests and the policy-training browser test.
- CI (`.github/workflows/ci.yml`) fails if `docs/openapi.json` or `frontend/lib/api-types.ts` differ from what the code generates. Both are generated: change the backend schemas, then run `scripts/export_openapi.py` and `npm run types`. Never edit them by hand.
- Do not delete, skip or loosen a test to get to green. When navigation changes, update how a test reaches something, not what it protects.

## Architecture

```text
Browser ── /api/* ──> Next.js route handler ── /api/v1/* ──> FastAPI (backend/quantara/api.py)
  WorkspaceProvider     app/api/[...path]/route.ts             ├─ companion.py  timeline, memory, watches, evidence
  FieldChat, tools      (validates path, forwards              ├─ Services      research operations (service.py)
  Marmot (three.js)      cookie/origin, maps 503)              ├─ Jobs          queued work, progress, retry
                                                               ├─ LocalAgent    Qwen chat with validated tools (llm.py)
                                                               └─ Store         one records table + companion_entries
Background: watches.tick every 60 s (native thread, or Celery beat in Compose) posts alerts and closing briefs to the timeline.
```

### Backend (`backend/quantara/`)

- **Entry point.** `backend/app.py` calls `create_app()` in `api.py`. On startup it seeds the configured user, marks interrupted local jobs as failed, and starts the native watch scheduler.
- **Storage (`db.py`).** One generic `records` table: `id`, `kind`, `owner`, JSON `payload`, `version`, `created_at`. Kinds include portfolio, dataset, strategy, backtest, paper, report, model, document, news, job, settings, preference, watch, selection, user and session. `Store.get/list/edit/delete` always filter by `owner`, which is how ownership isolation works. `edit` takes a process lock plus `SELECT ... FOR UPDATE`, so read-modify-write is serialized on PostgreSQL across workers. Schema changes are numbered migrations in `Store.migrate()`: append a new version and never alter an old one. SQLite natively, PostgreSQL in Compose.
- **Auth.** PBKDF2-SHA256 with 600,000 iterations. A session token is stored only as its SHA-256 hash (kind `session`, 24 hours) and sent as an HttpOnly, SameSite=Strict cookie. The `owner` dependency authenticates every route and rejects cross-origin writes. Login is rate limited per client.
- **Jobs (`jobs.py`).** `submit` inserts the job record once, so request ids make it idempotent, then dispatches it. Locally that is a pool of two research workers plus one reserved chat worker; in Compose it is Celery with separate `celery` and `chat` queues. `execute` fences each run with an `attempt` id so cancellation and retries cannot be overwritten by a stale worker. Progress goes to `message`/`progress`, and live detail (`steps`, `phase`, `draft`) goes to `details` through `progress.snapshot`. On completion a chat job appends an `assistant` timeline entry, and other jobs append an `action` entry. Interrupted jobs are marked failed and retryable, never silently re-run.
- **Services (`service.py`).** `Services.run(operation, arguments, owner, progress)` dispatches to the research modules: market fetch, optimize, risk, backtest, paper step and poll, cash-flow forecast, tax, news ingest, fetch and impact, train, reindex, chat. Report-type results are cached by a `resource_id` derived from the job id, so a retried job returns the same record.
- **Research modules.**
  - `accounting.py` builds the ledger: cash, holdings and fees.
  - `market.py` handles data import, exchange calendars, completed bars and providers (Yahoo, optional Alpaca).
  - `simulation.py` is a shared next-bar execution engine used by backtests, paper replay and the RL environment.
  - `analytics.py` covers optimization and risk.
  - `forecast.py` forecasts cash flow.
  - `tax.py` handles Canadian ACB and superficial loss.
  - `news.py` covers signals and sentiment.
  - `rl.py` trains PPO/DDPG.
  - `retrieval.py` builds a FAISS index with a lexical fallback.
- **Companion.**
  - `timeline.py` keeps one persistent timeline per account (table `companion_entries`). Entries are written once per stable key with `append()`. Roles are `user`, `assistant`, `action` (a research result), `watch` (a price alert) and `brief`. The module also provides catch-up, history recall and summarization under a token budget.
  - `companion.py` exposes the HTTP contract: context selection, timeline paging, sending messages, memory/preferences, price watches and evidence lookup.
  - `commands.py` answers direct commands such as "remember" and "watch" without the model.
  - `context.py` fits the prompt into the 16K window with the Qwen tokenizer.
- **The agent (`llm.py`, `specialists.py`).** `LocalAgent.chat` runs these steps in order:
  1. Try a direct command.
  2. Recall relevant history.
  3. For complex questions, a "Researcher" specialist writes a search query.
  4. Retrieve document passages.
  5. Build a context of this owner's recent records.
  6. Let Qwen call tools whose arguments are validated against Pydantic schemas.
  7. A "Reviewer" specialist checks claims against the evidence, and a "Lead" repairs the answer once if needed.
  8. Check citations and save.

  Citations look like `[report:ID]`, `[backtest:ID]`, `[dataset:ID]`, `[portfolio:ID]`, `[entry:ID]` and `[doc:ID:pN]`. Model thinking is currently disabled (`"think": False`). Steps are recorded in `meta.steps` as `{role, activity}`.
- **Proactive work.** `watches.py` evaluates price watches on completed five-minute bars in regular US sessions, saves a study report at each threshold crossing, posts a `watch` entry and posts a combined closing `brief`. It is driven by `tick(store, at)`, so tests inject time.

### Frontend (`frontend/`)

- **One route, several surfaces.** `app/page.tsx` mounts `WorkspaceProvider` (`components/workspace/workspace-provider.tsx`), the single home of shared state. That covers the session, all record lists, jobs with live SSE progress, theme and preferences, the selected portfolio and dataset, the current surface and open tool, and the actions that change them. Components read it with `useWorkspace()`.
- **Surfaces and addresses.** `lib/surfaces.ts` lists the surfaces (Today, Portfolio, Tools, Settings) and maps URL hashes to them; a tool open on a surface has its own hash. The old `#assistant` hash is an alias for Today. To add a surface, add it there and register its component in the surface map in `components/workspace/shell.tsx`, which is also the page frame; the sidebar (`components/workspace/rail.tsx`, a bottom bar on phones) and the address handling pick it up.
- **Today.** `components/workspace/today.tsx` is the proactive home: the marmot's briefing, what arrived since the last visit, what is running or watched, and suggested next steps (`lib/briefing.ts`), above a feed of timeline entries rendered as cards (`components/agent/entry-card.tsx`, `lib/feed.ts`). The ask bar (`components/workspace/ask-bar.tsx`) is always available. Unread counts come from the backend inbox through `components/workspace/use-arrivals.ts`; Today marks entries seen once it has actually been viewed.
- **Reasoning trail.** `components/agent/reasoning-trail.tsx` and `lib/reasoning.ts` build one ordered "how this was produced" trail from an entry's `meta`: steps, tools, sources, retrieval, timing and warnings. While a reply runs, it shows the job's live `details.steps`. The model's own text (`meta.reasoning`, `details.reasoning`) appears as a separately labelled part only when it was recorded, and is rendered as plain text.
- **Tools.** The 29 research tools are listed in `lib/research-tools.ts` in five groups and shown on the Tools surface (`components/workspace/tools-surface.tsx`). An open tool renders in `components/workspace/tool-view.tsx`. Their forms are `components/workspace/*-tools.tsx`, composed by `tool-panels.tsx`. Memory and watch editors are in `components/field-tools.tsx`.
- **Settings.** `components/workspace/settings-surface.tsx` and `companion-settings.tsx` cover the proactivity level, tone, each routine (switch, parameters, schedule, last result, Run now), time zone, quiet hours, weekdays only, then watches, memory, appearance and account.
- **API access.** All calls go through `lib/client.ts` (`api`, `upload`) to `/api/...`. `app/api/[...path]/route.ts` proxies them to `BACKEND_URL/api/v1/...`. Types come from the generated `lib/api-types.ts`.
- **Marmot.** `components/marmot.tsx` lazy-loads three.js and `public/marmot/field-marmot.glb`. It has poses `Welcome`, `Research`, `Ready`, `Listening`, `Presenting`, `Alert` and `Resting`, and sizes `stage`, `thread` and `nav`. Under reduced motion or without WebGL it falls back to `public/marmot/portrait.webp`. Each instance owns a WebGL context, so keep at most two live on screen and use the portrait (`components/marmot-avatar.tsx`) elsewhere. The pose follows agent state through `lib/mascot-state.ts`, whose header comment gives the priority order, always with a status line in words. The model is generated: edit `scripts/build-marmot.mjs` and run `node scripts/build-marmot.mjs`. Never edit the `.glb`.
- **Styles.** `app/globals.css` holds the theme variables: a white light theme and a dark theme, switched through `data-theme`. `app/shell.css`, `app/today.css` and `app/surfaces.css` style the frame, Today and the other surfaces. `app/field.css` still holds the entry and tool-sheet styles. Fonts are local in `public/fonts`.
- **Browser tests.** Shared mocks live in `tests/mocks.ts`. Playwright clears `frontend/test-results/` at the start of every run, so save screenshots you want to keep elsewhere.

### Other folders

- `scripts/` holds setup, demo data, audits, OpenAPI export and benchmarks.
- `docs/` holds setup, data conventions, implementation status and recorded verification runs. Recorded counts describe those runs only.
- `legacy/`, `quantarafinal/` and the Chainlit files under `backend/.chainlit` are earlier prototypes, outside the supported runtime. Do not wire new work to them.

## Working with the owner

- **Don't ask for permission.** The owner has standing approval for running commands, starting and restarting the local servers, launching agents, committing on the working branch and editing project files. Do the work, then report what changed.
- **Still check first** before anything destructive or hard to undo: deleting the owner's data in `runtime/`, rewriting git history, pushing, or exposing the app beyond this machine.
- **Stop only when blocked** on something only the owner can provide, such as credentials, a manual step, or a genuine product decision with no reasonable default. When there is a reasonable default, take it and say which one you took.

## Rules that hold everywhere

- **Numbers come from Python and recorded data.** The language model explains, cites and chooses tools; it never computes or invents figures, trades, documents or performance. Proactive messages follow the same rule.
- **Every query is scoped by `owner`.** Never read or list records without it.
- **Background work is idempotent.** Anything posted to the timeline by background work uses a stable key, so restarts, overlapping ticks and two schedulers cannot duplicate it.
- **Time is injectable** in anything scheduled, so it can be tested.
- **Trading is virtual, and results are research.** Tax output is never presented as filing-ready, and nothing is presented as investment advice.
- **Keep it accessible.** Keep keyboard access, visible focus, labels and landmarks, and do not carry meaning by colour or by the marmot's pose alone. Respect reduced motion.

## Current work: companion redesign (branch `companion-redesign`)

The owner's goal is to turn Quantara into a proactive companion in the style of Dot and Muse:

- the marmot reaches out on a schedule and when something changes, rather than waiting in a chat box;
- user-tunable proactivity settings;
- a mainly white theme that keeps the earlier teal-and-coral look;
- a left sidebar with a few entries instead of the two-row top bar;
- the former tabs (market data, strategies, simulator, paper trading, signals, cash flow, tax, models) turned into tools;
- the marmot used throughout;
- a visible trail of how each answer was reached.

Status at the time of writing:

- **Committed:**
  - `44c5d30`: a checkpoint of the companion, watches and marmot work.
  - `3720ae1`: `page.tsx` split into the provider and components, with no visible change.
  - `35cb152`: four new marmot poses (`Listening`, `Presenting`, `Alert`, `Resting`) and the `stage`/`thread`/`nav` sizes.
  - `1744cb7`: backend proactive routines (morning and closing briefs, portfolio check, cash flow, weekly review, follow-ups) in `routines.py`, with per-account settings in `routine_settings.py` (proactivity `quiet`/`balanced`/`engaged`/`custom`, tone, timezone, quiet hours, weekdays only). Routes: `companion/settings`, `companion/routines`, `companion/routines/{id}/run`, `companion/inbox`, `companion/inbox/seen`. Routines run after the price watches on the same 60-second tick. It also adds an opt-in `AUTO_LOGIN` for a single-user machine, off by default.
  - `3e08056`: the frontend redesign. It adds the sidebar, the Today briefing and feed, the Tools surface, the marmot pose driven by agent state, the reasoning trail, proactive settings with routines and Run now, inbox-driven unread counts, and the white light theme.
  - `fdbfaea`: the model's own reasoning. With `LLM_THINK`, a per-account `show_reasoning` and a `LLM_THINK_TOKENS` budget (default 400) that never eats into the answer's tokens, it is published live as `details.reasoning` and saved as `meta.reasoning`. Specialists do not think, and the measurements are in `docs/VISUALIZATION_AND_ASSISTANT.md`.
  - `f601dbe`: the proxy passes the real `Host` as `x-quantara-client-host`, and auto sign-in refuses non-loopback hosts in both the proxy and the API. `npm start` binds to 127.0.0.1.
  - `751752b`: proactive routine review fixes (optional `starting_balance` for cash-flow shortfalls, holdings valued at latest completed dataset close with date, Run now marking conditions reported without changing scheduled gating, catch-up routine counts, timezone-change delivery, generic-exception backoff, `weekdays_only` delivery day, closing-brief timing, concurrent settings lock, expired/auto session cleanup, `Seen.entry_id` bound, native default origins dropping port 3000, and overlapping-ticks test).
  - `0d422d7`: soft minimal restyle after Cue and Manus (no divider rules, rounded surfaces, pill controls, DM Serif Text headlines, copy cleanup with >= 13px text and AA contrast), texting-style thread (grouped bubbles, day stamps, typing indicator, inline attachments), interactive marmot (pointer gaze, click reactions, keyboard action menu), and optional cash-flow opening balance in Settings.
  - `07bbd49`, `aea6caa`, `c4dc9aa`: standalone backend modules (`quant_stats.py`, `data_sources.py`, `screener.py`).
  - `e426ba1`: one-tap action proposals (`proposals.py`) and standing statistical monitors (`monitors.py`).
  - `360eb54`: on-demand RAG tool (`search_documents` + similarity threshold), removal of forced digit-triggered citation dumps, and Streamable HTTP MCP client (`mcp_client.py` + `/api/v1/companion/mcp`).
  - `68c38b2`: Phase 1 backend wiring — `/api/v1/quant/...` and `/api/v1/sources/...` endpoints + `LocalAgent` tools, **Deep Research** mode (`deep_research` flag + trigger phrases, `LLM_DEEP_THINK_TOKENS`), `research_ideas` routine + `GET /api/v1/companion/ideas` + `meta.suggested_actions`, proposal & monitor routes + scheduler tick + watch auto-diagnosis, configurable `RL_DEVICE`, and regenerated OpenAPI/TS types.
  - `bb24dbb`: Phase 2 frontend — External sources & MCP panel and standing monitors in Settings, clickable `[web:...]` external citations & `meta.suggested_actions` pill chips, **Deep research** pill in the composer, Approve / Dismiss proposal cards, and 10 new statistical quant & financial data tools (`quant-tools.tsx`).
  - Phase 3 hardening & verification: DNS/IPv4-mapped-IPv6 SSRF checks in `mcp_client.py` (at validation and request time), deterministic pre-submit `job_id` persistence in `proposals.py` for crash recovery, full `pytest` + `ruff` + `typecheck` + `build` + `test:e2e`, OpenAPI/type parity check, and live smoke test on ports 8000 & 3100.
  - `cc883d9`: Quantitative Paper-Trading Bot **M1** — pure pre-execution & post-bar risk gate + dual-HWM hysteresis drawdown circuit breaker (`risk_gate.py`, `RiskPolicy`, `rebalance_band`), new strategies (`tsmom`, `momentum_12_1` with `absolute_filter`, `hrp` rebalance, `reversal_5d`, `random_control`) with byte-identical `risk=None` parity, shared calendar-gated paper-bot scheduler (`paper_bots.py` called by `watches.start_native` and Celery `worker.poll_paper`, never `watches.tick`), crash-safe time-injectable `paper_poll`, and atomic `POST /api/v1/paper-accounts/{id}/reset-breaker`.
  - `5983910`, `f06b8cd`, `c0f7769`, `5a77c54`: Quantitative Paper-Trading Bot **M2–M4, detailed charts, 2019–2026 backtest audit & improvements**: `#bot` sidebar surface between `Today` and `Portfolio` with synchronized 3-panel quant graph (`bot-charts.tsx`, `bot-surface.tsx`), per-symbol fill view, costed baseline scorecard (`bot_eval.py` + `POST /api/v1/bot/evaluate`), shadow Qwen supervisor (`bot_agent.py` + `POST /api/v1/paper-accounts/{id}/review`), standalone kill-gated offline Kronos bake-off (`scripts/eval_kronos_bakeoff.py`), 7.9-year real Yahoo audit (`scripts/backtest_bot_audit.py`), portfolio-level TSMOM vol targeting, opt-in `cash_yield`, risk-gate presets (`Balanced` default / `Band only` / `Tight`), and exact `bar_timestamp` reset placement.
  - `b1b80da`: Real-use readiness — `DELETE /api/v1/paper-accounts/{id}` (refuses running bots), `GET /api/v1/paper-accounts/{id}/shadow-eval` (Qwen shadow vs 0ms deadband UI & API), proactive stable-key timeline alerts + non-blocking automatic event-driven `bot_review` queueing in `paper_poll`, all new quant strategies exposed in `strategy-tools.tsx`, dynamic 3-year defaults + ETF presets in `market-tools.tsx`, `All/Active/Stopped` bot filters & safe remove on `#bot`, and one-command loopback launcher `scripts/start_local.ps1`.
  - `4bfc025`, `52edc3f`, `5fb26d0`, `b5994b9`, `df230a9` + frontend lab UI: Rigorous Local Paper-Only Research Lab (all 5 topics) — reproducible experiment journal & single-use sealed frozen holdouts with PIT audit and cumulative trial DSR (`research_lab.py`), causal vol/trend/CUSUM/correlation & Hamilton (1989) 2-state Markov-switching regime diagnostics (`quant_stats.regime_diagnostics`), walk-forward forecast comparison & calibration with CRPS/interval/HLN-DM, post-cutoff Kronos hook and bounded structured-JSON Qwen directional evaluation (`forecast_lab.py`), exact reconcilable P&L/cost drag + Brinson-Fachler + Newey-West HAC multi-factor proxy attribution (`attribution.py`), and read-only Benjamini-Hochberg FDR anomaly scanner + `"anomaly_summary"` monitor (fixing `weekdays_only` and stat-monitor cooldowns) + 5 read-only `LocalAgent` lab tools (`anomalies.py`, `monitors.py`, `llm.py`) + `"Research lab"` tools group & monitor UI (`lab-tools.tsx`, `monitors-settings.tsx`, `research-lab.spec.ts`).
  - `c9831af`, `f6c7427`, `6a65d61`, `a22a9f6` + UI follow-ups (branch `audit-upgrades`): Architectural & Quantitative Audit upgrades — P0 runtime hardening (file-backed SQLite `WAL`/`busy_timeout=5000`/`synchronous=NORMAL`/`foreign_keys=ON`, bounded p50/p95/p99 span telemetry + asyncio event-loop stall watchdog + `GET /api/v1/telemetry`, memory-mapped read-only FAISS, zero-buffer SSE proxy headers + 15s `: ping` heartbeats), P1 quant integrity (opt-in Almgren et al. 2005 nonlinear market-impact slippage with byte-identical `"fixed"` parity, cancel-exempt operator kill switch `POST /api/v1/paper-accounts/{id}/kill-switch`, condition-number-aware `adaptive_allocation` HRP vs Ledoit-Wolf shrunk GMV at `POST /api/v1/quant/adaptive-allocation`, Kronos `2025-08-02` release-date warning rule), P2/P3 agentic upgrades (parallel owner-scoped TTL-cached MCP tool calls, bi-temporal companion memory + atomic supersession-chain erasure `POST /api/v1/companion/memory/{id}/erase`, KV-cache-friendly `STATIC_SYSTEM_PREFIX` + `llm`/`llm_tool` telemetry spans), and frontend UI controls (`bot-surface.tsx` kill switch & impact model, `simulation-tools.tsx` impact model, `quant-tools.tsx` Adaptive allocation tool, `field-tools.tsx` memory history & atomic erase, `audit-upgrades-ui.spec.ts`).
  - `9962061`, `c2dc160`, `445fcdc` + Phase 4 UI (branch `ibkr-live`): Interactive Brokers (IBKR) Canada Client Portal Gateway integration — loopback-only `broker_ibkr.py` adapter (CAD/USD, TSX `.TO`/`.V`/`.NE` & US listings, deterministic `cOID`, `/iserver/reply/{id}` precautionary confirmation), human-in-the-loop order approval (`/api/v1/broker/*`), hard safety caps (`DU...` paper vs `U...` live + `IBKR_LIVE_ENABLED=true` gate, per-order notional, daily order/buy-notional caps, symbol allowlist, no-shorting check against IBKR positions, cancel-exempt broker kill switch), strategy-to-IBKR rebalance planner (`/broker/rebalance-plan` + `/stage`) with Almgren (2005) pre-trade impact & CRA 30-day superficial-loss tax shield, live execution sync & implementation-shortfall drift tracker (`/broker/sync`), read-only `LocalAgent` `broker_readiness` tool, `docs/IBKR_CANADA_SETUP.md`, and `#bot` `BrokerPanel` UI (`broker-panel.tsx`, `broker-ibkr.spec.ts`).
- **Note on local GPU / RL training:** `RL_DEVICE=auto|cpu|cuda` is wired in `rl.py` and records the actual device used. The current `.venv` has CPU-only PyTorch (`2.8.0+cpu`, `cuda_available=False`), so `auto` falls back to CPU until a CUDA-enabled PyTorch wheel is installed.
- **Testing note:** on the owner's machine pytest's default temporary and cache folders can be access-denied, which shows up as dozens of setup errors. Run `pytest -p no:cacheprovider --basetemp <a writable folder>` instead.

Update this section as that work lands.
