import { NextRequest } from "next/server";
export const dynamic = "force-dynamic";
// The API sees every request from this server, so it cannot tell who is really calling.
// Pass on the Host the visitor used, in a header the visitor cannot set, so the API can
// refuse automatic sign-in for anyone not addressing this machine (AUTO_LOGIN).
const CLIENT_HOST = "x-quantara-client-host";
const LOOPBACK_HOST = /^(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$/i;
async function proxy(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  const { path } = await context.params;
  if (path.some((p) => !/^[a-zA-Z0-9._:-]+$/.test(p) || p === "..")) {
    return Response.json({ detail: "Invalid API path" }, { status: 400 });
  }
  const base = process.env.BACKEND_URL || "http://127.0.0.1:8000";
  const host = request.headers.get("host") || "";
  const local = LOOPBACK_HOST.test(host);
  // Defence in depth: a visitor not addressing this machine is never signed in
  // automatically, whatever the API does. With no session cookie there is nothing to
  // check, so refuse without asking the API.
  const sessionCheck =
    request.method === "GET" && path.length === 2 && path[0] === "auth" && path[1] === "me";
  const session = request.cookies.get("quantara_session")?.value;
  if (sessionCheck && !local && (!session || session === "signed-out")) {
    return Response.json({ detail: "Sign in to Quantara" }, { status: 401 });
  }
  const headers = new Headers();
  for (const key of [
    "content-type",
    "cookie",
    "origin",
    "authorization",
    "accept",
  ]) {
    const value = request.headers.get(key);
    if (value) headers.set(key, value);
  }
  headers.delete(CLIENT_HOST); // never trust a copy sent by the browser
  headers.set(CLIENT_HOST, host);
  try {
    const response = await fetch(
      base + "/api/v1/" + path.join("/") + request.nextUrl.search,
      {
        method: request.method,
        headers,
        body: ["GET", "HEAD"].includes(request.method)
          ? undefined
          : await request.arrayBuffer(),
        cache: "no-store",
        signal: request.signal,
      },
    );
    // A session check from a non-local visitor that comes back with a new cookie would be
    // an automatic sign-in. Refuse it.
    if (sessionCheck && !local && response.headers.get("set-cookie")) {
      await response.body?.cancel();
      return Response.json({ detail: "Sign in to Quantara" }, { status: 401 });
    }
    const output = new Headers();
    for (const key of [
      "content-type",
      "set-cookie",
      "content-disposition",
      "cache-control",
    ]) {
      const value = response.headers.get(key);
      if (value) output.set(key, value);
    }
    // Job progress streams: pass each event straight through. no-transform and
    // x-accel-buffering stop compression and proxy buffering from holding events back.
    if (response.headers.get("content-type")?.includes("text/event-stream")) {
      output.set("cache-control", "no-cache, no-transform");
      output.set("x-accel-buffering", "no");
      output.set("connection", "keep-alive");
    }
    return new Response(response.body, {
      status: response.status,
      headers: output,
    });
  } catch {
    // A write (an order approval, say) may have reached the API before the connection
    // dropped, so never suggest simply retrying it.
    const write = ["POST", "PUT", "DELETE", "PATCH"].includes(request.method);
    return Response.json(
      {
        detail: write
          ? "The local research API did not respond; for a write action, check its status before retrying."
          : "The research backend is unavailable. Start the API service and retry.",
      },
      { status: 503 },
    );
  }
}
export { proxy as GET, proxy as POST, proxy as PUT, proxy as DELETE };
