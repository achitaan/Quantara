import { test, expect } from "@playwright/test";
import { NextRequest } from "next/server";
import { GET, POST } from "../app/api/[...path]/route";

// The proxy hands the visitor's Host to the API in x-quantara-client-host, so the API can
// refuse AUTO_LOGIN for anyone who is not addressing this machine. These tests call the
// route handler directly with a stand-in for the API, so they do not depend on AUTO_LOGIN.

type Seen = { url: string; headers: Headers };
const calls: Seen[] = [];
const realFetch = globalThis.fetch;
let reply: () => Response = () => Response.json({ username: "demo" });

test.beforeEach(() => {
  calls.length = 0;
  reply = () => Response.json({ username: "demo" });
  globalThis.fetch = (async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), headers: new Headers(init?.headers) });
    return reply();
  }) as typeof fetch;
});
test.afterEach(() => {
  globalThis.fetch = realFetch;
});

function ask(
  path: string[],
  host: string,
  headers: Record<string, string> = {},
  method = "GET",
) {
  const request = new NextRequest("http://placeholder/api/" + path.join("/"), {
    method,
    headers: { host, ...headers },
    body: method === "GET" ? undefined : "{}",
  });
  const handler = method === "GET" ? GET : POST;
  return handler(request, { params: Promise.resolve({ path }) });
}

test("forwards the Host the visitor used", async () => {
  const response = await ask(["auth", "me"], "127.0.0.1:3100");
  expect(response.status).toBe(200);
  expect(calls).toHaveLength(1);
  expect(calls[0].headers.get("x-quantara-client-host")).toBe("127.0.0.1:3100");
});

test("a copy of the header sent by the browser is discarded", async () => {
  await ask(["auth", "me"], "evil.example:3100", {
    "x-quantara-client-host": "127.0.0.1:3100",
    cookie: "quantara_session=abc",
  });
  expect(calls).toHaveLength(1);
  expect(calls[0].headers.get("x-quantara-client-host")).toBe("evil.example:3100");
  // Even a request with no Host of its own cannot smuggle one through.
  await ask(["portfolios"], "", { "x-quantara-client-host": "localhost" });
  expect(calls[1].headers.get("x-quantara-client-host")).not.toBe("localhost");
});

test("a session check from a non-loopback Host without a session is refused without asking the API", async () => {
  for (const host of [
    "192.168.1.20:3100",
    "evil.example:3100",
    "localhost.evil.example:3100",
    "127.0.0.1.evil.example",
    "",
  ]) {
    for (const cookie of [undefined, "quantara_session=signed-out"]) {
      const response = await ask(
        ["auth", "me"],
        host,
        cookie ? { cookie } : {},
      );
      expect(response.status, host + " " + cookie).toBe(401);
    }
  }
  expect(calls).toHaveLength(0);
});

test("a session check from a non-loopback Host never comes back signed in", async () => {
  reply = () =>
    new Response('{"username":"demo"}', {
      status: 200,
      headers: {
        "content-type": "application/json",
        "set-cookie": "quantara_session=fresh; HttpOnly",
      },
    });
  const response = await ask(["auth", "me"], "192.168.1.20:3100", {
    cookie: "quantara_session=stale",
  });
  expect(calls).toHaveLength(1); // a cookie is present, so the API decides...
  expect(response.status).toBe(401); // ...but a new session is never handed out
  expect(response.headers.get("set-cookie")).toBeNull();
});

test("loopback visitors and every other request are passed through", async () => {
  for (const host of ["localhost:3100", "127.0.0.1:3100", "[::1]:3100"]) {
    expect((await ask(["auth", "me"], host)).status, host).toBe(200);
  }
  // Ordinary LAN use: a session cookie on another route, and password login.
  expect((await ask(["portfolios"], "192.168.1.20:3100")).status).toBe(200);
  expect(
    (
      await ask(["auth", "login"], "192.168.1.20:3100", {
        "content-type": "application/json",
      }, "POST")
    ).status,
  ).toBe(200);
  expect(
    (
      await ask(["auth", "me"], "192.168.1.20:3100", {
        cookie: "quantara_session=real",
      })
    ).status,
  ).toBe(200);
  expect(calls).toHaveLength(6);
});
