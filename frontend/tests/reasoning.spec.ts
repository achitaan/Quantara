import { expect, test } from "@playwright/test";
import {
  finishedTrail,
  hasTrail,
  liveTrail,
  reasoningText,
  trailSummary,
} from "../lib/reasoning";

const recorded = {
  steps: [
    { role: "Researcher", activity: "Searched the documents" },
    { role: "Reviewer", activity: "Checked 2 claims" },
  ],
  tools: [
    {
      name: "run_backtest_summary",
      arguments: { strategy: "balanced", window: "test", nested: { x: 1 } },
      report_id: "r1",
    },
    { name: "price_lookup", error: "No data for XYZ" },
  ],
  sources: [
    { document_id: "d", name: "Risk handbook", page: 4, text: "A passage." },
  ],
  retrieval_mode: "local_embeddings",
  latency_seconds: 12.44,
  warning: "One figure could not be verified.",
};

test("a finished trail is built only from what was recorded", () => {
  const t = finishedTrail(recorded);
  expect(t.steps).toEqual(recorded.steps);
  expect(t.tools.map((x) => x.name)).toEqual([
    "run_backtest_summary",
    "price_lookup",
  ]);
  expect(t.tools[0]).toMatchObject({
    reportId: "r1",
    inputs: "strategy balanced · window test",
  });
  expect(t.tools[1].error).toBe("No data for XYZ");
  expect(t.passages).toEqual([
    { name: "Risk handbook", page: "4", text: "A passage." },
  ]);
  expect(t.retrieval).toEqual({ mode: "local embeddings", passages: 1 });
  expect(t.seconds).toBeCloseTo(12.44);
  expect(t.warning).toBe("One figure could not be verified.");
});

test("the model's reasoning appears only when the field is present", () => {
  expect(finishedTrail(recorded).reasoning).toBeUndefined();
  expect(trailSummary(finishedTrail(recorded))).not.toContain("reasoning");

  const withText = finishedTrail({
    ...recorded,
    reasoning: "Compare the two returns first.",
  });
  expect(withText.reasoning).toBe("Compare the two returns first.");
  expect(trailSummary(withText)).toContain("model reasoning");
});

test("empty or malformed reasoning is treated as absent, never faked", () => {
  for (const value of ["", "   \n", null, undefined, 42, {}, ["a"]])
    expect(reasoningText(value), String(value)).toBeUndefined();
  expect(finishedTrail({ steps: [], reasoning: "" }).reasoning).toBeUndefined();
  // Recorded steps are never copied into the reasoning part.
  expect(finishedTrail(recorded).reasoning).toBeUndefined();
});

test("the collapsed summary is one line of counts", () => {
  expect(trailSummary(finishedTrail(recorded))).toBe(
    "2 steps · 2 tools · 1 passage · 12.4s · 1 warning",
  );
  expect(trailSummary(finishedTrail({ steps: [recorded.steps[0]] }))).toBe(
    "1 step",
  );
});

test("an entry with nothing recorded has no trail", () => {
  for (const meta of [{}, null, undefined, "text", { steps: "x" }])
    expect(hasTrail(finishedTrail(meta)), String(meta)).toBe(false);
});

test("a live trail follows the job's steps, phase and draft", () => {
  const t = liveTrail(
    {
      phase: "generating",
      draft: "The document says",
      retrieval_mode: "local_embeddings",
      source_count: 3,
      steps: [{ role: "Researcher", activity: "Wrote a query" }],
    },
    "Requesting local explanation",
  );
  expect(t.steps).toEqual([{ role: "Researcher", activity: "Wrote a query" }]);
  expect(t.current).toBe("Writing the reply");
  expect(t.draft).toBe("The document says");
  expect(t.retrieval).toBe("local embeddings · 3 passages");
  expect(t.reasoning).toBeUndefined();
});

test("live reasoning grows with the job and is absent otherwise", () => {
  const a = liveTrail({ phase: "generating", reasoning: "First" }, "");
  const b = liveTrail({ phase: "generating", reasoning: "First, then" }, "");
  expect(a.reasoning).toBe("First");
  expect(b.reasoning).toBe("First, then");
  expect(liveTrail({ phase: "generating" }, "").reasoning).toBeUndefined();
  expect(liveTrail({ reasoning: "" }, "").reasoning).toBeUndefined();
});

test("a running tool is named, and unknown phases fall back to the message", () => {
  expect(liveTrail({ phase: "tool", tool: "run_backtest" }, "").current).toBe(
    "Running run backtest",
  );
  expect(liveTrail({ phase: "backtest" }, "Bar 40 of 200").current).toBe(
    "Bar 40 of 200",
  );
  expect(liveTrail({}, "").current).toBe("Working");
  expect(liveTrail(null, "Starting").current).toBe("Starting");
});
