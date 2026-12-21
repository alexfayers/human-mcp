import base64
from pathlib import Path

import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from human_mcp.cli import remote_app
from human_mcp.config import Config
from human_mcp.store.store import Store
from human_mcp.version import API_VERSION, VERSION

TOKEN = "s3cret"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def basic(password: str) -> dict[str, str]:
    credentials = base64.b64encode(f"human:{password}".encode()).decode()
    return {"Authorization": f"Basic {credentials}"}


@pytest.fixture
def remote(tmp_path: Path) -> TestClient:
    app = remote_app(Store(tmp_path, human="ada"), Config(token=SecretStr(TOKEN)))
    return TestClient(app, base_url="http://box.example.com:8765")


def test_inbox_and_mcp_refuse_a_caller_without_the_token(remote: TestClient) -> None:
    with remote:
        for headers in ({}, basic("wrong"), {"Authorization": "Bearer wrong"}):
            assert remote.get("/", headers=headers).status_code == 401
            assert remote.post("/mcp", json=INITIALIZE, headers=headers).status_code == 401
        assert remote.get("/").headers["WWW-Authenticate"].startswith("Basic")


def test_agent_reaches_mcp_over_http_with_the_token_as_bearer(remote: TestClient) -> None:
    with remote:
        headers = MCP_HEADERS | {"Authorization": f"Bearer {TOKEN}"}
        response = remote.post("/mcp", json=INITIALIZE, headers=headers)
        assert response.status_code == 200
        assert "serverInfo" in response.text


@pytest.mark.parametrize(
    ("path", "headers", "status"),
    [
        ("/", basic(TOKEN), 200),
        ("/", {"Authorization": f"Bearer {TOKEN}"}, 401),
        ("/", {"Authorization": "Basic !!!"}, 401),
        ("/api/agent/tasks/abc", {"Authorization": f"Bearer {TOKEN}"}, 404),
        ("/api/agent/tasks/abc", basic(TOKEN), 401),
        ("/mcp", {"Authorization": f"Bearer {TOKEN}"}, 200),
        ("/mcp", basic(TOKEN), 401),
        ("/mcp", {"Authorization": "Basic !!!"}, 401),
    ],
)
def test_agents_send_a_bearer_token_and_browsers_the_basic_password(
    remote: TestClient, path: str, headers: dict[str, str], status: int
) -> None:
    with remote:
        sent = remote.request(
            "POST" if path == "/mcp" else "GET",
            path,
            json=(INITIALIZE if path == "/mcp" else None),
            headers=headers | MCP_HEADERS,
        )
        assert sent.status_code == status


@pytest.mark.parametrize(
    ("path", "text", "challenge"),
    [
        (
            "/",
            "Sign in with a blank username and the token as the password.",
            'Basic realm="human-mcp"',
        ),
        ("/mcp", "Send the token as a Bearer token.", "Bearer"),
        ("/api/agent/tasks/abc", "Send the token as a Bearer token.", "Bearer"),
        (
            "/mcpx",
            "Sign in with a blank username and the token as the password.",
            'Basic realm="human-mcp"',
        ),
    ],
)
def test_refusal_says_how_to_send_the_token(
    remote: TestClient, path: str, text: str, challenge: str
) -> None:
    refused = remote.get(path)
    assert (refused.text, refused.headers["WWW-Authenticate"]) == (text, challenge)


def test_health_check_needs_no_token(remote: TestClient) -> None:
    assert remote.get("/health").status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/"),
        ("GET", "/events"),
        ("GET", "/static/inbox.css"),
        ("GET", "/api/agent/tasks/abc"),
        ("GET", "/api/agent/version"),
        ("GET", "/mcp"),
        ("POST", "/mcp"),
        ("POST", "/tasks/abc"),
        ("POST", "/capabilities"),
        ("POST", "/capabilities/abc"),
        ("DELETE", "/capabilities/abc"),
    ],
)
def test_every_route_but_health_refuses_a_caller_without_the_token(
    remote: TestClient, method: str, path: str
) -> None:
    with remote:
        assert remote.request(method, path).status_code == 401


@pytest.mark.parametrize(
    ("public_url", "origin", "status"),
    [
        (None, "http://box.example.com:8765", 409),
        (None, "https://box.example.com:8765", 403),
        (None, "http://box.example.com:9999", 403),
        (None, "http://localhost:9999", 403),
        ("https://inbox.example.com", "https://inbox.example.com", 409),
        ("https://inbox.example.com", "http://inbox.example.com", 403),
        ("https://inbox.example.com", "https://inbox.example.com:8443", 403),
    ],
)
def test_browser_origin_must_match_in_scheme_host_and_port_when_a_token_is_set(
    tmp_path: Path, public_url: str | None, origin: str, status: int
) -> None:
    config = Config.model_validate({"token": TOKEN, "public_url": public_url})
    app = remote_app(Store(tmp_path, human="ada"), config)
    answer = {"action": "done", "text": "Done"}
    with TestClient(app, base_url="http://box.example.com:8765") as client:
        headers = basic(TOKEN) | {"Origin": origin}
        assert client.post("/tasks/any", data=answer, headers=headers).status_code == status


def test_version_endpoint_tells_an_agent_the_versions(remote: TestClient) -> None:
    with remote:
        response = remote.get("/api/agent/version", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.json() == {"version": VERSION, "api_version": API_VERSION}


def test_health_check_does_not_reveal_the_version(remote: TestClient) -> None:
    assert remote.get("/health").text == "ok"
