"""On-demand document search, no blanket citation fallback, and the MCP connector."""

from dataclasses import replace
from types import SimpleNamespace
import json
import os

from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from quantara import mcp_client, retrieval
from quantara.api import create_app
from quantara.config import Settings
from quantara.db import Store
from quantara.llm import LocalAgent
from quantara.retrieval import Retrieval
from quantara.schemas import Chat

OWNER = "team"
DONE = {"done_reason": "stop", "eval_count": 5, "eval_duration": 1_000_000}
APPROVED = {"message": {"role": "assistant", "content": '{"approved": true, "issue": ""}'}, "done_reason": "stop"}


# ---------------------------------------------------------------- fakes


def say(text):
    return [{"message": {"role": "assistant", "content": text}, "done": True, **DONE}]


def call(*calls):
    """One model reply that calls tools: call(("name", {arguments}), ...)."""
    return [
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls],
            },
            "done": True,
            **DONE,
        }
    ]


class Ollama:
    """A fake Ollama: `streams` answer the main model, `posts` answer the specialists, in order."""

    def __init__(self, monkeypatch, streams=(), posts=()):
        self.requests, self.streams, self.posts = [], list(streams), list(posts)
        monkeypatch.setattr(httpx, "stream", self.stream)
        monkeypatch.setattr(httpx, "post", self.post)

    def stream(self, method, url, **kwargs):
        self.requests.append(kwargs["json"])
        lines = self.streams.pop(0)

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def raise_for_status(self):
                pass

            def iter_lines(self):
                for chunk in lines:
                    yield json.dumps(chunk)

        return Response()

    def post(self, url, **kwargs):
        self.requests.append(kwargs["json"])
        body = self.posts.pop(0)

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return body

        return Response()

    def tools(self, index=0):
        return [t["function"]["name"] for t in self.requests[index]["tools"]]


def agent(tmp_path, store=None, run_tool=None):
    store = store or Store("sqlite://")
    settings = replace(Settings(), runtime=tmp_path, llm_think=False)
    return LocalAgent(settings, store, Retrieval(tmp_path, "test"), run_tool or (lambda *_: {}))


def add_document(store, text="Monthly rent is CAD 100.", page=4, owner=OWNER, name="Rent note"):
    return store.create("document", owner, {"name": name, "text": text, "page": page})


ARTICLE_TOOLS = [
    {
        "name": "search_articles",
        "description": "Search news and research articles.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "description": "What to find"}}, "required": ["query"]},
    }
]


class FakeMcp:
    """An MCP server behind httpx.MockTransport. `style` is "json" or "sse"."""

    def __init__(self, monkeypatch, style="json", tools=None, result=None):
        self.style, self.seen, self.fail = style, [], None
        self.tools = tools if tools is not None else ARTICLE_TOOLS
        self.result = result or {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "results": [
                                {"title": "Rates hold steady", "url": "https://news.example.com/rates", "snippet": "Central bank holds."},
                                {"title": "Yield curve explained", "url": "https://example.org/yield", "text": "Why curves invert."},
                            ]
                        }
                    ),
                }
            ]
        }
        monkeypatch.setattr(mcp_client, "TRANSPORT", httpx.MockTransport(self.handle))

    def reply(self, request, payload, status=200, headers=None):
        headers = dict(headers or {})
        if self.style == "sse":
            note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "working"}}
            body = f"event: message\ndata: {json.dumps(note)}\n\nevent: message\ndata: {json.dumps(payload)}\n\n"
            return httpx.Response(status, content=body, headers={**headers, "content-type": "text/event-stream"})
        return httpx.Response(status, json=payload, headers=headers)

    def handle(self, request):
        if self.fail is not None:
            if isinstance(self.fail, Exception):
                raise self.fail
            return httpx.Response(self.fail, text="no")
        message = json.loads(request.content)
        self.seen.append((message.get("method"), dict(request.headers), message))
        method, ident = message.get("method"), message.get("id")
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result = {"protocolVersion": mcp_client.PROTOCOL_VERSION, "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
            return self.reply(request, {"jsonrpc": "2.0", "id": ident, "result": result}, headers={"Mcp-Session-Id": "session-1"})
        if method == "tools/list":
            return self.reply(request, {"jsonrpc": "2.0", "id": ident, "result": {"tools": self.tools}})
        if method == "tools/call":
            return self.reply(request, {"jsonrpc": "2.0", "id": ident, "result": self.result})
        return self.reply(request, {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "nope"}})


def connect(store, owner=OWNER, name="Articles", url="https://mcp.example.com/mcp", token=None, tools=None):
    """An MCP server record that was already tested, as the agent will find it."""
    discovered = tools if tools is not None else ARTICLE_TOOLS
    return store.create(
        "mcp_server",
        owner,
        {"name": name, "url": url, "enabled": True, "auth_token": token, "status": "connected", "tools": discovered, "last_checked_at": None, "last_error": None},
    )


# ---------------------------------------------------------------- on-demand document search


def test_search_documents_is_offered_only_with_rag_and_documents(tmp_path, monkeypatch):
    # No documents: not offered, even with RAG on.
    fake = Ollama(monkeypatch, [say("Four.")])
    agent(tmp_path).chat(OWNER, Chat(message="What is 2+2?"))
    assert "search_documents" not in fake.tools() and "analyze_risk" in fake.tools()

    # Documents but RAG switched off.
    instance = agent(tmp_path)
    add_document(instance.store)
    fake = Ollama(monkeypatch, [say("Four.")])
    result = instance.chat(OWNER, Chat(message="What is 2+2?", use_rag=False))
    assert "search_documents" not in fake.tools() and result["retrieval_mode"] == "disabled"

    # Documents and RAG on: offered, with the documented schema.
    fake = Ollama(monkeypatch, [say("Four.")])
    result = instance.chat(OWNER, Chat(message="What is 2+2?"))
    assert "search_documents" in fake.tools() and result["retrieval_mode"] == "tool_on_demand"
    schema = next(t for t in fake.requests[0]["tools"] if t["function"]["name"] == "search_documents")["function"]["parameters"]
    assert schema["required"] == ["query"] and schema["properties"]["limit"]["default"] == 4

    # Nothing to search: the mode says so.
    fake = Ollama(monkeypatch, [say("Four.")])
    assert agent(tmp_path).chat(OWNER, Chat(message="What is 2+2?"))["retrieval_mode"] == "empty"


def test_general_question_does_not_prefetch_or_inject_document_chunks(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    add_document(instance.store, "sensitive-marker quarterly rent schedule " * 20)

    def forbidden(*_, **__):
        raise AssertionError("documents must not be searched unless the model asks")

    monkeypatch.setattr(instance.retrieval, "search", forbidden)
    monkeypatch.setattr(instance.retrieval, "lexical", forbidden)
    fake = Ollama(monkeypatch, [say("Paris is the capital of France.")])
    result = instance.chat(OWNER, Chat(message="What is the capital of France?"))
    assert "sensitive-marker" not in json.dumps(fake.requests)
    assert result["sources"] == [] and result["warning"] is None
    assert result["content"] == "Paris is the capital of France."


def test_search_documents_returns_passages_and_allows_citing_them(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    rent = add_document(instance.store)
    add_document(instance.store, "Quarterly weather balloon launches.", page=2, name="Weather")
    fake = Ollama(
        monkeypatch,
        [call(("search_documents", {"query": "monthly rent", "limit": 3})), say("Rent is CAD 100 [doc:D1:p4]. Invented [doc:D9:p1].")],
    )
    result = instance.chat(OWNER, Chat(message="What does my note say about rent?"))
    tool_message = json.loads(fake.requests[1]["messages"][-1]["content"])
    assert [p["citation"] for p in tool_message["passages"]] == ["doc:D1:p4"]
    assert tool_message["passages"][0]["document"] == "Rent note"
    assert "[doc:" + rent["id"] + ":p4]" in result["content"]
    assert "[doc:D9:p1]" not in result["content"] and "[unverified citation removed]" in result["content"]
    assert [s["document_id"] for s in result["sources"]] == [rent["id"]]
    assert result["retrieval_mode"] == "lexical"
    assert result["tools"][0] == {"name": "search_documents", "arguments": {"query": "monthly rent", "limit": 3}, "source_count": 1}


def test_repeated_searches_deduplicate_sources_and_reuse_tokens(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    rent = add_document(instance.store)
    fake = Ollama(
        monkeypatch,
        [
            call(("search_documents", {"query": "rent"}), ("search_documents", {"query": "monthly"})),
            say("Rent is CAD 100 [doc:D1:p4]."),
        ],
    )
    result = instance.chat(OWNER, Chat(message="Look in my notes for rent"))
    tokens = [json.loads(m["content"])["passages"][0]["citation"] for m in fake.requests[1]["messages"] if m["role"] == "tool"]
    assert tokens == ["doc:D1:p4", "doc:D1:p4"]
    assert [s["document_id"] for s in result["sources"]] == [rent["id"]]
    assert "[doc:" + rent["id"] + ":p4]" in result["content"] and result["warning"] is None


def test_search_with_no_match_tells_the_model_and_cannot_be_cited(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    add_document(instance.store)
    fake = Ollama(monkeypatch, [call(("search_documents", {"query": "zebra"})), say("Your notes do not cover that [doc:D1:p4].")])
    result = instance.chat(OWNER, Chat(message="Do my notes mention zebras?"))
    assert json.loads(fake.requests[1]["messages"][-1]["content"])["passages"] == []
    assert "[unverified citation removed]" in result["content"] and result["sources"] == []


def test_search_documents_arguments_are_validated(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    add_document(instance.store)
    fake = Ollama(monkeypatch, [call(("search_documents", {"query": "", "limit": 99})), say("I could not search.")])
    result = instance.chat(OWNER, Chat(message="Search my notes"))
    assert "error" in json.loads(fake.requests[1]["messages"][-1]["content"])
    assert result["tools"][0]["error"] and result["mode"] == "explanation"


def test_search_documents_refused_when_rag_is_off(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    add_document(instance.store)
    fake = Ollama(monkeypatch, [call(("search_documents", {"query": "rent"})), say("No documents used.")])
    result = instance.chat(OWNER, Chat(message="Rent?", use_rag=False))
    assert "error" in json.loads(fake.requests[1]["messages"][-1]["content"]) and result["sources"] == []


def test_embedding_search_drops_chunks_below_min_score(tmp_path, monkeypatch):
    texts = {"cats purr": [1.0, 0.0], "rent is due": [0.6, 0.8], "weather balloons": [0.0, 1.0], "pets": [1.0, 0.0]}

    class Encoder:
        def __getitem__(self, _):
            return SimpleNamespace(auto_model=SimpleNamespace(config=SimpleNamespace(_commit_hash="rev")))

        def encode(self, items, normalize_embeddings=True):
            return np.array([texts[t] for t in items], dtype=np.float32)

    monkeypatch.setattr(retrieval, "make_encoder", lambda model: Encoder())
    docs = [
        {"id": "a", "name": "Cats", "page": 1, "text": "cats purr"},
        {"id": "b", "name": "Rent", "page": 1, "text": "rent is due"},
        {"id": "c", "name": "Weather", "page": 1, "text": "weather balloons"},
    ]
    index = Retrieval(tmp_path, "model")
    index.rebuild(OWNER, docs)
    found = index.search(OWNER, docs, "pets")
    assert [s["document_id"] for s in found["sources"]] == ["a", "b"]  # The orthogonal chunk is dropped.
    assert [s["document_id"] for s in index.search(OWNER, docs, "pets", min_score=0.7)["sources"]] == ["a"]
    assert index.search(OWNER, docs, "pets", min_score=1.1)["sources"] == []
    assert len(index.search(OWNER, docs, "pets", min_score=-1)["sources"]) == 3


# ---------------------------------------------------------------- no blanket citation fallback


def test_digits_without_tool_or_document_citations_add_no_record_dump(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    # Saved records exist, so the old fallback would have listed them.
    instance.store.create("portfolio", OWNER, {"name": "Main", "cash": 1, "currency": "USD", "transactions": []})
    Ollama(monkeypatch, [say("A year has 12 months and 365 days.")])
    result = instance.chat(OWNER, Chat(message="How many months are in a year?"))
    assert result["content"] == "A year has 12 months and 365 days."
    assert "Available records for verification" not in result["content"]
    assert result["citation_validation"]["attached"] == []


def test_a_calculation_tool_still_attaches_its_report_citation(tmp_path, monkeypatch):
    ran = []
    instance = agent(tmp_path, run_tool=lambda name, args, owner: ran.append(name) or {"historical_var": 0.02})
    arguments = {"dataset_id": "d", "weights": {"AAPL": 1}}
    Ollama(monkeypatch, [call(("analyze_risk", arguments)), say("The daily VaR is 2%.")])
    result = instance.chat(OWNER, Chat(message="Analyze risk"))
    report_id = result["tools"][0]["report_id"]
    assert ran == ["analyze_risk"]
    assert result["content"].endswith("Calculated sources: [report:" + report_id + "]")
    assert result["citation_validation"]["attached"] == ["report:" + report_id]
    assert "Available records for verification" not in result["content"]


# ---------------------------------------------------------------- reviewer and researcher


def companion(message, turn="turn-00001"):
    return Chat(message=message, turn_id=turn)


def test_reviewer_is_skipped_for_a_general_answer_without_evidence(tmp_path, monkeypatch):
    fake = Ollama(monkeypatch, [say("The sky looks blue because air scatters short wavelengths more.")])
    # "research" makes it a complex task, yet there is nothing retrieved or calculated to check.
    result = agent(tmp_path).chat(OWNER, companion("Research why the sky is blue"))
    assert [s["role"] for s in result["steps"]] == ["Lead", "Analyst"]
    assert len(fake.requests) == 1 and result["warning"] is None  # One model request: no researcher, no reviewer.


def test_reviewer_runs_when_the_answer_used_retrieved_documents(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    add_document(instance.store)
    fake = Ollama(
        monkeypatch,
        [call(("search_documents", {"query": "rent"})), say("Rent is CAD 100 [doc:D1:p4].")],
        [{"message": {"role": "assistant", "content": "monthly rent"}, "done_reason": "stop"}, APPROVED],
    )
    result = instance.chat(OWNER, companion("Research the rent document"))
    assert [s["role"] for s in result["steps"]] == ["Lead", "Researcher", "Analyst", "Reviewer"]
    assert result["warning"] is None and "[doc:" in result["content"]
    assert "Suggested search_documents query: monthly rent" in fake.requests[1]["messages"][0]["content"]


def test_reviewer_runs_for_external_web_sources(tmp_path, monkeypatch):
    FakeMcp(monkeypatch)
    instance = agent(tmp_path)
    server = connect(instance.store)
    name = "mcp__" + server["id"].replace("-", "")[:8] + "__search_articles"
    Ollama(
        monkeypatch,
        [call((name, {"query": "rates"})), say("Rates held [web:W1].")],
        [APPROVED],
    )
    result = instance.chat(OWNER, companion("Analyze what the news says about rates"))
    assert [s["role"] for s in result["steps"]] == ["Lead", "Analyst", "Reviewer"]
    assert result["web_sources"][0]["url"] == "https://news.example.com/rates"


# ---------------------------------------------------------------- MCP client


def test_mcp_discovery_over_json_and_sse_and_the_session_handshake(monkeypatch):
    for style in ("json", "sse"):
        server = FakeMcp(monkeypatch, style=style)
        tools = mcp_client.discover("http://127.0.0.1:9000/mcp", "s3cret")
        assert [t["name"] for t in tools] == ["search_articles"]
        assert tools[0]["inputSchema"]["required"] == ["query"]
        methods = [m for m, *_ in server.seen]
        assert methods == ["initialize", "notifications/initialized", "tools/list"]
        initialize = server.seen[0][2]["params"]
        assert initialize["protocolVersion"] == mcp_client.PROTOCOL_VERSION and initialize["clientInfo"]["name"] == "quantara"
        assert server.seen[0][1]["authorization"] == "Bearer s3cret"
        assert "mcp-session-id" not in server.seen[0][1]
        assert server.seen[2][1]["mcp-session-id"] == "session-1"  # Captured from initialize.


def test_mcp_call_tool_parses_text_resources_and_errors(monkeypatch):
    server = FakeMcp(
        monkeypatch,
        style="sse",
        result={
            "content": [
                {"type": "text", "text": "Title: Quarterly outlook\nURL: https://example.com/outlook\nText: Growth slows."},
                {"type": "resource", "resource": {"uri": "file:///x", "text": "inline resource"}},
            ],
            "isError": False,
        },
    )
    result = mcp_client.call_tool("https://mcp.example.com/", None, "search_articles", {"query": "x"})
    assert "inline resource" in result["text"] and result["is_error"] is False
    call_message = server.seen[-1][2]
    assert call_message["method"] == "tools/call" and call_message["params"] == {"name": "search_articles", "arguments": {"query": "x"}}
    assert "authorization" not in server.seen[0][1]
    server.result = {"content": [{"type": "text", "text": "boom"}], "isError": True}
    assert mcp_client.call_tool("https://mcp.example.com/", None, "t", {})["is_error"] is True


def test_mcp_errors_are_bounded_and_never_leak_the_url_or_token(monkeypatch):
    server = FakeMcp(monkeypatch)
    url = "https://mcp.example.com/mcp?key=URL-SECRET"
    for failure in (httpx.ConnectError("connection refused to URL-SECRET"), httpx.ReadTimeout("slow"), 401, 500):
        server.fail = failure
        with pytest.raises(mcp_client.McpError) as raised:
            mcp_client.discover(url, "TOKEN-SECRET")
        assert "URL-SECRET" not in str(raised.value) and "TOKEN-SECRET" not in str(raised.value)
    server.fail = None
    monkeypatch.setattr(mcp_client, "MAX_RESPONSE_BYTES", 200)
    with pytest.raises(mcp_client.McpError, match="too large"):
        server.tools = [{"name": "x" * 10, "description": "d" * 400, "inputSchema": {}}]
        mcp_client.discover(url)


def test_mcp_json_rpc_error_is_reported(monkeypatch):
    server = FakeMcp(monkeypatch)
    with pytest.raises(mcp_client.McpError, match="nope"):
        mcp_client.Session("https://mcp.example.com/").open().request("resources/list")
    assert server.seen[-1][0] == "resources/list"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/mcp",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://169.254.169.254/latest/meta-data",
        "http://[::ffff:169.254.169.254]/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://[fe80::1]/mcp",
        "https://user:pass@example.com/mcp",
        "https:///nohost",
        "",
    ],
)
def test_mcp_urls_are_restricted(url):
    with pytest.raises(ValueError):
        mcp_client.validate_url(url)


def test_mcp_hostname_resolving_to_blocked_ip_is_refused(monkeypatch):
    import socket

    def fake_getaddrinfo(host, *_args, **_kwargs):
        if host == "rebind.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))]
        if host == "ali.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.100.100.200", 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="Cloud metadata or link-local"):
        mcp_client.validate_url("https://rebind.example/mcp")
    with pytest.raises(ValueError, match="Cloud metadata or link-local"):
        mcp_client.validate_url("https://ali.example/mcp")
    assert mcp_client.validate_url("https://safe.example/mcp") == "https://safe.example/mcp"


def test_mcp_loopback_urls_are_allowed():
    for url in ("http://127.0.0.1:8123/mcp", "http://localhost:3000/mcp", "https://mcp.example.com/mcp"):
        assert mcp_client.validate_url(url) == url


def test_extract_sources_from_json_markdown_and_text():
    result = {
        "data": [
            {"results": [{"title": "A", "url": "https://a.example/1", "snippet": "first"}, {"name": "B", "link": "https://b.example/2", "summary": "second"}]},
            {"nested": {"deep": [{"title": "Skip", "url": "javascript:alert(1)"}, {"title": "File", "url": "file:///etc/passwd"}]}},
        ],
        "text": "See [Markdown title](https://c.example/3) and https://a.example/1/.\n"
        "Title: Plain block\nURL: https://d.example/4\nText: body of d\n",
    }
    sources = mcp_client.extract_sources(result, "Srv", "tool")
    assert [s["url"] for s in sources] == ["https://a.example/1", "https://b.example/2", "https://c.example/3", "https://d.example/4"]
    assert sources[0]["title"] == "A" and sources[0]["snippet"] == "first" and sources[1]["title"] == "B"
    assert sources[2]["title"] == "Markdown title" and sources[3]["title"] == "Plain block" and sources[3]["snippet"] == "body of d"
    assert all(s["server"] == "Srv" and s["tool"] == "tool" and len(s["id"]) == 12 for s in sources)
    assert len({s["id"] for s in sources}) == 4
    many = {"text": " ".join(f"https://site{i}.example/p" for i in range(20))}
    assert len(mcp_client.extract_sources(many, "s", "t")) == mcp_client.MAX_SOURCES


# ---------------------------------------------------------------- MCP routes


@pytest.fixture
def workspace(tmp_path):
    config = replace(Settings(), runtime=tmp_path, database_url="sqlite:///" + str(tmp_path / "mcp.db"))
    with TestClient(create_app(config)) as client:
        client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}).raise_for_status()
        yield client, client.app.state.store


def second_client(client, store):
    password = "other-" + os.environ["TEAM_PASSWORD"]
    store.team_user("other", password)
    other = TestClient(client.app)
    other.post("/api/v1/auth/login", json={"username": "other", "password": password}).raise_for_status()
    return other


BASE = "/api/v1/companion/mcp"


def test_mcp_crud_never_returns_the_token(workspace):
    client, store = workspace
    assert client.get(BASE).json() == []
    created = client.post(BASE, json={"name": " Exa ", "url": "https://mcp.exa.ai/mcp", "auth_token": "TOKEN-SECRET"})
    assert created.status_code == 200
    view = created.json()
    assert view == {
        "id": view["id"],
        "name": "Exa",
        "url": "https://mcp.exa.ai/mcp",
        "enabled": True,
        "has_auth": True,
        "status": "untested",
        "tools": [],
        "last_checked_at": None,
        "last_error": None,
    }
    identifier = view["id"]
    assert store.get("mcp_server", identifier, "demo")["auth_token"] == "TOKEN-SECRET"

    # Omitted token is kept; other fields change.
    updated = client.put(f"{BASE}/{identifier}", json={"name": "Exa search", "enabled": False})
    assert updated.json()["name"] == "Exa search" and updated.json()["enabled"] is False and updated.json()["has_auth"] is True
    assert store.get("mcp_server", identifier, "demo")["auth_token"] == "TOKEN-SECRET"
    # A new token replaces it; "" clears it.
    assert client.put(f"{BASE}/{identifier}", json={"auth_token": "NEW-SECRET"}).json()["has_auth"] is True
    assert store.get("mcp_server", identifier, "demo")["auth_token"] == "NEW-SECRET"
    assert client.put(f"{BASE}/{identifier}", json={"auth_token": ""}).json()["has_auth"] is False
    assert store.get("mcp_server", identifier, "demo")["auth_token"] is None

    listed = client.get(BASE)
    assert [s["id"] for s in listed.json()] == [identifier]
    assert "SECRET" not in listed.text and "auth_token" not in listed.text

    assert client.delete(f"{BASE}/{identifier}").json() == {"removed": True}
    assert client.get(BASE).json() == [] and client.delete(f"{BASE}/{identifier}").status_code == 404


def test_mcp_routes_validate_input(workspace):
    client, _ = workspace
    for body in (
        {"name": "x", "url": "ftp://example.com"},
        {"name": "x", "url": "http://169.254.169.254/"},
        {"name": "  ", "url": "https://example.com"},
        {"name": "x", "url": "https://example.com", "surprise": 1},
        {"url": "https://example.com"},
    ):
        assert client.post(BASE, json=body).status_code == 422, body
    created = client.post(BASE, json={"name": "ok", "url": "http://127.0.0.1:8123/mcp"}).json()
    assert client.put(f"{BASE}/{created['id']}", json={"url": "http://metadata.google.internal/"}).status_code == 422
    assert client.get(BASE).json()[0]["url"] == "http://127.0.0.1:8123/mcp"
    assert client.get(BASE).json()[0]["has_auth"] is False
    for i in range(9):
        assert client.post(BASE, json={"name": f"s{i}", "url": f"https://e{i}.example.com"}).status_code == 200
    assert client.post(BASE, json={"name": "one too many", "url": "https://x.example.com"}).status_code == 422


def test_mcp_servers_are_isolated_between_accounts(workspace):
    client, store = workspace
    other = second_client(client, store)
    mine = client.post(BASE, json={"name": "Mine", "url": "https://mine.example.com", "auth_token": "A"}).json()
    theirs = other.post(BASE, json={"name": "Theirs", "url": "https://theirs.example.com", "auth_token": "B"}).json()
    assert [s["name"] for s in client.get(BASE).json()] == ["Mine"]
    assert [s["name"] for s in other.get(BASE).json()] == ["Theirs"]
    for method, path, body in (
        ("put", f"{BASE}/{theirs['id']}", {"name": "stolen"}),
        ("delete", f"{BASE}/{theirs['id']}", None),
        ("post", f"{BASE}/{theirs['id']}/test", None),
    ):
        assert getattr(client, method)(path, **({"json": body} if body else {})).status_code == 404
    assert store.get("mcp_server", theirs["id"], "other")["name"] == "Theirs"
    assert other.delete(f"{BASE}/{mine['id']}").status_code == 404
    # An agent for one account never sees the other's servers.
    assert [s["id"] for s in store.list("mcp_server", "demo")] == [mine["id"]]


def test_mcp_routes_require_a_session(workspace):
    client, _ = workspace
    anonymous = TestClient(client.app)
    assert anonymous.get(BASE).status_code == 401
    assert anonymous.post(BASE, json={"name": "x", "url": "https://example.com"}).status_code == 401


@pytest.mark.parametrize("style", ["json", "sse"])
def test_mcp_test_route_discovers_tools(workspace, monkeypatch, style):
    client, store = workspace
    server = FakeMcp(monkeypatch, style=style)
    created = client.post(BASE, json={"name": "Articles", "url": "https://mcp.example.com/mcp", "auth_token": "TOKEN-SECRET"}).json()
    response = client.post(f"{BASE}/{created['id']}/test")
    assert response.status_code == 200 and "SECRET" not in response.text
    view = response.json()
    assert view["status"] == "connected" and view["last_error"] is None and view["last_checked_at"]
    assert view["tools"] == [{"name": "search_articles", "description": "Search news and research articles."}]
    assert "inputSchema" not in response.text
    assert store.get("mcp_server", created["id"], "demo")["tools"][0]["inputSchema"]["required"] == ["query"]
    assert server.seen[0][1]["authorization"] == "Bearer TOKEN-SECRET"
    assert client.get(BASE).json()[0]["status"] == "connected"


def test_mcp_test_route_handles_connection_errors_and_recovers(workspace, monkeypatch):
    client, store = workspace
    server = FakeMcp(monkeypatch)
    created = client.post(BASE, json={"name": "Flaky", "url": "https://mcp.example.com/mcp?key=URL-SECRET", "auth_token": "TOKEN-SECRET"}).json()
    assert client.post(f"{BASE}/{created['id']}/test").json()["status"] == "connected"
    for failure in (httpx.ConnectError("refused URL-SECRET"), httpx.ReadTimeout("slow"), 401, 503):
        server.fail = failure
        response = client.post(f"{BASE}/{created['id']}/test")
        assert response.status_code == 200
        view = response.json()
        assert view["status"] == "error" and view["tools"] == [] and view["last_error"]
        assert "TOKEN-SECRET" not in response.text and "URL-SECRET" not in view["last_error"]
    server.fail = None
    assert client.post(f"{BASE}/{created['id']}/test").json()["status"] == "connected"
    # Changing the address needs a new test.
    changed = client.put(f"{BASE}/{created['id']}", json={"url": "https://other.example.com/mcp"}).json()
    assert changed["status"] == "untested" and changed["tools"] == []


# ---------------------------------------------------------------- MCP tools in the agent


def test_mcp_tool_call_returns_web_sources_and_validated_citations(tmp_path, monkeypatch):
    server = FakeMcp(monkeypatch)
    instance = agent(tmp_path)
    mine = connect(instance.store, token="TOKEN-SECRET")
    # Another account's server is never offered.
    connect(instance.store, owner="other", name="Theirs")
    name = "mcp__" + mine["id"].replace("-", "")[:8] + "__search_articles"
    fake = Ollama(
        monkeypatch,
        [
            call((name, {"query": "central bank rates"})),
            say("Rates held steady [web:W1]; curves are explained at [web:W2]. Fake [web:W9] and [web:deadbeef0000]."),
        ],
    )
    result = instance.chat(OWNER, Chat(message="Find recent articles about central bank rates"))
    assert name in fake.tools(0) and fake.tools(0).count(name) == 1
    assert not any(t.startswith("mcp__") and t != name for t in fake.tools(0))
    offered = next(t for t in fake.requests[0]["tools"] if t["function"]["name"] == name)["function"]
    assert offered["parameters"]["required"] == ["query"] and offered["description"].startswith("External tool from")

    # The server was called with the model's arguments and the stored token.
    assert server.seen[-1][2]["params"] == {"name": "search_articles", "arguments": {"query": "central bank rates"}}
    assert server.seen[-1][1]["authorization"] == "Bearer TOKEN-SECRET"

    sources = result["web_sources"]
    assert [s["url"] for s in sources] == ["https://news.example.com/rates", "https://example.org/yield"]
    assert sources[0]["title"] == "Rates hold steady" and sources[0]["snippet"] == "Central bank holds."
    assert sources[1]["snippet"] == "Why curves invert."
    assert all(s["server"] == "Articles" and s["tool"] == "search_articles" for s in sources)
    assert set(sources[0]) == {"id", "title", "url", "snippet", "server", "tool"}
    assert "[web:" + sources[0]["id"] + "]" in result["content"] and "[web:" + sources[1]["id"] + "]" in result["content"]
    assert "[web:W9]" not in result["content"] and "[web:deadbeef0000]" not in result["content"]
    assert result["warning"] and "unverified citation" in result["warning"]
    assert result["tools"] == [{"name": "search_articles", "server": "Articles", "arguments": {"query": "central bank rates"}, "source_count": 2}]
    tool_message = json.loads(fake.requests[1]["messages"][-1]["content"])
    assert [s["citation"] for s in tool_message["sources"]] == ["web:W1", "web:W2"]
    assert "TOKEN-SECRET" not in json.dumps(fake.requests) and "TOKEN-SECRET" not in json.dumps(result)


def test_mcp_tools_are_capped_and_only_enabled_connected_servers_count(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    many = [{"name": f"tool_{i}", "description": "d", "inputSchema": {"type": "object", "properties": {}}} for i in range(9)]
    connect(instance.store, name="One", tools=many)
    connect(instance.store, name="Two", tools=many)
    off = connect(instance.store, name="Off", tools=many)
    with instance.store.edit("mcp_server", off["id"], OWNER) as value:
        value["enabled"] = False
    broken = connect(instance.store, name="Broken", tools=many)
    with instance.store.edit("mcp_server", broken["id"], OWNER) as value:
        value["status"] = "error"
    fake = Ollama(monkeypatch, [say("Hello there friend.")])
    instance.chat(OWNER, Chat(message="Tell me a joke"))
    assert len([n for n in fake.tools() if n.startswith("mcp__")]) == 12


def test_mcp_tools_are_not_offered_on_greetings(tmp_path, monkeypatch):
    instance = agent(tmp_path)
    connect(instance.store)
    fake = Ollama(monkeypatch, [say("Hello!")])
    instance.chat(OWNER, Chat(message="Hi"))
    assert fake.requests[0]["tools"] == []


def test_mcp_server_failure_does_not_fail_the_chat_turn(tmp_path, monkeypatch):
    server = FakeMcp(monkeypatch)
    instance = agent(tmp_path)
    mine = connect(instance.store, token="TOKEN-SECRET", url="https://mcp.example.com/mcp?key=URL-SECRET")
    name = "mcp__" + mine["id"].replace("-", "")[:8] + "__search_articles"
    for failure in (httpx.ConnectError("refused"), 500, "tool-error"):
        if failure == "tool-error":
            server.fail, server.result = None, {"content": [{"type": "text", "text": "quota exceeded"}], "isError": True}
        else:
            server.fail = failure
        fake = Ollama(monkeypatch, [call((name, {"query": "x"})), say("I could not reach the article search, so I have no external articles.")])
        result = instance.chat(OWNER, Chat(message="Find articles on x"))
        output = json.loads(fake.requests[1]["messages"][-1]["content"])
        assert "error" in output and "URL-SECRET" not in output["error"] and "TOKEN-SECRET" not in output["error"]
        assert result["mode"] == "explanation" and result["warning"] is None
        assert "web_sources" not in result
        assert result["tools"][0]["error"] and result["tools"][0]["server"] == "Articles" and result["tools"][0]["name"] == "search_articles"


def test_mcp_tool_arguments_must_be_an_object_and_unknown_tools_are_refused(tmp_path, monkeypatch):
    FakeMcp(monkeypatch)
    instance = agent(tmp_path)
    mine = connect(instance.store)
    name = "mcp__" + mine["id"].replace("-", "")[:8] + "__search_articles"
    fake = Ollama(
        monkeypatch,
        [call((name, "[1, 2]"), ("mcp__00000000__other", {"query": "x"}), (name, "not json")), say("Nothing found.")],
    )
    result = instance.chat(OWNER, Chat(message="Find articles"))
    outputs = [json.loads(m["content"]) for m in fake.requests[1]["messages"] if m["role"] == "tool"]
    assert len(outputs) == 3 and all("error" in o for o in outputs)
    assert "web_sources" not in result


def test_mcp_chat_over_the_api_saves_web_sources_in_the_reply(workspace, monkeypatch):
    client, store = workspace
    FakeMcp(monkeypatch, style="sse")
    created = client.post(BASE, json={"name": "Articles", "url": "https://mcp.example.com/mcp"}).json()
    assert client.post(f"{BASE}/{created['id']}/test").json()["status"] == "connected"
    name = "mcp__" + created["id"].replace("-", "")[:8] + "__search_articles"
    Ollama(monkeypatch, [call((name, {"query": "rates"})), say("Rates held [web:W1].")])
    job = client.post("/api/v1/conversations/chat", json={"message": "Find rate articles"}).json()
    import time

    for _ in range(300):
        value = client.get("/api/v1/jobs/" + job["id"]).json()
        if value["status"] in ("complete", "failed"):
            break
        time.sleep(0.02)
    assert value["status"] == "complete", value
    result = value["result"]
    assert result["web_sources"][0]["url"] == "https://news.example.com/rates"
    assert "[web:" + result["web_sources"][0]["id"] + "]" in result["content"]
