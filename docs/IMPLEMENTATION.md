# Implementation status

Development lineage: `codex/complete-quantara`. Baseline: remote `origin/main` commit `2f28d508cbdff1882f26c1ec3c00b8a72076b5a0`, including the eight commits missing locally.
Alternate frontend chat work was reviewed. Broken combined-repository gitlinks supplied no recoverable source.
Original prototypes are preserved under `legacy/` and excluded from the supported runtime.

All seven milestones now have executable implementations. The earlier 15–25% estimate was informal; feature and verification evidence is more useful than a new percentage.

| Area | Implementation |
|---|---|
| Integration | Next.js/FastAPI, typed contracts, safe Markdown, team authentication, ownership isolation, versioned migrations, CI, native setup and Compose |
| Portfolio/data | Account cash/holdings/ledger, settings/watchlists, validated CSV/dedup, daily/1m/5m calendars, actions/provenance, Yahoo and optional Alpaca. Live Yahoo history import verified |
| Analytics | Equal weight, maximum Sharpe, minimum volatility, risk parity, Black–Litterman and CVaR; constraints/infeasibility, daily VaR/ES, drawdown, benchmark-factor exposure and shocks |
| Simulation | Shared next-bar accounting, five templates plus news/RL strategies, costs/partial fills/cash checks/limits/actions, chronological splits, walk-forward evaluation, benchmarks and trade export |
| Paper | Persisted lifecycle/orders/fills/balances, replay and forward polling, atomic cursor updates, duplicate/retry protection, completed bars, calendar-aware stale flags and failure/restart recovery |
| Signals/cash flow | Timestamped news/public social/CSV/replay, local DistilBERT and dedup, purged chronological news-impact evaluation; baseline/Prophet/LSTM, recurring payments, intervals, alerts and optional Plaid Sandbox |
| Canadian tax | Pooled CAD ACB, transaction-date FX, taxable/registered/affiliated distinctions, partial superficial-loss windows, provisional flags, harvesting proposals and CSV export |
| RL | Shared Gymnasium accounting, actual PPO/DDPG training, seeds/checkpoints, chronological held-out comparisons, executable saved policies |
| Conversation | One persistent timeline per account, a searchable tool picker, source-linked catch-ups since the previous recap, inline research results, editable memory, and an animated 3D marmot with a reduced-motion portrait |
| Qwen/documents | Local Qwen3.5-4B with a qualified 16K working window, specialist research and review, validated Python tools, cited document pages and saved records, local embeddings/FAISS with revision checks and lexical retrieval |
| Market watches | Completed five-minute bars, exchange-calendar scheduling, persistent price alerts, saved research at threshold crossings, combined closing briefs, and optional Alpaca headlines |
| Operations | Local jobs and shared Celery execution, PostgreSQL locked updates, SSE/polling, job cancellation/retry attempt fencing, Docker/CI configuration and automated demo/evaluation scripts |

See [verification results](VERIFICATION.md) for measured tests, local-model results and remaining environment acceptance.

## Companion routines and settings

The companion posts to the timeline on its own through six routines. They share the 60-second scheduler tick that drives price watches (`watches.tick`, run by the native thread or by Celery beat's `quantara.watch_market`), so no extra worker is needed. Code: `backend/quantara/routines.py` (routines, scheduling, inbox) and `backend/quantara/routine_settings.py` (settings models and time helpers).

Rules that hold for every routine:

- Every figure is computed in Python from recorded data; no language model is called. Each entry has `meta.routine`, `meta.as_of` (when the records were read), `meta.source` and `meta.sources` (what was read and how current it is).
- One entry per routine per period under a stable timeline key, so restarts, overlapping ticks and Celery plus the native thread together cannot post duplicates. Condition routines post only when there is something to say.
- Holdings are valued at the latest completed close for each symbol in the account's recorded market datasets (synthetic fixtures are skipped; only US-dollar portfolios use them), divided by any recorded split dated after that bar, plus recorded cash. Where several datasets or intervals cover a symbol, the close that was known latest wins, and a daily close beats an intraday bar that ended at the same moment. A symbol no dataset covers falls back to its last recorded buy or sell price (adjusted for later recorded splits). Each entry names the basis and its date next to the figure ("at the 2026-11-28 close", "at its last recorded trade price (2023-04-02)"), and a holding with neither source is left out of the total and named. Live prices are not recorded, and entries say so.
- A failing routine or account is logged and skipped; the next routine or account still runs. The outcome is kept as the routine's `last_result`.

| Routine | Role | Reads | Period key |
|---|---|---|---|
| `morning_brief` | `brief` | selected portfolio ledger, enabled watches, jobs and paper accounts since the previous brief, the exchange calendar, recurring cash items due today | `routine:morning_brief:<local date>`; market days only |
| `closing_brief` | `brief` | enabled watches' closing observations | `brief:<session date>` (unchanged) |
| `portfolio_check` | `watch` | selected portfolio ledger | hash of portfolio, holdings, cash, limit and a report counter; evaluated at most every 15 minutes |
| `cash_flow` | `watch` | recorded cash-flow transactions and the optional opening balance | hash of the newly announced items; evaluated at most hourly. Upcoming recurring payments are always posted; a "projected balance" shortfall only once an opening balance is set |
| `weekly_review` | `brief` | jobs, price alerts in the timeline, paper fills, all portfolios' transactions over the last seven days | `routine:weekly_review:<ISO week>` |
| `follow_up` | `assistant` | failed jobs, paper accounts, watches | `routine:follow_up:<local date>`; at most one a day |

Settings are stored per account (`GET`/`PUT /api/v1/companion/settings`; partial updates, validated). A new account is `balanced`. `proactivity` is derived from the routines' enabled flags: `quiet` is portfolio check and cash flow; `balanced` adds the morning and closing briefs and the weekly review; `engaged` adds follow-ups; anything else reads `custom`. Quiet hours (which may wrap midnight), the time zone, weekdays-only and the routine times apply to the routines only; price-watch alerts keep their own market timestamps. A scheduled routine that falls due inside quiet hours is delivered at the first tick after they end, within a late window (six hours for daily routines, a day for the weekly review, a day and a half for the closing brief); a routine is only delivered for due times after it was first seen enabled. The delivery day, not the due day, decides whether weekdays-only lets it out. A period is a local date or week, so after a time-zone change a period already delivered for the old zone is due again (its key then ends in the zone name). A failed attempt is retried no sooner than ten minutes later, and a condition routine waits out its interval. The closing brief is not sent for a close that happened while it was switched off, and a failure to build it is shown as the routine's last result.

`GET /api/v1/companion/routines` lists each routine with its schedule, last run and next due time. `POST /api/v1/companion/routines/{id}/run` runs one now, ignoring schedule, quiet hours and weekday limits; it posts under its own key (one per minute and content), so it does not use up the scheduled period, and it never changes when the scheduled check last ran (`last_check_at`) or how it last failed. It does mark what it reported, exactly as a scheduled run does, so the next scheduled check does not repeat it. `GET /api/v1/companion/inbox` and `POST /api/v1/companion/inbox/seen` track unseen proactive entries (routine posts, price alerts and briefs); the seen marker only moves forward.

Limits: the cash-flow shortfall projection extrapolates only recurring items found in the recorded transactions, starting from the recorded transactions plus the `starting_balance` setting (the opening balance), because no account balance is recorded. It has no default: while it is unset (`null`, which `0` also means, since earlier versions saved `0` for every account) the routine posts upcoming payments with a line asking for an opening balance and does not project a shortfall. Time zone data comes from `tzdata`, which `pandas` already requires.

## Model reasoning

The assistant's own reasoning is captured from Ollama's `message.thinking` stream and shown as a labelled part of each answer's trail. Code: `LocalAgent` in `backend/quantara/llm.py`.

- **Where it appears.** `meta.reasoning` (a plain string) on a finished `assistant` timeline entry, and `details.reasoning` (a string that grows) on the running chat job, published at the same cadence as `details.draft`. The field is absent when nothing was recorded. `jobs.snapshot` keeps `reasoning` across later phases the way it keeps `steps`.
- **Who thinks.** Only the main answer request of a companion turn. The Researcher, Reviewer and Lead repair never think: measured on `qwen3.5:4b`, the Researcher and the JSON-constrained Reviewer each used all 600 tokens thinking and returned nothing, so their verdicts would be lost (the Lead repair was not measured separately and is treated the same). Their work stays visible as `meta.steps`. Greetings do not think, direct commands never reach the model, and the hosted provider keeps stripping `think`, so those entries have no `meta.reasoning`.
- **Switches.** Per account, `show_reasoning` in `GET`/`PUT /api/v1/companion/settings` (default `true`; accounts saved before it existed load with the default). Off means `think: false` is sent, so there is no latency cost. Globally, `LLM_THINK=false` turns it off for every account whatever the setting says.
- **Budget.** Ollama 0.35 has no thinking budget for this model (`think` is only on/off; `"low"`/`"high"` made no difference) and counts thinking tokens against `num_predict`. `LLM_THINK_TOKENS` (default 400) is therefore a budget Quantara enforces while streaming, shared by every turn of one answer's tool loop. `num_predict` is `LLM_MAX_TOKENS` plus the thinking budget, so the answer keeps its own budget. When thinking passes the budget before any answer text or tool call (estimated conservatively, so it stops early rather than late), the stream is closed and the same request is repeated with thinking off. The partial reasoning is kept and ends with a note that it was cut. An answer that exceeds its own budget is still the "exhausted its explanation token limit" error.
- **Safety.** Reasoning is model output. It is stored as plain text, capped at 8,000 characters, stripped of control characters and `<think>` tags, and bracketed record tokens such as `[report:R1]` are unwrapped to `report:R1`, so it cannot link to records the answer did not cite. The system prompt asks for brief reasoning that follows the same evidence rules (numbers only from tools and saved records); that is an instruction to the model, not a check, so reasoning can still be wrong.
- **Failed or cancelled runs** never leave reasoning behind, the same as drafts. A completed answer keeps its reasoning even when the reviewer replaced the text with recorded findings; the warning and the Reviewer step say so.

Remaining external acceptance: Docker Desktop's WSL startup failure prevents a complete Compose run here. Redis/Celery transport, live Alpaca/Plaid credentials, and a long-running live paper/social-feed session still need validation in the intended environment. PostgreSQL itself was verified using an isolated native cluster. Remote CI has not been run by this session.

Research limits are explicit: synthetic fixtures are labelled; sparse bars are rejected; action publication can lag. Factor exposure uses one benchmark factor. Benchmark curves exclude simulated benchmark costs. Complex overlapping/affiliated ACB allocation is flagged for manual review. Short model runs demonstrate the workflows and do not establish investment performance.

Local/free-first team research uses virtual orders. Public onboarding, real brokerage execution and general-purpose tax filing remain outside scope.

## On-demand document search and MCP connectors

Document passages are no longer put in every prompt. `search_documents` (`query` 1-400 characters, `limit` 1-8, default 4) is one of the model's tools, offered only when the request has `use_rag` on and the account has at least one uploaded document. Its results come back as short `[doc:D1:pN]` tokens that resolve to `doc:<document id>:p<page>`; `meta.sources` holds the passages found (one per document page) and `meta.retrieval_mode` is `tool_on_demand` until a search runs, then `local_embeddings`, `lexical` or `lexical_pending_reindex`. With embeddings, `Retrieval.search` drops chunks whose cosine similarity is below `min_score` (default 0.25), so an unrelated question gets nothing back. The Researcher step runs only for complex companion turns that can reach documents, and the Evidence Reviewer only when the turn has something to check: retrieved passages, a tool call, external web sources, or a cited saved record.

The old "any digit in the reply" fallback that listed every record in context as `Available records for verification` is gone. A calculation tool that ran still attaches `Calculated sources: [report:...]`; nothing else is attached automatically, and citations the model invents are still removed.

**MCP client** (`backend/quantara/mcp_client.py`). A JSON-RPC 2.0 Streamable HTTP client (`initialize`, `notifications/initialized`, `tools/list`, `tools/call`) that reads plain JSON and `text/event-stream` replies, keeps the `Mcp-Session-Id`, sends `Authorization: Bearer <token>` when a token is set, and bounds each request to 15 seconds and 256 KB. Only `http(s)` URLs are accepted; cloud metadata and link-local addresses are refused, loopback is allowed, redirects are not followed, and error text never contains the URL or the token.

**Routes** (owner-scoped, records of kind `mcp_server`, at most 10 per account): `GET`/`POST /api/v1/companion/mcp`, `PUT`/`DELETE /api/v1/companion/mcp/{id}` and `POST /api/v1/companion/mcp/{id}/test`. A server view has `id`, `name`, `url`, `enabled`, `has_auth`, `status` (`untested`, `connected`, `error`), `tools` (`name`, `description`), `last_checked_at` and `last_error`; the token is write-only. In `PUT`, an omitted `auth_token` keeps the token and `""` clears it; changing the URL resets the status to `untested`.

**In chat.** Tools of enabled, connected servers (at most 12 in all) are offered as `mcp__<8-character server id>__<tool>`. A call is recorded in `meta.tools` as `{name, server, arguments, source_count}` (or `error`), and external articles found in the result (JSON `url`/`title`/`snippet` fields, markdown links, bare links) become `meta.web_sources`: `{id, title, url, snippet, server, tool}`, at most 8 per call and 20 per answer. The model cites them as `[web:W1]`, saved as `[web:<id>]`; a `web:` citation that matches no returned source is removed. A server that is down or errors becomes a tool error the model can answer around. The token is stored as plain text in the local database, like the rest of the account's records.