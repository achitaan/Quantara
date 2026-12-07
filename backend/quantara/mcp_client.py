"""A small client for external MCP servers over Streamable HTTP (JSON-RPC 2.0).

Quantara connects to servers the owner configured (article search, web search, arXiv, Exa and
so on) so the assistant can fetch real external articles on demand. The client is stateless: each
operation opens a session (`initialize`, then `notifications/initialized`), runs one request and
returns. Responses may be plain JSON or a Server-Sent Events stream; both are parsed.

Nothing here logs or returns the bearer token, and error messages never contain a URL, because
a server URL may carry a key in its query string.
"""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import ipaddress
import json
import re
import socket
from threading import Lock
from time import monotonic
from urllib.parse import urlparse

import httpx

from . import telemetry

PROTOCOL_VERSION = "2025-06-18"
TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 256 * 1024
MAX_TOOLS = 50
MAX_SOURCES = 8
BLOCKED_HOSTS = {
    "169.254.169.254",
    "metadata.google.internal",
    "metadata",
    "100.100.100.200",  # Alibaba Cloud metadata
    "fd00:ec2::254",  # AWS IPv6 metadata
}
BLOCKED_IPS = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("fd00:ec2::254"),
}
CLIENT_INFO = {"name": "quantara", "version": "1.0"}
# Tests replace this with an httpx.MockTransport; production uses the default transport.
TRANSPORT = None


class McpError(ValueError):
    """A connection, protocol or server error, safe to show to the owner."""


def _is_blocked_ip(address):
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_link_local or address.is_unspecified or address in BLOCKED_IPS


def _check_resolved_host(host):
    """Reject hostnames that resolve to cloud metadata, link-local or unspecified IPs."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return
    for info in infos:
        raw = info[4][0].split("%", 1)[0]
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if _is_blocked_ip(addr):
            raise ValueError("Cloud metadata or link-local addresses cannot be used as an MCP server")


def validate_url(url):
    """Return the URL if it is an http(s) address that is not a cloud metadata endpoint.

    Loopback is allowed on purpose: people run MCP servers on their own machine."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Enter the MCP server URL")
    url = url.strip()
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        parsed.port  # noqa: B018  Raises ValueError for an invalid port.
    except ValueError as exc:
        raise ValueError("The MCP server URL is not valid") from exc
    if parsed.scheme not in ("http", "https") or not host:
        raise ValueError("The MCP server URL must start with http:// or https://")
    if parsed.username or parsed.password:
        raise ValueError("Put credentials in the auth token field, not in the URL")
    if host in BLOCKED_HOSTS:
        raise ValueError("Cloud metadata addresses cannot be used as an MCP server")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        if _is_blocked_ip(address):
            raise ValueError("Cloud metadata or link-local addresses cannot be used as an MCP server")
    else:
        _check_resolved_host(host)
    return url


def _client():
    return httpx.Client(
        timeout=TIMEOUT_SECONDS,
        follow_redirects=False,  # A redirect could point at a blocked host.
        transport=TRANSPORT,
    )


def _read(response, deadline):
    """The body, bounded in size and in total time."""
    body = bytearray()
    for part in response.iter_bytes():
        body += part
        if len(body) > MAX_RESPONSE_BYTES:
            raise McpError("The MCP server response was too large")
        if monotonic() > deadline:
            raise McpError("The MCP server took too long to answer")
    return bytes(body)


def _sse_messages(text):
    """JSON payloads of the events in a text/event-stream body."""
    events, data = [], []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif not line.strip() and data:
            events.append("\n".join(data))
            data = []
    if data:
        events.append("\n".join(data))
    messages = []
    for event in events:
        try:
            messages.append(json.loads(event))
        except ValueError:
            continue
    return messages


class Session:
    """One connection to one server. Use as a context manager or call `open` first."""

    def __init__(self, url, token=None):
        self.url = validate_url(url)
        self.token = token or None
        self.session_id = None
        self.counter = 0

    def headers(self):
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def post(self, payload, expect_id=None):
        """Send one message; return the result of the response with `expect_id`, if one is expected."""
        if TRANSPORT is None:
            try:
                validate_url(self.url)
            except ValueError as exc:
                raise McpError(str(exc)) from exc
        deadline = monotonic() + TIMEOUT_SECONDS
        try:
            with _client() as client:
                with client.stream("POST", self.url, headers=self.headers(), content=json.dumps(payload)) as response:
                    session_id = response.headers.get("mcp-session-id")
                    if session_id and not self.session_id:
                        self.session_id = session_id[:200]
                    if response.status_code in (401, 403):
                        raise McpError("The MCP server refused the credentials (HTTP %d)" % response.status_code)
                    if response.status_code >= 400:
                        raise McpError("The MCP server answered with HTTP %d" % response.status_code)
                    body = _read(response, deadline)
                    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
        except McpError:
            raise
        except httpx.TimeoutException as exc:
            raise McpError("The MCP server did not answer in time") from exc
        except httpx.HTTPError as exc:
            raise McpError("Could not reach the MCP server (%s)" % type(exc).__name__) from exc
        if expect_id is None:
            return None
        text = body.decode("utf-8", errors="replace")
        if kind == "text/event-stream":
            messages = _sse_messages(text)
        else:
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                raise McpError("The MCP server did not return JSON") from exc
            messages = parsed if isinstance(parsed, list) else [parsed]
        for message in messages:
            if isinstance(message, dict) and message.get("id") == expect_id and ("result" in message or "error" in message):
                if "error" in message:
                    error = message["error"] if isinstance(message["error"], dict) else {}
                    raise McpError("MCP error: " + str(error.get("message", "request failed"))[:200])
                result = message.get("result")
                return result if isinstance(result, dict) else {}
        raise McpError("The MCP server did not answer the request")

    def request(self, method, params=None):
        self.counter += 1
        payload = {"jsonrpc": "2.0", "id": self.counter, "method": method}
        if params is not None:
            payload["params"] = params
        return self.post(payload, self.counter)

    def open(self):
        self.request(
            "initialize",
            {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
        )
        try:
            self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except McpError:
            pass  # Some servers answer notifications oddly; the session still works.
        return self

    def __enter__(self):
        return self.open()

    def __exit__(self, *_):
        return False

    def list_tools(self):
        tools, cursor = [], None
        for _ in range(5):
            result = self.request("tools/list", {"cursor": cursor} if cursor else {})
            for tool in result.get("tools", []) if isinstance(result.get("tools"), list) else []:
                if isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"]:
                    schema = tool.get("inputSchema")
                    tools.append(
                        {
                            "name": tool["name"][:128],
                            "description": str(tool.get("description") or tool.get("title") or "")[:500],
                            "inputSchema": schema if isinstance(schema, dict) else {"type": "object", "properties": {}},
                        }
                    )
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or len(tools) >= MAX_TOOLS:
                break
        return tools[:MAX_TOOLS]

    def call_tool(self, name, arguments):
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        texts, data = [], []
        content = result.get("content")
        for item in content if isinstance(content, list) else []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                texts.append(item["text"])
            elif item.get("type") == "resource" and isinstance(item.get("resource"), dict):
                resource = item["resource"]
                texts.append(str(resource.get("text") or resource.get("uri") or ""))
            elif item.get("type") == "resource_link":
                texts.append(" ".join(str(item.get(k)) for k in ("name", "uri", "description") if item.get(k)))
        for text in texts:
            try:
                data.append(json.loads(text))
            except ValueError:
                pass
        if result.get("structuredContent") is not None:
            data.append(result["structuredContent"])
        return {"text": "\n".join(texts), "data": data, "is_error": bool(result.get("isError"))}


def discover(url, token=None):
    """`initialize` then `tools/list`: what a server offers."""
    with Session(url, token) as session:
        return session.list_tools()


MCP_CACHE_MAX = 256
DEFAULT_CACHE_TTL_S = 60.0
# (scope, url, tool, canonical arguments) -> (expires at, result). Insertion order is age order.
_cache = OrderedDict()
_cache_lock = Lock()


def clear_cache():
    with _cache_lock:
        _cache.clear()


def cache_size():
    with _cache_lock:
        return len(_cache)


def _cache_key(scope, url, name, arguments, token=None):
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    # A credential can change what a server returns; only its hash enters the key.
    credential = hashlib.sha256(token.encode()).hexdigest()[:16] if token else ""
    return (str(scope), str(url), str(name), canonical, credential)


def _cache_get(key):
    with _cache_lock:
        hit = _cache.get(key)
        if hit is None:
            return None
        if hit[0] <= monotonic():
            del _cache[key]
            return None
        return copy.deepcopy(hit[1])


def _cache_put(key, result, ttl):
    stamp = monotonic()
    with _cache_lock:
        for stale in [k for k, (expires, _) in _cache.items() if expires <= stamp]:
            del _cache[stale]
        _cache.pop(key, None)
        _cache[key] = (stamp + ttl, copy.deepcopy(result))
        while len(_cache) > MCP_CACHE_MAX:
            _cache.popitem(last=False)


def call_tool(url, token, name, arguments, cache_ttl_s: float = 0.0, cache_scope: str = ""):
    """Run one tool on a server. Returns {"text", "data", "is_error"}.

    With `cache_ttl_s > 0` and a non-empty `cache_scope` (the owner), a successful result is
    reused for that long for the same scope, server, tool and arguments. Errors, timeouts and
    results flagged `is_error` are never cached, and one scope never sees another's entries.
    Only a result fetched through a validated session (DNS checks included) is ever cached."""
    cacheable = cache_ttl_s > 0 and bool(cache_scope)
    key = _cache_key(cache_scope, str(url).strip(), name, arguments, token) if cacheable else None
    if key is not None:
        hit = _cache_get(key)
        if hit is not None:
            return hit
    with Session(url, token) as session:
        result = session.call_tool(name, arguments)
    if key is not None and not result.get("is_error"):
        _cache_put(key, result, float(cache_ttl_s))
    return result


def call_tools_parallel(
    calls: list[dict],
    *,
    max_workers: int = 4,
    cache_ttl_s: float = DEFAULT_CACHE_TTL_S,
    cache_scope: str = "",
) -> list[dict]:
    """Run several tool calls at once; results come back in the order of `calls`.

    Each call is {"server": {"url", "auth_token" or "token"}, "name", "arguments"}. Each result
    is {"ok": True, "result": {...}} or {"ok": False, "error": "..."}: one failing or slow
    server never raises into, or cancels, its siblings."""
    if not calls:
        return []

    def run(call):
        try:
            server = call.get("server") or {}
            url = server.get("url") or call.get("url")
            token = server.get("auth_token") or server.get("token") or call.get("token")
            name = str(call.get("name") or "")
            arguments = call.get("arguments") or {}
            if not name:
                raise McpError("The MCP tool name is missing")
            with telemetry.span_timer("mcp", name[:128]):
                result = call_tool(url, token, name, arguments, cache_ttl_s=cache_ttl_s, cache_scope=cache_scope)
            return {"ok": True, "result": result}
        except Exception as exc:  # One sibling's failure is reported, never propagated.
            return {"ok": False, "error": str(exc)[:300] or type(exc).__name__}

    workers = min(max(1, int(max_workers)), max(1, len(calls)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(run, calls))


URL_PATTERN = re.compile(r"https?://[^\s<>\"')\]}]+", re.I)
MARKDOWN_LINK = re.compile(r"\[([^\]\n]{1,300})\]\((https?://[^\s)]+)\)")
TITLE_FIELDS = ("title", "name", "headline")
LINK_FIELDS = ("url", "link", "href", "pdf_url", "id")
SNIPPET_FIELDS = ("snippet", "summary", "abstract", "description", "highlight", "text", "content")


def source_id(url):
    return hashlib.sha256(url.encode()).hexdigest()[:12]


def _text(value, limit):
    if isinstance(value, list):
        value = " ".join(str(v) for v in value[:3])
    if not isinstance(value, str):
        return ""
    value = re.sub(r"[\x00-\x1f\x7f]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _clean_url(url):
    if not isinstance(url, str):
        return None
    url = url.strip().rstrip(".,;:")
    if len(url) > 2000:
        return None
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
    except ValueError:
        return None
    return url


def _walk(value, found, depth=0):
    if depth > 6 or len(found) >= 40:
        return
    if isinstance(value, list):
        for item in value[:50]:
            _walk(item, found, depth + 1)
    elif isinstance(value, dict):
        url = next((u for u in (_clean_url(value.get(k)) for k in LINK_FIELDS) if u), None)
        if url:
            title = next((t for t in (_text(value.get(k), 200) for k in TITLE_FIELDS) if t), "")
            snippet = next((s for s in (_text(value.get(k), 300) for k in SNIPPET_FIELDS) if s), "")
            found.append((url, title, snippet))
        for item in value.values():
            if isinstance(item, (dict, list)):
                _walk(item, found, depth + 1)


def extract_sources(result, server, tool, limit=MAX_SOURCES):
    """Up to `limit` unique external sources from a tool result.

    Reads JSON objects with url/title/snippet style fields, markdown links and bare links in
    text (a nearby "Title:" line names a bare link). Each is {id, title, url, snippet, server,
    tool}; `id` is a stable hash of the URL, cited in answers as [web:<id>]."""
    found = []
    for value in result.get("data", []):
        _walk(value, found)
    text = result.get("text", "")
    for title, url in MARKDOWN_LINK.findall(text):
        if _clean_url(url):
            found.append((_clean_url(url), _text(title, 200), ""))
    for match in URL_PATTERN.finditer(text):
        url = _clean_url(match.group())
        if not url:
            continue
        before = text[max(0, match.start() - 300) : match.start()]
        titles = re.findall(r"(?im)^\s*(?:title|headline)\s*:\s*(.+)$", before)
        after = text[match.end() : match.end() + 400]
        snippets = re.findall(r"(?im)^\s*(?:text|snippet|summary|highlights?)\s*:\s*(.+)$", after)
        found.append((url, _text(titles[-1], 200) if titles else "", _text(snippets[0], 300) if snippets else ""))
    merged = {}
    for url, title, snippet in found:
        entry = merged.setdefault(url.rstrip("/").lower(), {"url": url, "title": "", "snippet": ""})
        entry["title"] = entry["title"] or title  # A later copy fills what the first lacked.
        entry["snippet"] = entry["snippet"] or snippet
    sources = []
    for entry in list(merged.values())[:limit]:
        host = (urlparse(entry["url"]).hostname or "").removeprefix("www.")
        sources.append(
            {
                "id": source_id(entry["url"]),
                "title": entry["title"] or host,
                "url": entry["url"],
                "snippet": entry["snippet"],
                "server": server,
                "tool": tool,
            }
        )
    return sources
