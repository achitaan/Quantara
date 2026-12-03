# Research charts and assistant verification — 2026-10-01

Preview: http://127.0.0.1:3100. API: http://127.0.0.1:8200. Existing records are preserved.

## What is visible

- Simulator: sampled live replay valuations, completed equity/benchmark curves, drawdown, series toggles and pointer/keyboard inspection. Full trades and execution assumptions remain available. A historical run completes once; Paper trading processes further bars.
- Models: live mean log rewards in windows of up to 100 training steps, completed episode returns, and held-out policy/buy-and-hold/SMA/momentum/benchmark curves. These are actual recorded observations. Training rewards are explicitly distinguished from untouched test performance. Curves preserve starting capital and endpoints; metrics use the full evaluation history. Benchmarks exclude execution costs. Old checkpoints have no recoverable learning telemetry and must be retrained to record it.
- Assistant: streamed previews, elapsed time, retrieval mode, source count, tool progress, source excerpts with pages, stop control and prompt examples. Preview citations are unchecked until the completed answer replaces the draft. Failed/cancelled streams never become final explanations.

Reasoning (`meta.reasoning`, `details.reasoning`) is recorded when the account's `show_reasoning` setting and `LLM_THINK` allow it; see [Model reasoning](IMPLEMENTATION.md#model-reasoning) and the measurements below.

## Changes behind the interface

Ollama streaming preserves validated tool calls and final citation checks. Greetings and document-only questions avoid unnecessary analytical schemas and saved records. Default maximum output is 600 tokens, with a configurable 30-minute keep-alive. A dedicated local chat worker avoids waiting behind two occupied research workers. Job polling and SSE can omit completed result payloads; the UI fetches each newly completed result separately.

The MiniLM encoder loads cached weights offline on CPU and is reused between queries. This avoids repeated network metadata checks and preserves Qwen's GPU allocation. `scripts/cache_embedding_model.py` performs an explicit one-time download for a new installation. FAISS indexes still validate model/revision/dimensions/document hash; text search remains available before indexing. The current demo index has been rebuilt locally.

## Measured outcomes

These are warm measurements on this machine, not service-level guarantees. Cold model loading and longer/tool-based questions still take time.

| Case | Completed reply | Evidence |
| --- | ---: | --- |
| Greeting, first optimized warm call | 1.30 s | First observed preview 1.04 s; 59 prompt tokens |
| Greeting, repeated warm call | 0.65 s | First observed preview 0.27 s |
| Risk tool | 16.14 s | Expected tool selected; valid arguments and citation identifiers |
| Equal-weight optimization | 8.51 s | Expected tool selected; valid arguments and citation identifiers |
| Tax tool | 10.03 s | Expected tool selected; valid arguments; provisional limitations preserved |
| Document query with cached local embeddings | 4.17 s | Retrieved/cited actual page 4; no citation warning |
| Repeated document query | 1.85 s | Local embedding retrieval/context preparation about 0.09 s |
| Real site document query | 4.3 s | Four local passages visible; no browser errors |

The pre-change greeting took 139.54 seconds. That run included different residency/prompt conditions, so it is not a controlled throughput comparison. Actual analytical explanations remain model output: valid citation identifiers do not prove every inference is correct. Numerical calculations stay in Python and their records remain inspectable. No hosted inference fallback was added.

Fresh PPO (2,048 actual steps, 21 reward samples, 13 completed episodes) and DDPG (2,000 steps, 20 samples, 13 episodes) records are saved in the demo workspace. Their held-out charts show the policy alongside simple strategies; model outperformance is not asserted.

## Reasoning on and off

Measured 2026-12-02 on the same GTX 1660 SUPER with `qwen3.5:4b` (Ollama 0.35.0), warm, through the real application with `scripts/benchmark_thinking.py`: a throwaway database, one run per fresh conversation so earlier turns do not lengthen the prompt, three runs per cell (ranges shown). "First answer" is when answer text first appeared in the job details; "first reasoning" is when reasoning first appeared. These are measurements on one machine, not guarantees.

| Case | Reasoning | First reasoning | First answer | Total | Reasoning recorded |
| --- | --- | ---: | ---: | ---: | --- |
| Greeting | off or on (a greeting does not think) | n/a | 0.3 s | 0.7–1.0 s | none |
| Document question | off | n/a | 2.2–2.3 s | 6.1–6.8 s | none |
| Document question | on, 250 tokens | 2.2–2.6 s | 6.1–6.8 s | 9.7–9.9 s | about 850 characters, cut |
| Document question | on, 400 tokens (default) | 2.2–2.5 s | 8.6–8.8 s | 11.5–12.3 s | about 1,290 characters, cut |
| Document question | on, 500 tokens | 2.4–2.8 s | 10.9–11.4 s | 15.0–15.1 s | about 1,590 characters, cut |
| Risk tool question | off | n/a | 13.9–17.1 s | 21.7–25.9 s | none |
| Risk tool question | on, 250 tokens | 10.3–10.7 s | 20.7–21.4 s | 27.6–29.0 s (one run 45 s) | about 850 characters, cut |
| Risk tool question | on, 400 tokens (default) | 9.9–10.3 s | 22.1–23.1 s | 29.5–30.3 s | about 1,270 characters, cut |
| Risk tool question | on, 500 tokens | 11.0–11.3 s | 22.1–23.7 s | 38.1–55.8 s | about 1,130–1,300 characters, not cut |

- **Cost.** With the default budget, thinking adds about 6 s to the first answer text and 5–6 s to the total of a document or tool question, roughly doubling a document answer. The reasoning itself starts to appear after about 2 s (document) or 10 s (tool, which includes the Researcher step and loading the tool schemas). The greeting is unaffected.
- **Unbounded thinking is much worse.** With a 3,000-token budget, document questions thought for about 1,100 to 2,300 tokens (3,700 to 8,000 characters, 23 to 100 s in total), and one run looped until it hit the length cap. On this model the budget is what keeps the cost bounded, and the thinking usually passes it: the model writes a long numbered outline before answering. Most reasoning is therefore a cut outline that ends with the cut note, and the answer is then written without further thinking.
- **Quality.** In these runs the document answers were the same text and citation with and without thinking, and the risk question called the same tool (`analyze_risk`) with the same weights and dataset. The evidence Reviewer's verdict on the risk answer is noisy in both modes (some runs end "limited" either way), and three runs per cell are too few to claim a difference.
- **Specialists.** With thinking on, the Researcher and the JSON-constrained Reviewer each spent all 600 tokens thinking and returned nothing (the Reviewer in 4 of 4 runs, the Researcher in 2 of 2, direct calls to Ollama), against 0.2–2 s with thinking off. They never think.
- **Token budget.** `think: true` with `num_predict: 100` returned 100 tokens of thinking, no answer and `done_reason: length`: thinking tokens count against `num_predict`.

If the extra wait is not wanted, turn reasoning off per account (`show_reasoning`), globally (`LLM_THINK=false`), or shorten it with `LLM_THINK_TOKENS`.

## Checks and artifacts

- Backend suite: 69 passed, 9 optional/integration checks skipped. New checks cover partial/incomplete streams, cancellation, citation resolution, minimal greeting context, replay snapshot accounting and the reserved chat worker.
- Additional real neural checks: both PPO and DDPG reproducibility/held-out isolation/checksum tests passed; cached MiniLM/FAISS and DistilBERT verification passed with the local cache selected.
- Five browser workflows passed: end-to-end research, real policy training/interactive charts, streamed preview/source display, mobile navigation/safe rendering and theme persistence.
- Production build, TypeScript/API contract generation, Ruff and whitespace checks pass. The actual desktop server also rendered training curves and a cited RAG answer without JavaScript errors.

Ignored runtime evidence: `assistant-latency-before.json`, `assistant-latency-after.json`, `qwen-optimized-evaluation.json`, `rag-optimized-acceptance.json`, `training-visualization-acceptance.json`, `training-preview.png`, `assistant-rag-preview.png`. Full training rewards/checkpoint provenance live in the database and the checkpoint details panel.
