import {
  test as base,
  expect,
  type APIRequestContext,
  type Page,
} from "@playwright/test";

type AuthState = Awaited<ReturnType<APIRequestContext["storageState"]>>;

// Each test gets a fresh browser context, while its worker logs in only once.
// UI sign-in/sign-out tests create separate sessions so revocation stays isolated.
export const test = base.extend<{}, { authenticatedState: AuthState }>({
  authenticatedState: [
    async ({ playwright }, use, workerInfo) => {
      const request = await playwright.request.newContext({
        baseURL: workerInfo.project.use.baseURL,
      });
      try {
        const response = await request.post("/api/auth/login", {
          data: { username: "demo", password: process.env.TEAM_PASSWORD! },
        });
        expect(response.ok(), "Test session login must succeed").toBeTruthy();
        await use(await request.storageState());
      } finally {
        await request.dispose();
      }
    },
    { scope: "worker" },
  ],
  storageState: async ({ authenticatedState }, use) => use(authenticatedState),
});

export { expect };

export async function openWorkspace(page: Page) {
  await page.goto("/#assistant");
  await expect(
    page.getByRole("textbox", { name: "Message Quantara" }),
  ).toBeVisible();
}

export async function signIn(page: Page) {
  await page.context().clearCookies();
  await page.goto("/#assistant");
  await page
    .getByRole("textbox", { name: "Username", exact: true })
    .fill("demo");
  await page
    .getByLabel("Password", { exact: true })
    .fill(process.env.TEAM_PASSWORD!);
  await page.getByRole("button", { name: "Enter workspace" }).click();
  await expect(
    page.getByRole("textbox", { name: "Message Quantara" }),
  ).toBeVisible();
}

export async function openAction(page: Page, name: string) {
  await page.getByRole("button", { name: "Tools", exact: true }).click();
  const picker = page.getByRole("dialog", { name: "Research tools" });
  await picker.getByRole("searchbox").fill(name);
  await picker.getByRole("button", { name, exact: true }).click();
}

/** Opens a screen from the workspace navigation (the sidebar, or the phone's bottom bar). */
export async function goTo(
  page: Page,
  name: "Today" | "Portfolio" | "Tools" | "Settings",
) {
  await page
    .getByRole("navigation", { name: "Workspace", exact: true })
    .getByRole("link", { name: new RegExp("^" + name + "\\b") })
    .click();
}

export async function goToday(page: Page) {
  await goTo(page, "Today");
  await expect(
    page.getByRole("region", { name: "Conversation" }),
  ).toBeVisible();
}
