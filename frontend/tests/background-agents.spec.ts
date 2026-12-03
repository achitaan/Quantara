import { expect, test } from "./fixtures";

test("background research agent: create, check now with activity trace, edit notification mode, pause and remove against real backend", async ({
  page,
}) => {
  await page.goto("/#settings");
  const section = page.locator("section", {
    has: page.getByRole("heading", { name: "Statistical monitors" }),
  });
  await expect(section).toBeVisible();

  await section.getByLabel("What to watch").selectOption("job_watcher");
  await section.getByLabel("Check schedule").selectOption("360");
  await section.getByLabel("Name (optional)").fill("Live job watcher");
  await section.getByRole("button", { name: "Add monitor" }).click();

  const card = section
    .locator("li.monitor-card")
    .filter({ hasText: "Live job watcher" });
  await expect(card).toBeVisible();
  await expect(card).toContainText("Every 6h");

  // Run now against the real FastAPI backend and inspect the expandable activity trace.
  await card.getByRole("button", { name: /Check now/ }).click();
  await expect(card.locator("details.monitor-trace")).toBeVisible();
  await card.locator("details.monitor-trace > summary").click();
  await expect(card.locator("details.monitor-trace li")).toHaveCount(1);

  // Edit notification mode to silent and verify it persists.
  await card.getByRole("button", { name: /^Edit/ }).click();
  await card.getByLabel("Notifications").selectOption("silent");
  await card.getByRole("button", { name: "Save" }).click();
  await expect(card).toContainText("Silent");

  // Pause via the switch, then remove cleanly.
  await card.getByRole("switch", { name: "Live job watcher" }).click();
  await expect(card).toContainText("Paused");

  await card.getByRole("button", { name: /^Remove/ }).click();
  await card.getByRole("button", { name: /Yes, remove/ }).click();
  await expect(card).toHaveCount(0);
});
