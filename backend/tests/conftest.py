import os
import secrets

import pytest

# config.py reads the repository's root .env when it is first imported, and that file may enable
# AUTO_LOGIN. Pin it off here, before any test imports quantara (an already-set variable wins over
# .env), so no test depends on the developer's local choices. Tests that need it build their own
# Settings(auto_login=True).
os.environ["AUTO_LOGIN"] = "false"


@pytest.fixture(autouse=True)
def private_test_credentials(monkeypatch):
    monkeypatch.setenv("AUTO_LOGIN", "false")
    monkeypatch.setenv("TEAM_USERNAME", "demo")
    monkeypatch.setenv("TEAM_PASSWORD", secrets.token_urlsafe(24))
