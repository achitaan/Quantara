"""Opt-in local auto sign-in (AUTO_LOGIN)."""

from dataclasses import replace

from fastapi.testclient import TestClient
import pytest

from quantara.api import create_app
from quantara.config import Settings

ME = "/api/v1/auth/me"


def app_for(tmp_path, auto_login):
    return create_app(
        replace(
            Settings(),
            runtime=tmp_path,
            database_url="sqlite:///" + str(tmp_path / "auto.db"),
            auto_login=auto_login,
        )
    )


def browser(app, address="127.0.0.1", host="127.0.0.1", **options):
    """A client the API sees as coming from `address`, addressed to `host`."""
    return TestClient(app, base_url="http://" + host, client=(address, 50000), **options)


def test_the_setting_is_off_unless_the_environment_enables_it(monkeypatch):
    assert Settings().auto_login is False  # conftest pins AUTO_LOGIN=false for the suite


def test_off_keeps_the_sign_in_requirement(tmp_path):
    with browser(app_for(tmp_path, False)) as client:
        response = client.get(ME)
        assert response.status_code == 401 and "quantara_session" not in response.cookies
        assert client.get("/api/v1/portfolios").status_code == 401


def test_on_signs_a_loopback_client_in_as_the_configured_account(tmp_path):
    with browser(app_for(tmp_path, True)) as client:
        response = client.get(ME)
        assert response.status_code == 200
        assert response.json() == {"username": "demo", "demo": True}
        cookie = response.headers["set-cookie"]
        assert cookie.startswith("quantara_session=") and "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert client.cookies.get("quantara_session")
        assert client.get("/api/v1/portfolios").status_code == 200  # the session really works
        assert client.get(ME).json()["username"] == "demo"
    # IPv6 loopback and the name localhost count as local too.
    with browser(app_for(tmp_path, True), "::1", "localhost") as client:
        assert client.get(ME).status_code == 200


@pytest.mark.parametrize(
    "address, host, headers",
    [
        ("203.0.113.7", "127.0.0.1", {}),  # a remote peer
        ("testclient", "127.0.0.1", {}),  # not an address at all
        ("127.0.0.1", "quantara.example.com", {}),  # reached by a public name
        ("127.0.0.1", "127.0.0.1", {"x-forwarded-for": "203.0.113.7"}),  # relayed for someone else
        ("127.0.0.1", "127.0.0.1", {"forwarded": "for=203.0.113.7"}),
        ("127.0.0.1", "127.0.0.1", {"origin": "https://evil.example"}),
    ],
)
def test_on_never_signs_in_anything_but_a_direct_local_request(tmp_path, address, host, headers):
    app = app_for(tmp_path, True)
    with browser(app, address, host) as client:
        response = client.get(ME, headers=headers)
        assert response.status_code == 401 and "quantara_session" not in response.cookies
        # Nothing was signed in: no session exists, and the cookie jar holds none to reuse.
        assert app.state.store.list("session", "system") == []
        assert client.cookies.get("quantara_session") is None


CLIENT_HOST = "x-quantara-client-host"  # set by the frontend proxy to the Host its visitor used


@pytest.mark.parametrize(
    "visitor_host",
    [
        "192.168.1.20:3100",  # a LAN visitor of the proxy
        "evil.example:3100",  # DNS rebinding: the browser thinks this name is the app
        "evil.example",
        "[2001:db8::1]:3100",
        "localhost.evil.example",
        "127.0.0.1.evil.example:3100",
        "evil.example, 127.0.0.1",
        "",
        "[",  # not even a host
    ],
)
def test_on_refuses_when_the_proxy_reports_a_visitor_that_is_not_addressing_this_machine(tmp_path, visitor_host):
    app = app_for(tmp_path, True)
    with browser(app) as client:  # the proxy itself: loopback peer, Host 127.0.0.1:8000
        response = client.get(ME, headers={CLIENT_HOST: visitor_host, "host": "127.0.0.1:8000"})
        assert response.status_code == 401 and "quantara_session" not in response.cookies
        assert app.state.store.list("session", "system") == []
        # Two copies are as good as the worst one.
        response = client.get(ME, headers=[(CLIENT_HOST, "127.0.0.1:3100"), (CLIENT_HOST, visitor_host)])
        assert response.status_code == 401
        assert app.state.store.list("session", "system") == []


@pytest.mark.parametrize("visitor_host", ["127.0.0.1:3100", "localhost:3100", "[::1]:3100", "localhost", "LOCALHOST:3100"])
def test_on_signs_in_when_the_proxy_reports_a_loopback_visitor(tmp_path, visitor_host):
    with browser(app_for(tmp_path, True)) as client:
        response = client.get(ME, headers={CLIENT_HOST: visitor_host})
        assert response.status_code == 200 and response.json()["username"] == "demo"
        assert client.get("/api/v1/portfolios").status_code == 200


def test_on_still_judges_a_request_without_the_client_host_header_by_its_own_host_and_peer(tmp_path):
    # Straight to the API (no proxy): the Host and peer checks above are all there is.
    with browser(app_for(tmp_path, True), host="evil.example") as client:
        assert client.get(ME).status_code == 401
    with browser(app_for(tmp_path, True)) as client:
        assert client.get(ME).status_code == 200


def test_the_client_host_header_changes_nothing_outside_auto_sign_in(tmp_path):
    import os

    lan = {CLIENT_HOST: "192.168.1.20:3100"}
    # Off: the header neither helps nor hurts, and password login ignores it.
    with browser(app_for(tmp_path, False)) as client:
        assert client.get(ME, headers=lan).status_code == 401
        login = client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}, headers=lan)
        assert login.status_code == 200
        # An existing session keeps working through a non-loopback visitor, on any route.
        assert client.get(ME, headers=lan).status_code == 200
        assert client.get("/api/v1/portfolios", headers=lan).status_code == 200
    # On: password login and a real session are unaffected too.
    app = app_for(tmp_path, True)
    with browser(app) as client:
        client.get(ME).raise_for_status()
        assert client.get("/api/v1/portfolios", headers=lan).status_code == 200
        assert client.get(ME, headers=lan).status_code == 200  # a valid session needs no auto sign-in
    with browser(app, cookies={"quantara_session": "signed-out"}) as client:
        login = client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}, headers=lan)
        assert login.status_code == 200


def test_on_still_requires_a_session_for_every_other_route(tmp_path):
    with browser(app_for(tmp_path, True)) as client:
        for path in ("/api/v1/portfolios", "/api/v1/companion/settings", "/api/v1/companion/timeline", "/api/v1/jobs"):
            assert client.get(path).status_code == 401, path
        assert client.post("/api/v1/companion/inbox/seen", json={"entry_id": 1}).status_code == 401
        assert client.put("/api/v1/settings", json={"watchlist": []}).status_code == 401
        assert client.get("/api/v1/portfolios", headers={"authorization": "Bearer nonsense"}).status_code == 401


def test_on_does_not_weaken_the_origin_check_on_changes(tmp_path):
    with browser(app_for(tmp_path, True)) as client:
        client.get(ME).raise_for_status()
        blocked = client.put("/api/v1/settings", json={"watchlist": []}, headers={"origin": "https://evil.example"})
        assert blocked.status_code == 403
        assert client.put("/api/v1/settings", json={"watchlist": []}).status_code == 200


def test_explicit_sign_out_is_not_undone_until_the_browser_session_ends_or_the_user_signs_in(tmp_path, monkeypatch):
    import os

    app = app_for(tmp_path, True)
    with browser(app) as client:
        assert client.get(ME).status_code == 200
        assert client.post("/api/v1/auth/logout").json() == {"signed_out": True}
        # No loop: the page now sees 401 and shows the sign-in screen.
        assert client.get(ME).status_code == 401
        assert client.get(ME).status_code == 401
        assert client.get("/api/v1/portfolios").status_code == 401
        # Signing in with the password works and ends the opt-out.
        login = client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]})
        assert login.status_code == 200 and client.get(ME).status_code == 200
        client.post("/api/v1/auth/logout").raise_for_status()
        assert client.get(ME).status_code == 401
    # A new browser session carries no cookie, so the convenience is back.
    with browser(app) as fresh:
        assert fresh.get(ME).status_code == 200


def test_an_expired_or_unknown_session_is_replaced_but_a_missing_account_is_never_invented(tmp_path, monkeypatch):
    app = app_for(tmp_path, True)
    with browser(app, cookies={"quantara_session": "stale-token"}) as client:
        assert client.get(ME).status_code == 200
    with browser(app) as client:
        client.cookies.clear()
        monkeypatch.setenv("TEAM_USERNAME", "somebody-else")  # set after start-up seeded "demo"
        assert client.get(ME).status_code == 401
        assert len(app.state.store.list("user", "system")) == 1
        assert app.state.store.list("user", "system")[0]["username"] == "demo"


def test_logout_without_auto_login_still_clears_the_cookie(tmp_path):
    import os

    with browser(app_for(tmp_path, False)) as client:
        client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}).raise_for_status()
        response = client.post("/api/v1/auth/logout")
        assert "signed-out" not in response.headers["set-cookie"] and "Max-Age=0" in response.headers["set-cookie"]
        assert client.get(ME).status_code == 401


def session_rows(app):
    return app.state.store.list("session", "system")


def test_expired_sessions_are_removed_when_a_new_session_starts(tmp_path):
    import os

    app = app_for(tmp_path, False)
    store = app.state.store
    with browser(app) as client:
        store.create("session", "system", {"username": "demo", "expires": 1.0}, "session:old1")
        store.create("session", "system", {"username": "demo", "expires": 2.0, "auto": True}, "session:old2")
        login = client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]})
        assert login.status_code == 200
        ids = {row["id"] for row in session_rows(app)}
        assert "session:old1" not in ids and "session:old2" not in ids and len(ids) == 1
        # Sessions that are still valid are never touched, and neither are other kinds of record.
        again = client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]})
        assert again.status_code == 200 and len(session_rows(app)) == 2
        assert len(store.list("user", "system")) == 1


def test_repeated_auto_sign_ins_keep_a_bounded_number_of_sessions_and_never_reuse_a_token(tmp_path):
    from quantara.db import AUTO_SESSIONS_KEPT

    app = app_for(tmp_path, True)
    tokens = []
    for _ in range(AUTO_SESSIONS_KEPT + 4):
        with browser(app) as client:  # a client with no cookie, as a new browser profile or curl
            assert client.get(ME).status_code == 200
            tokens.append(client.cookies.get("quantara_session"))
    assert len(set(tokens)) == len(tokens)  # an existing session's token is never handed out again
    assert len(session_rows(app)) == AUTO_SESSIONS_KEPT
    # The newest ones are the ones kept; the oldest have to sign in again.
    with browser(app, cookies={"quantara_session": tokens[-1]}) as client:
        assert client.get("/api/v1/portfolios").status_code == 200
    with browser(app, cookies={"quantara_session": tokens[0]}) as client:
        assert client.get("/api/v1/portfolios").status_code == 401  # evicted
        replaced = client.get(ME)  # auto sign-in replaces it
        assert replaced.status_code == 200
        assert "quantara_session=" in replaced.headers["set-cookie"]
        assert tokens[0] not in replaced.headers["set-cookie"]


def test_auto_sessions_never_evict_password_sessions(tmp_path):
    import os

    from quantara.db import AUTO_SESSIONS_KEPT

    app = app_for(tmp_path, True)
    with browser(app) as client:
        client.post("/api/v1/auth/login", json={"username": "demo", "password": os.environ["TEAM_PASSWORD"]}).raise_for_status()
        password_token = client.cookies.get("quantara_session")
    for _ in range(AUTO_SESSIONS_KEPT + 2):
        with browser(app) as client:
            client.get(ME).raise_for_status()
    with browser(app, cookies={"quantara_session": password_token}) as client:
        assert client.get("/api/v1/portfolios").status_code == 200
        assert "quantara_session" not in client.get(ME).cookies  # the same session, no new one
