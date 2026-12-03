import { test, expect, openWorkspace, goTo } from "./fixtures";
import { entry, mockTimeline, mockWatches, runningChatJob } from "./mocks";

const settled = () => [
  entry(1, "user", "What is my recorded cash?", { job_id: "j0" }, "ask:a", 600),
  entry(
    2,
    "assistant",
    "Your recorded cash is 100.",
    { reply_to: "ask:a" },
    "reply:a",
    599,
  ),
];
const marmotButton = (page: import("@playwright/test").Page) =>
  page.getByRole("button", { name: /Quantara.s marmot/ });
const menu = (page: import("@playwright/test").Page) =>
  page.getByRole("menu", { name: "What I can do" });

test.describe("the marmot is a button with a menu", () => {
  test("it has a name, takes focus, opens by keyboard and returns focus on Escape", async ({
    page,
  }) => {
    await mockTimeline(page, settled());
    await mockWatches(page, []);
    await openWorkspace(page);
    const button = marmotButton(page);
    await expect(button).toHaveAttribute("aria-haspopup", "menu");
    await expect(button).toHaveAttribute("aria-expanded", "false");
    // Reachable by Tab, with a visible focus ring.
    await button.focus();
    await expect(button).toBeFocused();
    expect(
      await button.evaluate((el) => getComputedStyle(el).outlineStyle),
    ).not.toBe("none");
    await page.keyboard.press("Enter");
    await expect(button).toHaveAttribute("aria-expanded", "true");
    await expect(menu(page)).toBeVisible();
    const items = menu(page).getByRole("menuitem");
    await expect(items.first()).toBeFocused();
    // Arrow keys, Home and End move through the items and wrap.
    const count = await items.count();
    await page.keyboard.press("ArrowDown");
    await expect(items.nth(1)).toBeFocused();
    await page.keyboard.press("End");
    await expect(items.nth(count - 1)).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(items.first()).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(items.nth(count - 1)).toBeFocused();
    await page.keyboard.press("Home");
    await expect(items.first()).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(menu(page)).toHaveCount(0);
    await expect(button).toBeFocused();
    await expect(button).toHaveAttribute("aria-expanded", "false");
    // ArrowDown on the closed button opens it too.
    await page.keyboard.press("ArrowDown");
    await expect(menu(page)).toBeVisible();
    // Clicking elsewhere closes it.
    await page.getByLabel("Message Quantara").click();
    await expect(menu(page)).toHaveCount(0);
  });

  test("it says something from its state and offers what it can do right now", async ({
    page,
  }) => {
    await mockTimeline(page, [
      ...settled(),
      entry(3, "watch", "**AMD** fell 3.4%.", {}, "w3", 3),
    ]);
    await mockWatches(page, [
      {
        id: "w1",
        symbol: "AMD",
        direction: "below",
        percent: 3,
        enabled: true,
        status: "Watching",
      },
    ]);
    await page.route("**/api/portfolios", (r) => r.fulfill({ json: [] }));
    await page.route("**/api/market", (r) => r.fulfill({ json: [] }));
    await openWorkspace(page);
    await marmotButton(page).click();
    // The line is built from the real unseen count.
    await expect(page.locator(".marmot-pop .marmot-line")).toContainText(
      "one new thing",
    );
    const items = menu(page).getByRole("menuitem");
    await expect(items).toHaveText([
      /Create your first portfolio.*Suggested/,
      /Add market history.*Suggested/,
      /Catch me up.*1 new/,
      /What are you watching\?.*1 symbol/,
      /Run my morning brief now/,
      /Open tools/,
    ]);
  });

  test("the choices work, from any screen", async ({ page }) => {
    const timeline = await mockTimeline(page, settled());
    await mockWatches(page, [
      {
        id: "w1",
        symbol: "AMD",
        direction: "below",
        percent: 3,
        enabled: true,
        status: "Watching",
      },
    ]);
    await openWorkspace(page);
    const choose = async (name: RegExp) => {
      await marmotButton(page).click();
      await menu(page).getByRole("menuitem", { name }).click();
      await expect(menu(page)).toHaveCount(0);
    };
    // Open tools, from Today.
    await choose(/Open tools/);
    await expect(page).toHaveURL(/#tools$/);
    // What are you watching, from Tools: back to Today with its note.
    await choose(/What are you watching/);
    await expect(page).toHaveURL(/#today$/);
    await expect(page.locator("#watch-note")).toContainText("AMD");
    await page
      .locator("#watch-note")
      .getByRole("button", { name: "Dismiss" })
      .click();
    await expect(page.locator("#watch-note")).toHaveCount(0);
    // Catch me up, from Settings, sends the request and lands on Today.
    await goTo(page, "Settings");
    const sent = page.waitForRequest(
      (r) =>
        r.method() === "POST" && r.url().endsWith("/api/companion/messages"),
    );
    await page.route("**/api/companion/messages", (r) =>
      r.fulfill({ json: runningChatJob() }),
    );
    await choose(/Catch me up/);
    expect((await sent).postDataJSON().message).toBe("Catch me up");
    await expect(page).toHaveURL(/#today$/);
    // Run my morning brief now posts a message and shows it.
    let ran = 0;
    await page.route("**/api/companion/routines/morning_brief/run", (route) => {
      ran++;
      const posted = entry(
        9,
        "brief",
        "Morning brief: all quiet.",
        { routine: "morning_brief" },
        "m9",
        0,
      );
      timeline.entries.push(posted);
      return route.fulfill({
        json: {
          routine: "morning_brief",
          status: "posted",
          message: "Posted.",
          entry: posted,
        },
      });
    });
    await page.route("**/api/jobs?include_results=false", (r) =>
      r.fulfill({ json: [] }),
    );
    await goTo(page, "Portfolio");
    await choose(/Run my morning brief now/);
    expect(ran).toBe(1);
    await expect(page).toHaveURL(/#today$/);
    await expect(page.locator("#entry-9 .bubble-kind")).toHaveText(
      "Morning brief",
    );
    await expect(page.locator("#entry-9")).toBeInViewport();
  });

  test("when a routine has nothing to say, the marmot says so in the menu", async ({
    page,
  }) => {
    await mockTimeline(page, settled());
    await mockWatches(page, []);
    await page.route("**/api/companion/routines/morning_brief/run", (route) =>
      route.fulfill({
        json: {
          routine: "morning_brief",
          status: "nothing_to_report",
          message: "Nothing is scheduled today.",
          entry: null,
        },
      }),
    );
    await openWorkspace(page);
    await marmotButton(page).click();
    await menu(page)
      .getByRole("menuitem", { name: /Run my morning brief now/ })
      .click();
    await expect(page.locator(".marmot-pop .marmot-line")).toContainText(
      "Nothing to report. Nothing is scheduled today.",
    );
    await expect(menu(page)).toBeVisible();
  });

  test("the marmot on Today opens its own menu, and choosing in it does not close it by accident", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await mockTimeline(page, settled());
    await mockWatches(page, []);
    await openWorkspace(page);
    await page.locator(".hello-stage").click();
    const pop = page.locator(".hello-stage .marmot-pop");
    await expect(pop).toBeVisible();
    // A second marmot menu is never open at the same time.
    await expect(page.locator(".mascot-card .marmot-pop")).toHaveCount(0);
    await pop.getByRole("menuitem", { name: /Open tools/ }).click();
    await expect(page).toHaveURL(/#tools$/);
  });
});

test.describe("touching it makes it react, once at a time", () => {
  test("a burst of clicks starts one reaction, not six", async ({ page }) => {
    await mockTimeline(page, settled());
    await mockWatches(page, []);
    await openWorkspace(page);
    const card = page.locator(".mascot-card");
    const view = page.locator(".mascot-stage .marmot-view");
    await expect(card).toHaveAttribute("data-reactions", "0");
    // Six quick clicks (it opens, closes, opens...) are one reaction.
    for (let i = 0; i < 6; i++) await marmotButton(page).click({ delay: 0 });
    await expect(card).toHaveAttribute("data-reactions", "1");
    await expect(card).toHaveAttribute("data-reason", "touched");
    await expect(view).toHaveAttribute("data-pose", "Wave");
    // It settles back to its state, and no further reaction was queued.
    await expect(card).not.toHaveAttribute("data-reason", "touched", {
      timeout: 4000,
    });
    await expect(view).not.toHaveAttribute("data-pose", "Wave");
    await page.waitForTimeout(600);
    await expect(card).toHaveAttribute("data-reactions", "1");
  });

  test("the next touch is a different gesture with a different line", async ({
    page,
  }) => {
    await mockTimeline(page, settled());
    await mockWatches(page, []);
    await openWorkspace(page);
    const card = page.locator(".mascot-card");
    const view = page.locator(".mascot-stage .marmot-view");
    const line = page.locator(".marmot-pop .marmot-line");
    await marmotButton(page).click();
    const first = (await line.textContent())!;
    await expect(view).toHaveAttribute("data-pose", "Wave");
    await marmotButton(page).click();
    await expect(menu(page)).toHaveCount(0);
    await page.waitForTimeout(2100);
    await marmotButton(page).click();
    await expect(card).toHaveAttribute("data-reactions", "2");
    await expect(view).toHaveAttribute("data-pose", "EarFlick");
    expect(await line.textContent()).not.toBe(first);
  });
  test("while it reacts, what it is doing is still said in words", async ({
    page,
  }) => {
    const job = runningChatJob({ phase: "generating" });
    await mockTimeline(page, [
      entry(1, "user", "What changed?", { job_id: job.id }, "ask:live", 1),
    ]);
    await page.route("**/api/jobs?include_results=false", (r) =>
      r.fulfill({ json: [job] }),
    );
    await page.route("**/api/jobs/" + job.id + "/events*", (r) =>
      r.fulfill({
        contentType: "text/event-stream",
        body: "data: " + JSON.stringify(job) + "\n\n",
      }),
    );
    await openWorkspace(page);
    await marmotButton(page).click();
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      "touched",
    );
    await expect(page.locator(".mascot-status")).toContainText(
      "Reviewing the evidence",
    );
  });

  test("it nods when a message is sent, and looks at the box while you type", async ({
    page,
  }) => {
    const live = runningChatJob({ phase: "generating" });
    await mockTimeline(page, settled());
    await mockWatches(page, []);
    await openWorkspace(page);
    const card = page.locator(".mascot-card");
    const view = page.locator(".mascot-stage .marmot-view");
    await page
      .getByLabel("Message Quantara")
      .fill("How is my portfolio doing?");
    await expect(card).toHaveAttribute("data-reason", "listening");
    await expect(card).toHaveAttribute("data-gaze", "composer");
    await expect(view).toHaveAttribute("data-pose", "Listening");
    await page.route("**/api/companion/messages", (r) =>
      r.fulfill({ json: live }),
    );
    await page.route("**/api/jobs?include_results=false", (r) =>
      r.fulfill({ json: [live] }),
    );
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(card).toHaveAttribute("data-reason", "acknowledged");
    await expect(view).toHaveAttribute("data-pose", "Nod");
    await expect(page.locator(".mascot-status")).toHaveText(/Message sent/);
    // Then to work, with the head left to the notebook.
    await expect(card).toHaveAttribute("data-reason", "research", {
      timeout: 4000,
    });
    await expect(card).toHaveAttribute("data-gaze", "none");
  });

  test("it turns to present when a reply arrives", async ({ page }) => {
    const timeline = await mockTimeline(page, settled());
    await mockWatches(page, []);
    await openWorkspace(page);
    timeline.entries.push(
      entry(3, "assistant", "Here is what changed.", {}, "r3", 0),
    );
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      "presenting",
      {
        timeout: 15000,
      },
    );
    await expect(page.locator(".mascot-stage .marmot-view")).toHaveAttribute(
      "data-pose",
      "Presenting",
    );
  });
});

test.describe("when motion is reduced", () => {
  test("the portrait shows and everything still works, without the animation", async ({
    page,
  }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await mockTimeline(page, settled());
    await mockWatches(page, []);
    await openWorkspace(page);
    const view = page.locator(".mascot-stage .marmot-view");
    await expect(view).toHaveAttribute("data-renderer", "portrait");
    await expect(view.locator("img")).toHaveJSProperty("complete", true);
    const button = marmotButton(page);
    await button.click();
    await expect(menu(page)).toBeVisible();
    await expect(page.locator(".marmot-pop .marmot-line")).not.toBeEmpty();
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reactions",
      "1",
    );
    await menu(page)
      .getByRole("menuitem", { name: /Open tools/ })
      .click();
    await expect(page).toHaveURL(/#tools$/);
    // The keyboard works the same.
    await button.focus();
    await page.keyboard.press("Enter");
    await expect(menu(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(button).toBeFocused();
  });
});

test.describe("the head follows the pointer", () => {
  test("turns toward it, eases back when it is idle, and keeps within two live figures", async ({
    page,
  }) => {
    test.setTimeout(90000);
    await page.setViewportSize({ width: 1280, height: 900 });
    await mockTimeline(page, settled());
    await mockWatches(page, []);
    await openWorkspace(page);
    const stage = page.locator(".hello-stage");
    const figure = stage.locator(".marmot-view");
    await expect(figure).toHaveAttribute("data-renderer", "3d", {
      timeout: 20000,
    });
    await expect(page.locator(".marmot-view[data-renderer='3d']")).toHaveCount(
      2,
    );
    // Let the opening and arrival poses end so the figure is held still.
    await expect(page.locator(".mascot-card")).toHaveAttribute(
      "data-reason",
      "ready",
      {
        timeout: 20000,
      },
    );
    await page.waitForTimeout(1500);
    const shot = () => stage.screenshot({ animations: "disabled" });
    await page.mouse.move(640, 880);
    await page.mouse.move(1270, 450);
    await page.waitForTimeout(250);
    const idle = await shot();
    await page.mouse.move(20, 450, { steps: 6 });
    await page.waitForTimeout(1500);
    const left = await shot();
    await page.mouse.move(1270, 450, { steps: 6 });
    await page.waitForTimeout(1500);
    const right = await shot();
    expect(Buffer.compare(left, right), "left and right differ").not.toBe(0);
    expect(Buffer.compare(idle, left), "left differs from idle").not.toBe(0);
    // After the pointer rests, the head eases back toward centre: it no longer
    // matches the turned head.
    await page.waitForTimeout(6500);
    const rested = await shot();
    expect(
      Buffer.compare(rested, right),
      "rested differs from turned",
    ).not.toBe(0);
    expect(
      await page.locator(".marmot-view[data-renderer='3d']").count(),
    ).toBeLessThanOrEqual(2);
  });
});
