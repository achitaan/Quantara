"""Compare answers with and without the model's reasoning, through the real application.

Starts the API in this process with a throwaway database and runtime folder (never the
owner's), talks to the local Ollama server, and records for each case: time to the first
answer text, total time, reasoning length, whether thinking hit its budget, the tools chosen
and the answer. Nothing here touches runtime/quantara.db.

    .\\.venv\\Scripts\\python.exe scripts\\benchmark_thinking.py --runs 2 --budgets 0 400 800

A budget of 0 turns reasoning off (the account setting); any other value is LLM_THINK_TOKENS.
"""

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ["TEAM_PASSWORD"] = secrets.token_urlsafe(18)
os.environ["AUTO_LOGIN"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from quantara.api import create_app  # noqa: E402
from quantara.config import Settings  # noqa: E402
from quantara.timeline import Entry  # noqa: E402


def wait(client, job_id, limit=400):
    """Poll the job like the browser does and note when reasoning and answer text first appear."""
    start, seen = time.perf_counter(), {}
    while time.perf_counter() - start < limit:
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        details = job.get("details") or {}
        now = time.perf_counter() - start
        if details.get("reasoning") and "first_reasoning" not in seen:
            seen["first_reasoning"] = now
        if details.get("draft") and "first_answer" not in seen:
            seen["first_answer"] = now
        if job["status"] in ("complete", "failed", "cancelled"):
            seen["total"] = now
            return job, seen
        time.sleep(0.05)
    raise TimeoutError(job_id)


def main(runs, budgets, output, only=None):
    root = Path(tempfile.mkdtemp(prefix="quantara-think-"))
    settings = replace(
        Settings(),
        runtime=root,
        database_url="sqlite:///" + str(root / "bench.db"),
        demo_mode=True,
        llm_think=True,
    )
    app = create_app(settings)
    rows = []
    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": os.getenv("TEAM_USERNAME", "demo"), "password": os.environ["TEAM_PASSWORD"]},
        )
        login.raise_for_status()
        demo = client.post("/api/v1/demo", json={}).json()
        marker = "thinkbench" + uuid4().hex[:8]
        name = "Cash reserve note " + marker
        client.post(
            "/api/v1/documents",
            json={
                "name": name,
                "page": 4,
                "text": marker + ": This synthetic validation note sets the research cash reserve target at CAD 12,345. "
                "This is a test fixture, not a recommendation.",
            },
        ).raise_for_status()
        cases = [
            ("greeting", "Hi"),
            ("document", f"According to {name}, what is the cash reserve target and currency? Cite the document page."),
            (
                "tool",
                "Use analyze_risk to calculate VaR and expected shortfall for equal AAPL/MSFT weights using dataset "
                + demo["dataset_id"],
            ),
        ]
        cases = [c for c in cases if not only or c[0] in only]
        agent = app.state.services.agent
        for budget in budgets:
            client.put("/api/v1/companion/settings", json={"show_reasoning": budget > 0}).raise_for_status()
            agent.settings = replace(settings, llm_think_tokens=budget or settings.llm_think_tokens)
            warm = client.post("/api/v1/companion/messages", json={"turn_id": "warm" + uuid4().hex[:10], "message": "Hi"})
            wait(client, warm.json()["id"])
            for label, message in cases:
                for run in range(runs):
                    turn = f"t{uuid4().hex[:12]}"
                    sent = client.post("/api/v1/companion/messages", json={"turn_id": turn, "message": message})
                    sent.raise_for_status()
                    job, seen = wait(client, sent.json()["id"])
                    result = job.get("result") or {}
                    entries = client.get("/api/v1/companion/timeline", params={"limit": 20}).json()["entries"]
                    entry = next((e for e in entries if e["role"] == "assistant" and e.get("meta", {}).get("job_id") == job["id"]), {})
                    meta = entry.get("meta", {})
                    requests = (result.get("timing") or {}).get("requests", [])
                    rows.append(
                        {
                            "budget": budget,
                            "case": label,
                            "run": run,
                            "status": job["status"],
                            "first_reasoning_s": seen.get("first_reasoning"),
                            "first_answer_s": seen.get("first_answer"),
                            "total_s": seen["total"],
                            "reasoning_chars": len(meta.get("reasoning", "")),
                            "think_cut": any(r.get("think_cut") for r in requests),
                            "output_tokens": sum(r.get("output_tokens", 0) for r in requests),
                            "model_requests": len(requests),
                            "tools": [t["name"] for t in result.get("tools", [])],
                            "mode": result.get("mode"),
                            "warning": result.get("warning"),
                            "answer": (entry.get("content") or "")[:400],
                            "reasoning": (meta.get("reasoning") or "")[:600],
                        }
                    )
                    print(json.dumps({k: v for k, v in rows[-1].items() if k not in ("answer", "reasoning")}), flush=True)
                    # Every run starts from the same empty conversation: earlier turns would otherwise
                    # lengthen the prompt and slow later runs, hiding the cost being measured.
                    with app.state.store.sessions.begin() as tx:
                        tx.query(Entry).delete()
    Path(output).write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print("wrote", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--budgets", type=int, nargs="+", default=[0, 400])
    parser.add_argument("--cases", nargs="+", choices=["greeting", "document", "tool"])
    parser.add_argument("--output", default=str(Path(tempfile.gettempdir()) / "quantara-thinking-benchmark.json"))
    arguments = parser.parse_args()
    main(arguments.runs, arguments.budgets, arguments.output, arguments.cases)
