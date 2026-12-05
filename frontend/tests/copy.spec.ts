import { test, expect } from "./fixtures";
import { entry, mockTimeline, mockWatches } from "./mocks";

/**
 * The screens say little, and what they say can be read. These protect the
 * copy pass: explanatory lines that only restated the screen stay out, text is
 * never set small, and every visible word has AA contrast against what is
 * behind it.
 */
const DAY = 1440;
const sample = () => [
  entry(1, "user", "How did the strategy do?", { job_id: "j1" }, "ask:a", DAY),
  entry(
    2,
    "assistant",
    "It returned **4.2%** [report:r1].",
    {},
    "reply:a",
    DAY - 2,
  ),
  entry(
    3,
    "brief",
    "Quiet overnight.",
    { routine: "morning_brief" },
    "m3",
    120,
  ),
  entry(4, "watch", "**AMD** fell 3.4%.", {}, "w4", 60),
  entry(
    5,
    "action",
    "Backtest completed.",
    { job_id: "jb", operation: "backtest" },
    "a5",
    30,
  ),
];

const surfaces = [
  ["today", "/#today"],
  ["bot", "/#bot"],
  ["tools", "/#tools"],
  ["settings", "/#settings"],
  ["portfolio", "/#portfolio"],
] as const;

const gone = [
  /Newest first/,
  /Everything is recorded in one timeline/,
  /tools in \d+ groups/,
  /Picking a level switches/,
  /I write to you on Today/,
  /Each one posts to Today/,
  /numbers always come from/,
  /Everything I can do for you/,
  /How I work with you/,
  /A clear starting point/,
  /Make room for/,
  /Invest with intention/,
  /new updates? for you/,
  /since you were last here/,
  /Runs it once, right now/,
];

for (const [name, address] of surfaces)
  test(`${name} has none of the explanatory lines that were cut`, async ({
    page,
  }) => {
    await mockTimeline(page, sample());
    await mockWatches(page, []);
    await page.goto(address);
    await expect(page.locator(".app-main")).toBeVisible();
    await page.waitForTimeout(500);
    const body = await page.locator("body").innerText();
    for (const phrase of gone) expect(body, String(phrase)).not.toMatch(phrase);
  });

test("headings are short and plain", async ({ page }) => {
  await mockTimeline(page, sample());
  await mockWatches(page, []);
  await page.goto("/#tools");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Tools");
  await page.goto("/#settings");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Settings");
  await page.goto("/#bot");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Bot");
  await page.goto("/#today");
  const headline = await page.getByRole("heading", { level: 1 }).textContent();
  expect(headline!.length).toBeLessThanOrEqual(32);
});

test("a tool card is one short line, and the list rows are the name alone", async ({
  page,
}) => {
  await mockTimeline(page, []);
  await mockWatches(page, []);
  await page.goto("/#tools");
  const tiles = page.locator(".tool-tile");
  await expect(tiles.first()).toBeVisible();
  const lines = await tiles.evaluateAll((els) =>
    els.map((el) => {
      const line = el.querySelector("span > span");
      return {
        text: (line?.textContent ?? "").length,
        height: line ? line.getBoundingClientRect().height : 0,
        size: line ? parseFloat(getComputedStyle(line).fontSize) : 0,
      };
    }),
  );
  for (const l of lines) {
    expect(l.text).toBeLessThanOrEqual(42);
    // At most two lines of text.
    expect(l.height).toBeLessThanOrEqual(l.size * 1.6 * 2 + 2);
  }
  // A row in a group is the name alone: it stays a single compact line.
  const row = (await page.locator(".tool-row").first().boundingBox())!;
  expect(row.height).toBeLessThan(64);
});

test("a routine is one line, and its facts are compact rows", async ({
  page,
}) => {
  await mockTimeline(page, []);
  await mockWatches(page, []);
  await page.goto("/#settings");
  const cards = page.locator(".routine");
  await expect(cards.first()).toBeVisible();
  for (const text of await cards.locator(".routine-head p").allTextContents())
    expect(text.length).toBeLessThanOrEqual(60);
  const facts = (await cards.first().locator(".routine-facts").boundingBox())!;
  expect(facts.height).toBeLessThan(110);
  // Custom is offered once it describes your settings, not before.
  await expect(page.getByRole("radio", { name: /^Custom/ })).toHaveCount(0);
});

test("no visible text is smaller than 13px, on a phone too", async ({
  page,
}) => {
  await mockTimeline(page, sample());
  await mockWatches(page, []);
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 860 });
    for (const [, address] of surfaces) {
      await page.goto(address);
      await expect(page.locator(".app-main")).toBeVisible();
      await page.waitForTimeout(500);
      const small = await page.evaluate(() => {
        const out: string[] = [];
        for (const el of Array.from(document.querySelectorAll("body *"))) {
          if (el.closest(".sr-only, script, style, svg")) continue;
          const own = Array.from(el.childNodes).some(
            (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0,
          );
          const rect = el.getBoundingClientRect();
          if (!own || rect.width === 0 || rect.height === 0) continue;
          const size = parseFloat(getComputedStyle(el).fontSize);
          if (size < 13)
            out.push(
              `${el.tagName.toLowerCase()}.${String(el.className).split(" ")[0]} ${size}px`,
            );
        }
        return out;
      });
      expect(small, `${address} at ${width}px`).toEqual([]);
    }
  }
});

for (const theme of ["light", "dark"] as const)
  for (const [name, address] of surfaces)
    test(`all visible text on ${name} has AA contrast (${theme})`, async ({
      page,
    }) => {
      await page.addInitScript(
        (t) => localStorage.setItem("quantara-theme", t),
        theme,
      );
      await mockTimeline(page, sample());
      await mockWatches(page, []);
      await page.goto(address);
      await expect(page.locator(".app-main")).toBeVisible();
      await page.waitForTimeout(800);
      const weak = await page.evaluate(() => {
        const parse = (c: string) => {
          const m = c.match(/rgba?\(([^)]+)\)/);
          if (!m) return [0, 0, 0, 0];
          const p = m[1].split(/[ ,/]+/).map(Number);
          return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
        };
        const over = (top: number[], under: number[]) => {
          const a = top[3];
          return [0, 1, 2]
            .map((i) => top[i] * a + under[i] * (1 - a))
            .concat(1);
        };
        const lum = (c: number[]) => {
          const f = (v: number) => {
            const s = v / 255;
            return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
          };
          return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]);
        };
        const behind = (el: Element) => {
          const stack: number[][] = [];
          for (let n: Element | null = el; n; n = n.parentElement) {
            const bg = parse(getComputedStyle(n).backgroundColor);
            if (bg[3] > 0) stack.push(bg);
            if (bg[3] === 1) break;
          }
          let out = parse(getComputedStyle(document.body).backgroundColor);
          if (out[3] === 0) out = [255, 255, 255, 1];
          for (const layer of stack.reverse()) out = over(layer, out);
          return out;
        };
        const bad: string[] = [];
        for (const el of Array.from(document.querySelectorAll("body *"))) {
          if (
            el.closest(
              ".sr-only, script, style, svg, [disabled], [aria-disabled='true']",
            )
          )
            continue;
          const own = Array.from(el.childNodes).some(
            (n) => n.nodeType === 3 && (n.textContent ?? "").trim().length > 0,
          );
          const rect = el.getBoundingClientRect();
          if (!own || rect.width === 0 || rect.height === 0) continue;
          const style = getComputedStyle(el);
          let opacity = 1;
          for (let n: Element | null = el; n; n = n.parentElement)
            opacity *= parseFloat(getComputedStyle(n).opacity);
          const color = parse(style.color);
          const back = behind(el);
          const fore = over(
            [color[0], color[1], color[2], color[3] * opacity],
            back,
          );
          const ratio =
            (Math.max(lum(fore), lum(back)) + 0.05) /
            (Math.min(lum(fore), lum(back)) + 0.05);
          const size = parseFloat(style.fontSize);
          const bold = parseInt(style.fontWeight, 10) >= 700;
          const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5;
          if (ratio < need)
            bad.push(
              `${el.tagName.toLowerCase()}.${String(el.className).split(" ")[0]} ${ratio.toFixed(2)} "${(el.textContent ?? "").trim().slice(0, 22)}"`,
            );
        }
        return bad;
      });
      expect(weak).toEqual([]);
    });
