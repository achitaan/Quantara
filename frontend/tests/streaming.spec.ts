import { expect, test, openWorkspace } from "./fixtures";

test("assistant shows a streamed preview and then cited document evidence", async ({
  page,
}) => {
  const job = {
    id: "stream-preview-test",
    operation: "chat",
    arguments: {},
    status: "running",
    progress: 0.2,
    message: "Requesting local explanation",
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    error: null,
    result: null,
    details: {
      draft: "The document says",
      phase: "generating",
      retrieval_mode: "local_embeddings",
      source_count: 1,
    },
  };
  const result = {
    conversation_id: "preview-conversation",
    role: "assistant",
    content: "The document states a reserve target of CAD 100 [doc:test:p4].",
    retrieval_mode: "local_embeddings",
    latency_seconds: 2,
    sources: [
      {
        document_id: "test",
        name: "Reserve research note",
        page: 4,
        text: "The research cash reserve target is CAD 100.",
        citation: "doc:test:p4",
      },
    ],
    tools: [],
  };
  let finished = false,
    sent = false;
  await page.route("**/api/companion/timeline*", async (route) => {
    const after = Number(
      new URL(route.request().url()).searchParams.get("after") || 0,
    );
    const entries = [
      {
        id: 1,
        key: "ask",
        role: "user",
        content: "What is the reserve target?",
        meta: { job_id: job.id },
      },
      {
        id: 2,
        key: "reply",
        role: "assistant",
        content: result.content,
        meta: result,
      },
    ]
      .slice(0, finished ? 2 : sent ? 1 : 0)
      .filter((e) => e.id > after);
    await route.fulfill({ json: { entries, before: null } });
  });
  await openWorkspace(page);
  await page.route("**/api/companion/messages", async (route) => {
    sent = true;
    await route.fulfill({ json: job });
  });
  await page.route("**/api/jobs?include_results=false", async (route) => {
    // A response slower than the poll interval must still append one reply.
    if (finished) await new Promise((resolve) => setTimeout(resolve, 1200));
    await route.fulfill({
      json: [{ ...job, status: finished ? "complete" : "running" }],
    });
  });
  await page.route(
    "**/api/jobs/stream-preview-test/events?include_results=false",
    async (route) =>
      route.fulfill({
        contentType: "text/event-stream",
        body: "data: " + JSON.stringify(job) + "\n\n",
      }),
  );
  await page.route("**/api/jobs/stream-preview-test", async (route) =>
    route.fulfill({ json: { ...job, status: "complete", result } }),
  );
  await page
    .getByPlaceholder("Ask Quantara…")
    .fill("According to the document, what is the reserve target?");
  await page.getByRole("button", { name: /Send/ }).click();
  // The steps and the unchecked preview open from under the typing dots.
  await expect(page.locator(".streaming-reply .typing-dots")).toBeVisible();
  await page.locator(".streaming-reply details.trail > summary").click();
  await expect(page.locator(".streaming-reply")).toContainText(
    "Reply preview · checking sources",
  );
  await expect(page.locator(".streaming-reply")).toContainText(
    "The document says",
  );
  finished = true;
  const reply = page.locator("li.msg[data-role='assistant']");
  await expect(reply).toHaveCount(1);
  await expect(reply).toContainText("CAD 100");
  await expect(page.locator(".streaming-reply")).toHaveCount(0);
  // The sources sit in the reply's collapsed "how I worked this out" trail.
  await reply.getByText("How I worked this out").click();
  await expect(reply.getByText("Document sources used")).toBeVisible();
  await expect(
    reply.getByText("Reserve research note · page 4", { exact: true }),
  ).toBeVisible();
  await expect(
    reply.getByText("The research cash reserve target is CAD 100.", {
      exact: true,
    }),
  ).toBeVisible();
});
