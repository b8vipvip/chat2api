from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import zipfile
from concurrent.futures import ThreadPoolExecutor

import httpx
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.config import Settings
from app.control_plane_v1_patch import install_control_plane_v1
from app.main import create_app
from app.plugin_connections_v1 import PluginOAuthStore, _github_artifact_archive_result, _github_request_with_retry, _github_write_scope_available, _gmail_body_text, install_plugin_connections_v1, plugin_connection_binding
from app.plugin_registry_v1_patch import install_plugin_registry
from app.user_console_v104_patch import install_user_console_v104_patch
from app.v17_patch import install_v17_patch


ORIGIN = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
PASSWORD = "web-chat-password-123"


def make_app(tmp_path: Path):
    app = create_app(Settings(
        CHAT2API_DATA_DIR=str(tmp_path),
        CHAT2API_ADMIN_USERNAME="owner",
        CHAT2API_ADMIN_PASSWORD="strong-root-password",
    ))
    install_control_plane_v1(app)
    app.state.control_plane.update_client({"web_chat_enabled": True})
    install_v17_patch(app)
    install_user_console_v104_patch(app)
    install_plugin_registry(app)
    install_plugin_connections_v1(app)
    return app



def execute_mode2_tool(app, user: dict, tool_name: str, payload: dict):
    """Exercise the same server-side provider executor used by Web Chat Mode 2."""
    try:
        response = asyncio.run(app.state.execute_plugin_provider_tool(
            user, "github", tool_name, payload,
        ))
    except HTTPException as error:
        response = JSONResponse(
            {"detail": error.detail}, status_code=error.status_code,
            headers=error.headers or {},
        )
    return httpx.Response(
        response.status_code, content=response.body, headers=dict(response.headers),
    )

def register(client: TestClient, email: str) -> dict:
    response = client.post(
        "/api/user/register",
        json={"email": email, "password": PASSWORD, "display_name": email.split("@")[0]},
        headers=ORIGIN,
    )
    assert response.status_code == 200, response.text
    return response.json()["user"]


def test_plugin_provider_secrets_are_encrypted_and_admin_config_is_session_guarded(tmp_path: Path):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    with TestClient(app) as client:
        assert client.get("/api/admin/plugins/providers").status_code == 401
        assert client.get("/api/user/plugins").status_code == 401

        login = client.post(
            "/api/admin/auth/login",
            json={"username": "owner", "password": "strong-root-password"},
            headers=ORIGIN,
        )
        assert login.status_code == 200, login.text

        denied = client.put(
            "/api/admin/plugins/providers/github",
            json={"enabled": True, "client_id": "gh-client", "client_secret": "gh-secret"},
        )
        assert denied.status_code == 403

        saved = client.put(
            "/api/admin/plugins/providers/github",
            headers=ORIGIN,
            json={
                "enabled": True, "client_id": "gh-client",
                "client_secret": "gh-secret", "private_repos": False,
            },
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["provider"]["configured"] is True
        assert saved.json()["provider"]["client_secret_configured"] is True
        assert "gh-secret" not in saved.text
        assert "gh-secret" not in store.path.read_bytes().decode("latin1")
        assert store.path.stat().st_mode & 0o777 == 0o600

        catalog = client.get("/api/client/plugins")
        assert catalog.status_code == 200
        assert [row["id"] for row in catalog.json()["data"]] == ["github"]

        settings = client.get("/api/admin/plugins/providers")
        assert settings.status_code == 200
        assert "gh-secret" not in settings.text
        assert settings.json()["data"][0]["redirect_uri"].endswith(
            "/api/user/plugins/oauth/github/callback"
        )


def test_oauth_state_is_one_time_and_bound_to_the_authenticated_user(tmp_path: Path):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )

    with TestClient(app) as client:
        user = register(client, "plugin-user@example.com")
        plugins = client.get("/api/user/plugins")
        assert plugins.status_code == 200
        github = next(row for row in plugins.json()["data"] if row["id"] == "github")
        assert github["configured"] is True
        assert github["connected"] is False

        started = client.get("/api/user/plugins/oauth/github/start", follow_redirects=False)
        assert started.status_code == 303
        location = urlsplit(started.headers["location"])
        params = parse_qs(location.query)
        assert location.netloc == "github.com"
        assert params["client_id"] == ["gh-client"]
        assert params["redirect_uri"][0].endswith("/api/user/plugins/oauth/github/callback")
        state = params["state"][0]

        verifier = store.consume_state(state, "github", user["user_id"])
        assert verifier and len(verifier) >= 40
        assert store.consume_state(state, "github", user["user_id"]) is None

        second = client.get("/api/user/plugins/oauth/github/start", follow_redirects=False)
        state_two = parse_qs(urlsplit(second.headers["location"]).query)["state"][0]
        assert store.consume_state(state_two, "github", "another-user") is None
        assert store.consume_state(state_two, "github", user["user_id"]) is None


def test_plugin_connections_are_isolated_per_user_and_tokens_never_leave_the_store(tmp_path: Path):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user_a = register(client, "plugin-a@example.com")
        user_b = register(client, "plugin-b@example.com")
        store.save_connection(
            user_a["user_id"], "github", "42", "octocat",
            "user-a-access-token", "", ["read:user", "public_repo"], None,
        )
        raw_db = store.path.read_bytes().decode("latin1")
        assert "user-a-access-token" not in raw_db
        assert store.connection(user_a["user_id"], "github")["access_token"] == "user-a-access-token"

        login_a = client.post(
            "/api/user/login",
            json={"email": "plugin-a@example.com", "password": PASSWORD},
        )
        assert login_a.status_code == 200
        rows_a = client.get("/api/user/plugins").json()["data"]
        assert next(row for row in rows_a if row["id"] == "github")["connected"] is True

        login_b = client.post(
            "/api/user/login",
            json={"email": "plugin-b@example.com", "password": PASSWORD},
        )
        assert login_b.status_code == 200
        rows_b = client.get("/api/user/plugins").json()["data"]
        github_b = next(row for row in rows_b if row["id"] == "github")
        assert github_b["connected"] is False
        assert github_b["account_label"] == ""
        assert store.connection(user_b["user_id"], "github") is None


def test_gmail_body_decoder_prefers_plain_text_and_ignores_attachments():
    plain = base64.urlsafe_b64encode("Hello from Gmail\nSecond line".encode()).decode().rstrip("=")
    html_body = base64.urlsafe_b64encode(b"<html><body><b>HTML fallback</b></body></html>").decode().rstrip("=")
    attachment = base64.urlsafe_b64encode(b"not message text").decode().rstrip("=")
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {"mimeType": "text/plain", "body": {"data": plain}},
            {"mimeType": "text/html", "body": {"data": html_body}},
            {"mimeType": "application/pdf", "body": {"data": attachment}},
        ],
    }
    assert _gmail_body_text(payload) == "Hello from Gmail\nSecond line"

    html_only = {"mimeType": "text/html", "body": {"data": html_body}}
    assert _gmail_body_text(html_only) == "HTML fallback"


def test_github_read_tool_is_scoped_to_the_connected_user(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )

    with TestClient(app) as client:
        user_a = register(client, "plugin-tool-a@example.com")
        register(client, "plugin-tool-b@example.com")
        store.save_connection(
            user_a["user_id"], "github", "42", "octocat",
            "user-a-access-token", "", ["read:user"], None,
        )

        class FakeResponse:
            status_code = 200

            def __init__(self, payload, headers=None):
                self.payload = payload
                self.headers = headers or {}

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                self.calls = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                assert url == "https://api.github.com/search/repositories"
                assert kwargs["params"]["per_page"] == 10
                assert kwargs["headers"]["Authorization"] == "Bearer user-a-access-token"
                return FakeResponse({
                    "items": [{
                        "full_name": "b8vipvip/chat2api",
                        "description": "ChatGPT-compatible API bridge",
                        "html_url": "https://github.com/b8vipvip/chat2api",
                        "stargazers_count": 123,
                        "language": "Python",
                    }],
                })

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)

        login_a = client.post(
            "/api/user/login",
            json={"email": "plugin-tool-a@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login_a.status_code == 200
        result = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN,
            json={"query": "chat2api"},
        )
        assert result.status_code == 200, result.text
        assert result.json()["data"][0]["full_name"] == "b8vipvip/chat2api"
        assert "user-a-access-token" not in result.text
        invalid_repository = client.post(
            "/api/user/plugins/github/tools/list_issues",
            headers=ORIGIN,
            json={"repository": "../private"},
        )
        assert invalid_repository.status_code == 422
        dot_repository = client.post(
            "/api/user/plugins/github/tools/list_issues",
            headers=ORIGIN,
            json={"repository": "owner/.."},
        )
        assert dot_repository.status_code == 422

        login_b = client.post(
            "/api/user/login",
            json={"email": "plugin-tool-b@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login_b.status_code == 200
        denied = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN,
            json={"query": "chat2api"},
        )
        assert denied.status_code == 409

@pytest.mark.parametrize("tool_name", ["list_user_repositories", "analyze_user_repositories"])
def test_github_inventory_rejects_profile_identity_different_from_saved_oauth_subject(
    tmp_path: Path, monkeypatch, tool_name: str,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )

    with TestClient(app) as client:
        user = register(client, "github-subject-mismatch@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "wikia2",
            "subject-mismatch-token", "", ["read:user"], None,
        )

        class FakeResponse:
            status_code = 200
            headers = {}

            def raise_for_status(self):
                return None

            def json(self):
                return {"id": 43, "login": "wikia2"}

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects):
                assert timeout is not None
                assert follow_redirects is False

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                assert url == "https://api.github.com/user"
                return FakeResponse()

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        login = client.post(
            "/api/user/login",
            json={"email":"github-subject-mismatch@example.com","password":PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, tool_name, {})
        assert response.status_code == 409
        assert "身份校验失败" in response.json()["detail"]


def test_github_list_user_repositories_aggregates_public_and_private_counts(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=True,
    )

    with TestClient(app) as client:
        user = register(client, "github-inventory@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "wikia2",
            "inventory-access-token", "", ["read:user", "repo"], None,
        )

        class FakeResponse:
            status_code = 200

            def __init__(self, payload, headers=None):
                self.payload = payload
                self.headers = headers or {}

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects):
                assert timeout is not None
                assert follow_redirects is False

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                if url == "https://api.github.com/user":
                    return FakeResponse({"id": 42, "login": "wikia2"})
                assert url == "https://api.github.com/user/repos"
                assert kwargs["params"]["affiliation"] == "owner,collaborator,organization_member"
                assert kwargs["params"]["visibility"] == "all"
                assert kwargs["params"]["per_page"] == 50
                assert kwargs["headers"]["Authorization"] == "Bearer inventory-access-token"
                if kwargs["params"]["page"] == 1:
                    return FakeResponse([
                        {"full_name":"wikia2/public-one","private":False,"html_url":"https://github.com/wikia2/public-one","language":"Python"},
                        {"full_name":"wikia2/private-one","private":True,"html_url":"https://github.com/wikia2/private-one","language":"TypeScript"},
                        {"full_name":"acme/collaborator-public","private":False,"html_url":"https://github.com/acme/collaborator-public","language":"Go"},
                    ], {"Link": '<https://api.github.com/user/repos?page=2>; rel="next"'})
                assert kwargs["params"]["page"] == 2
                return FakeResponse([
                    {"full_name":"wikia2/public-two","private":False,"html_url":"https://github.com/wikia2/public-two","language":"Go"},
                    {"full_name":"acme/organization-private","private":True,"html_url":"https://github.com/acme/organization-private","language":"Rust"},
                ])

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        login = client.post(
            "/api/user/login",
            json={"email":"github-inventory@example.com","password":PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/list_user_repositories",
            headers=ORIGIN, json={},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert [row["full_name"] for row in body["data"]] == [
            "wikia2/public-one","wikia2/private-one","acme/collaborator-public",
            "wikia2/public-two","acme/organization-private",
        ]
        assert body["summary"] == {
            "account_login":"wikia2",
            "account_url":"https://github.com/wikia2",
            "affiliation":"owner,collaborator,organization_member",
            "visibility_scope":"public_and_private",
            "private_access_available":True,
            "visible_count":5,
            "total_count":5,
            "public_count":3,
            "private_count":2,
            "public_count_complete":True,
            "private_count_complete":True,
            "count_complete":True,
            "pagination_complete":True,
            "pages_read":2,
            "sampled_repository_count":5,
            "sample_truncated":False,
            "max_pages_reached":False,
            "note":"已完整读取当前 OAuth 账户拥有、协作或作为组织成员可访问的 Public 与 Private 仓库。",
        }
        assert body["pagination"] == {
            "page":1,"per_page":50,"has_more":False,"pages_read":2,"total_count":5,
        }
        assert "inventory-access-token" not in response.text


def test_github_list_user_repositories_does_not_claim_private_count_without_repo_scope(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )

    with TestClient(app) as client:
        user = register(client, "github-public-inventory@example.com")
        store.save_connection(
            user["user_id"], "github", "43", "wikia2",
            "public-inventory-token", "", ["read:user"], None,
        )

        class FakeResponse:
            status_code = 200

            def __init__(self, payload, headers=None):
                self.payload = payload
                self.headers = headers or {}

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects):
                assert timeout is not None
                assert follow_redirects is False

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                if url == "https://api.github.com/user":
                    return FakeResponse({"id":43,"login":"wikia2"})
                assert url == "https://api.github.com/users/wikia2/repos"
                assert kwargs["params"]["type"] == "owner"
                assert kwargs["params"]["per_page"] == 50
                return FakeResponse([
                    {"full_name":"wikia2/public-one","private":False,"html_url":"https://github.com/wikia2/public-one"},
                    {"full_name":"wikia2/public-two","private":False,"html_url":"https://github.com/wikia2/public-two"},
                ])

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        login = client.post(
            "/api/user/login",
            json={"email":"github-public-inventory@example.com","password":PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/list_user_repositories",
            headers=ORIGIN, json={},
        )
        assert response.status_code == 200, response.text
        summary = response.json()["summary"]
        assert summary["account_login"] == "wikia2"
        assert summary["visible_count"] == 2
        assert summary["public_count"] == 2
        assert summary["public_count_complete"] is True
        assert summary["private_access_available"] is False
        assert summary["private_count"] is None
        assert summary["private_count_complete"] is False
        assert summary["total_count"] is None
        assert summary["count_complete"] is False
        assert "Private 数量和账户总数无法确认" in summary["note"]


@pytest.mark.parametrize("provider_id", ["github", "gmail"])
def test_oauth_callback_persists_the_authenticated_users_provider_connection(
    tmp_path: Path, monkeypatch, provider_id: str,
):
    app = make_app(tmp_path / provider_id)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    client_id = provider_id + "-client"
    access_token = provider_id + "-user-access-token"
    store.save_provider(
        provider_id, enabled=True, client_id=client_id,
        client_secret=provider_id + "-client-secret", private_repos=False,
    )

    with TestClient(app) as client:
        user = register(client, provider_id + "-oauth@example.com")
        started = client.get(
            "/api/user/plugins/oauth/" + provider_id + "/start",
            follow_redirects=False,
        )
        assert started.status_code == 303
        authorization = parse_qs(urlsplit(started.headers["location"]).query)
        state = authorization["state"][0]
        assert authorization["code_challenge_method"] == ["S256"]

        class FakeResponse:
            def __init__(self, payload, headers=None):
                self.payload = payload
                self.headers = headers or {}

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, **kwargs):
                if provider_id == "github":
                    assert url == "https://github.com/login/oauth/access_token"
                    assert kwargs["data"]["code_verifier"]
                    return FakeResponse({
                        "access_token": access_token,
                        "refresh_token": "github-refresh-token",
                        "expires_in": 3600,
                    })
                assert url == "https://oauth2.googleapis.com/token"
                assert kwargs["data"]["code_verifier"]
                return FakeResponse({
                    "access_token": access_token,
                    "refresh_token": "gmail-refresh-token",
                    "expires_in": 3600,
                    "scope": "openid email profile https://www.googleapis.com/auth/gmail.readonly",
                })

            async def get(self, url, **kwargs):
                if provider_id == "github":
                    assert url == "https://api.github.com/user"
                    return FakeResponse(
                        {"id": 4242, "login": "octocat"},
                        {"X-OAuth-Scopes": "read:user"},
                    )
                assert url == "https://openidconnect.googleapis.com/v1/userinfo"
                return FakeResponse({
                    "sub": "google-subject-4242",
                    "email": provider_id + "-oauth@example.com",
                    "name": "Plugin Test User",
                    "email_verified": True,
                })

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        callback = client.get(
            "/api/user/plugins/oauth/" + provider_id + "/callback",
            params={"state": state, "code": "authorization-code"},
            follow_redirects=False,
        )
        assert callback.status_code == 303
        assert callback.headers["location"] == (
            "/chat?tab=plugins&plugin=connected&provider=" + provider_id
        )

        connection = store.connection(user["user_id"], provider_id)
        assert connection is not None
        assert connection["access_token"] == access_token
        assert connection["refresh_token"]
        catalog = client.get("/api/user/plugins")
        assert catalog.status_code == 200
        row = next(item for item in catalog.json()["data"] if item["id"] == provider_id)
        assert row["connected"] is True
        assert access_token not in catalog.text


def test_github_repository_issue_pull_request_commit_and_file_read_tools(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user = register(client, "github-read-tools@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "github-read-token", "", ["read:user"], None,
        )

        class FakeResponse:
            def __init__(self, payload, headers=None):
                self.payload = payload
                self.headers = headers or {}
                self.status_code = 200

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                self.calls = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, **kwargs):
                self.calls.append((url, kwargs))
                assert url == "https://api.github.com/graphql"
                assert kwargs["headers"]["Authorization"] == "Bearer github-read-token"
                return FakeResponse({"data":{"repository":{"pullRequest":{"closingIssuesReferences":{"nodes":[
                    {"number":7,"title":"Fix parser","state":"OPEN","url":"https://github.com/acme/project/issues/7","repository":{"nameWithOwner":"acme/project"}},
                    {"number":19,"title":"Shared dependency","state":"OPEN","url":"https://github.com/acme/shared/issues/19","repository":{"nameWithOwner":"acme/shared"}},
                ],"pageInfo":{"hasNextPage":False,"endCursor":None}}}}}})
            async def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                assert kwargs["headers"]["Authorization"] == "Bearer github-read-token"
                if url == "https://api.github.com/repos/acme/project":
                    return FakeResponse({
                        "full_name": "acme/project", "description": "Demo repo",
                        "html_url": "https://github.com/acme/project", "private": False,
                        "default_branch": "main", "language": "Python",
                        "stargazers_count": 12, "forks_count": 3, "open_issues_count": 4,
                        "updated_at": "2026-11-26T00:00:00Z",
                    })
                if url == "https://api.github.com/repos/acme/project/issues/7":
                    return FakeResponse({
                        "number": 7, "title": "Fix parser", "state": "open",
                        "html_url": "https://github.com/acme/project/issues/7",
                        "body": "Issue body", "labels": [{"name": "bug"}],
                        "created_at": "2026-11-20T00:00:00Z",
                        "updated_at": "2026-11-25T00:00:00Z", "closed_at": None,
                    })
                if url == "https://api.github.com/repos/acme/project/pulls":
                    assert kwargs["params"]["per_page"] == 20
                    return FakeResponse([{
                        "number": 8, "title": "Add parser", "state": "open",
                        "html_url": "https://github.com/acme/project/pull/8",
                        "body": "PR body", "draft": True,
                        "head": {"ref": "feature/parser"}, "base": {"ref": "main"},
                        "updated_at": "2026-11-25T00:00:00Z",
                    }])
                if url == "https://api.github.com/repos/acme/project/pulls/8":
                    return FakeResponse({
                        "number": 8, "title": "Add parser", "state": "open",
                        "html_url": "https://github.com/acme/project/pull/8",
                        "body": "Full PR body", "draft": False, "merged": False,
                        "mergeable": True, "head": {"ref": "feature/parser"},
                        "base": {"ref": "main"}, "changed_files": 2,
                        "additions": 20, "deletions": 3, "commits": 1,
                        "created_at": "2026-11-20T00:00:00Z",
                        "updated_at": "2026-11-25T00:00:00Z",
                    })
                if url == "https://api.github.com/repos/acme/project/pulls/8/files":
                    assert kwargs["params"] == {"per_page": 30, "page": 2}
                    return FakeResponse([{
                        "filename": "src/parser.py", "status": "modified",
                        "additions": 3, "deletions": 1, "changes": 4,
                        "sha": "d" * 40,
                        "blob_url": "https://github.com/acme/project/blob/main/src/parser.py",
                        "patch": "@@ -1 +1 @@\n-old\n+new",
                    }, *[{
                        "filename": f"src/module-{index}.py", "status": "modified",
                        "additions": 1, "deletions": 0, "changes": 1,
                        "sha": str(index) * 40,
                        "blob_url": f"https://github.com/acme/project/blob/main/src/module-{index}.py",
                    } for index in range(2, 6)]], {
                        "Link": '<https://api.github.com/repos/acme/project/pulls/8/files?page=3>; rel="next"',
                    })
                if url == "https://api.github.com/repos/acme/project/commits":
                    assert kwargs["params"]["sha"] == "main"
                    return FakeResponse([{
                        "sha": "a" * 40,
                        "commit": {"message": "Improve parser", "author": {
                            "name": "Developer", "date": "2026-11-25T00:00:00Z",
                        }},
                        "html_url": "https://github.com/acme/project/commit/" + "a" * 40,
                    }])
                if url == "https://api.github.com/search/code":
                    assert kwargs["params"]["q"] == "repo:acme/project parser"
                    return FakeResponse({"items": [{
                        "repository": {"full_name": "acme/project"},
                        "path": "docs/hello world.md",
                        "html_url": "https://github.com/acme/project/blob/feature/parser-fix/docs/hello%20world.md",
                        "sha": "b" * 40,
                    }]})
                if url == "https://api.github.com/repos/acme/project/contents/docs/hello%20world.md":
                    assert kwargs["params"] == {"ref": "feature/parser-fix"}
                    raw = b"print('hello')\n"
                    return FakeResponse({
                        "type": "file", "size": len(raw),
                        "content": base64.b64encode(raw).decode("ascii"),
                        "encoding": "base64", "sha": "c" * 40,
                        "html_url": "https://github.com/acme/project/blob/feature/parser-fix/docs/hello%20world.md",
                    })
                raise AssertionError("unexpected GitHub URL: " + url)

        fake_clients = []
        original = FakeAsyncClient
        class TrackingAsyncClient(original):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                fake_clients.append(self)

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", TrackingAsyncClient)
        login = client.post(
            "/api/user/login",
            json={"email": "github-read-tools@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        requests = [
            ("get_repository", {"repository": "acme/project"}),
            ("get_issue", {"repository": "acme/project", "issue_number": 7}),
            ("list_pull_requests", {"repository": "acme/project", "state": "open"}),
            ("get_pull_request", {"repository": "acme/project", "pull_number": 8}),
            ("get_pull_request_files", {"repository": "acme/project", "pull_number": 8, "page": 2}),
            ("list_commits", {"repository": "acme/project", "ref": "main"}),
            ("search_code", {"query": "repo:acme/project parser"}),
            ("get_file_contents", {"repository": "acme/project", "path": "docs/hello world.md", "ref": "feature/parser-fix"}),
        ]
        responses = []
        response_payloads = []
        for tool_name, payload in requests:
            response = execute_mode2_tool(app, user, tool_name, payload)
            assert response.status_code == 200, (tool_name, response.text)
            payload_json = response.json()
            response_payloads.append(payload_json)
            responses.append(payload_json["data"])

        assert response_payloads[4]["pagination"] == {
            "page": 2, "per_page": 30, "has_more": True,
        }
        assert responses[0][0]["default_branch"] == "main"
        assert responses[1][0]["number"] == 7
        assert responses[1][0]["labels"] == ["bug"]
        assert responses[2][0]["draft"] is True
        assert responses[3][0]["mergeable"] is True
        assert responses[3][0]["linked_issues"] == [7]
        assert [item["repository"] + "#" + str(item["number"]) for item in responses[3][0]["linked_issue_refs"]] == [
            "acme/project#7", "acme/shared#19",
        ]
        assert responses[3][0]["linked_issues_complete"] is True
        assert responses[3][0]["linked_issues_has_more"] is False
        assert responses[4][0]["filename"] == "src/parser.py"
        assert responses[4][0]["page"] == 2
        assert responses[4][0]["has_more"] is True
        assert responses[4][0]["patch_available"] is True
        assert responses[4][0]["patch"].startswith("@@ -1 +1 @@")
        assert responses[5][0]["sha"] == "a" * 40
        assert responses[6][0]["path"] == "docs/hello world.md"
        assert responses[6][0]["ref"] == "feature/parser-fix"
        assert responses[7][0]["content"] == "print('hello')\n"
        assert len(fake_clients) == 8

        invalid_path = client.post(
            "/api/user/plugins/github/tools/get_file_contents",
            headers=ORIGIN,
            json={"repository": "acme/project", "path": "../secrets.txt"},
        )
        assert invalid_path.status_code == 422
        invalid_number = client.post(
            "/api/user/plugins/github/tools/get_issue",
            headers=ORIGIN,
            json={"repository": "acme/project", "issue_number": True},
        )
        assert invalid_number.status_code == 422
        invalid_page = client.post(
            "/api/user/plugins/github/tools/get_pull_request_files",
            headers=ORIGIN,
            json={"repository": "acme/project", "pull_number": 8, "page": True},
        )
        assert invalid_page.status_code == 422
        assert len(fake_clients) == 11
        assert fake_clients[8].calls == []
        assert fake_clients[9].calls == []
        assert fake_clients[10].calls == []


@pytest.mark.parametrize(
    ("private_repos", "granted_scopes", "expected_private_reauth", "expected_repository_url", "expected_visibility"),
    [
        (True, ["read:user"], True, "https://api.github.com/users/octocat/repos", None),
        (True, ["read:user", "public_repo"], True, "https://api.github.com/user/repos", "public"),
        (False, ["read:user", "repo"], False, "https://api.github.com/user/repos", "public"),
    ],
)
def test_github_private_scope_mismatch_keeps_public_tools_available(
    tmp_path: Path, monkeypatch, private_repos: bool, granted_scopes: list[str],
    expected_private_reauth: bool, expected_repository_url: str, expected_visibility: str | None,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=private_repos,
    )
    calls = []

    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            calls.append((url, kwargs.get("params") or {}))
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            assert url == expected_repository_url
            params = kwargs.get("params") or {}
            if expected_visibility is None:
                assert params["type"] == "owner"
                return FakeResponse([
                    {"full_name": "octocat/owned-public", "private": False},
                ])
            assert params["visibility"] == expected_visibility
            assert params["affiliation"] == "owner,collaborator,organization_member"
            return FakeResponse([
                {"full_name": "octocat/owned-public", "private": False},
                {"full_name": "partner/collab-public", "private": False},
                {"full_name": "org/team-public", "private": False},
                {"full_name": "org/hidden-private", "private": True},
            ])

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-public-policy@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "github-public-policy-token", "", granted_scopes, None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-public-policy@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        catalog = client.get("/api/user/plugins")
        github = next(row for row in catalog.json()["data"] if row["id"] == "github")
        assert github["reauthorization_required"] is False
        assert github["reauthorization_mode"] == ""
        assert github["private_access_reauthorization_required"] is expected_private_reauth
        assert github["private_access_limited"] is (not private_repos)
        assert github["write_authorization_required"] is (not bool({"public_repo", "repo"} & set(granted_scopes)))

        response = client.post(
            "/api/user/plugins/github/tools/list_user_repositories",
            headers=ORIGIN, json={},
        )
        assert response.status_code == 200, response.text
        names = {row["full_name"] for row in response.json()["data"]}
        assert "org/hidden-private" not in names
        if expected_visibility is None:
            assert names == {"octocat/owned-public"}
        else:
            assert names == {"octocat/owned-public", "partner/collab-public", "org/team-public"}
        assert response.json()["summary"]["visibility_scope"] == "public_only"
        assert response.json()["summary"]["private_access_available"] is False
        assert calls[1][0] == expected_repository_url


def test_github_legacy_repo_scope_cannot_read_private_repository_when_admin_disables_private_access(
    tmp_path: Path, monkeypatch,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    calls = []

    class FakeResponse:
        status_code = 200
        headers = {}
        def json(self):
            return {"private": True, "archived": False, "default_branch": "main"}
        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            calls.append(url)
            if url == "https://api.github.com/repos/acme/private":
                return FakeResponse()
            raise AssertionError("Private repository content must not be requested: " + url)

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-private-read-denied@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "broad-repo-token", "", ["read:user", "repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-private-read-denied@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/get_file_contents",
            headers=ORIGIN,
            json={"repository": "acme/private", "path": "secret.txt"},
        )
        assert response.status_code == 403
        assert "管理员已关闭私有仓库访问" in response.json()["detail"]
        assert calls == ["https://api.github.com/repos/acme/private"]


def test_github_broad_scope_code_search_requires_one_verified_public_repository(
    tmp_path: Path, monkeypatch,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    calls = []

    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            calls.append((url, kwargs.get("params") or {}))
            if url == "https://api.github.com/repos/acme/public":
                return FakeResponse({"private": False})
            if url == "https://api.github.com/repos/acme/private":
                return FakeResponse({"private": True})
            if url == "https://api.github.com/search/code":
                return FakeResponse({
                    "total_count": 1, "incomplete_results": False,
                    "items": [{
                        "repository": {"full_name": "acme/public"}, "path": "src/main.py",
                        "html_url": "https://github.com/acme/public/blob/main/src/main.py",
                        "sha": "a" * 40,
                    }],
                })
            raise AssertionError("Unexpected GitHub URL: " + url)

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-code-search-policy@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "broad-repo-token", "", ["read:user", "repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-code-search-policy@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        unscoped = client.post(
            "/api/user/plugins/github/tools/search_code",
            headers=ORIGIN, json={"query": "parser"},
        )
        assert unscoped.status_code == 403
        assert calls == []

        public = client.post(
            "/api/user/plugins/github/tools/search_code",
            headers=ORIGIN, json={"query": "repo:acme/public parser"},
        )
        assert public.status_code == 200, public.text
        assert public.json()["data"][0]["repository"] == "acme/public"
        assert calls == [
            ("https://api.github.com/repos/acme/public", {}),
            ("https://api.github.com/search/code", {"q": "repo:acme/public parser", "per_page": 10, "page": 1}),
        ]

        private = client.post(
            "/api/user/plugins/github/tools/search_code",
            headers=ORIGIN, json={"query": "repo:acme/private parser"},
        )
        assert private.status_code == 403
        assert calls[-1][0] == "https://api.github.com/repos/acme/private"


@pytest.mark.parametrize(
    ("private_repos", "granted_scopes"),
    [
        (False, ["read:user"]),
        (True, ["read:user", "repo"]),
    ],
)
def test_github_matching_oauth_scope_does_not_require_reauthorization(
    tmp_path: Path, private_repos: bool, granted_scopes: list[str],
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=private_repos,
    )
    with TestClient(app) as client:
        user = register(client, "github-scope-match@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "github-scope-token", "", granted_scopes, None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-scope-match@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        catalog = client.get("/api/user/plugins")
        github = next(row for row in catalog.json()["data"] if row["id"] == "github")
        assert github["reauthorization_required"] is False
        assert github["reauthorization_mode"] == ""


def test_github_invalid_oauth_token_does_not_expire_web_chat_login(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user = register(client, "github-invalid-token@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "revoked-github-token", "", ["read:user"], None,
        )

        class UnauthorizedResponse:
            status_code = 401
            headers = {}

            def __init__(self, url: str):
                self.url = url

            def raise_for_status(self):
                request = httpx.Request("GET", self.url)
                response = httpx.Response(401, request=request)
                raise httpx.HTTPStatusError(
                    "GitHub token revoked", request=request, response=response,
                )

            def json(self):
                return {"message": "Bad credentials"}

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                return UnauthorizedResponse(url)

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        login = client.post(
            "/api/user/login",
            json={"email": "github-invalid-token@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        failed_tool = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN, json={"query": "chat2api"},
        )
        assert failed_tool.status_code == 409
        assert failed_tool.json()["detail"] == "GitHub 授权已过期，请重新连接账户"
        assert failed_tool.headers.get("X-Chat2API-OAuth-Reauthorization-Required") == "true"
        saved = store.connection(user["user_id"], "github")
        assert saved is not None
        assert saved["refresh_status"] == "invalid"
        refreshed_catalog = client.get("/api/user/plugins")
        github = next(row for row in refreshed_catalog.json()["data"] if row["id"] == "github")
        assert github["connected"] is True
        assert github["reauthorization_required"] is True

        # A provider-token failure must not clear the separate Web Chat account session.
        session = client.get("/api/user/me")
        assert session.status_code == 200
        assert session.json()["user"]["user_id"] == user["user_id"]


def test_expired_github_token_without_refresh_is_quarantined_for_reconnect(tmp_path: Path):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user = register(client, "github-expired-token@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "expired-github-token", "", ["read:user"], 1,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-expired-token@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        failed_tool = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN, json={"query": "chat2api"},
        )
        assert failed_tool.status_code == 409
        assert "GitHub 授权已过期" in failed_tool.json()["detail"]
        assert failed_tool.headers.get("X-Chat2API-OAuth-Reauthorization-Required") == "true"
        saved = store.connection(user["user_id"], "github")
        assert saved is not None
        assert saved["refresh_status"] == "invalid"
        assert client.get("/api/user/me").status_code == 200


def test_gmail_invalid_oauth_token_does_not_expire_web_chat_login(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "gmail", enabled=True, client_id="google-client",
        client_secret="google-secret",
    )
    with TestClient(app) as client:
        user = register(client, "gmail-invalid-token@example.com")
        store.save_connection(
            user["user_id"], "gmail", "google-subject", "user@example.com",
            "revoked-gmail-token", "refresh-token", ["gmail.readonly"], None,
        )

        class UnauthorizedResponse:
            status_code = 401
            headers = {}

            def __init__(self, url: str):
                self.url = url

            def raise_for_status(self):
                request = httpx.Request("GET", self.url)
                response = httpx.Response(401, request=request)
                raise httpx.HTTPStatusError(
                    "Gmail token revoked", request=request, response=response,
                )

            def json(self):
                return {"error": {"message": "Invalid Credentials"}}

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                return UnauthorizedResponse(url)

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        login = client.post(
            "/api/user/login",
            json={"email": "gmail-invalid-token@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        failed_tool = client.post(
            "/api/user/plugins/gmail/tools/search_messages",
            headers=ORIGIN, json={"query": "from:example.com"},
        )
        assert failed_tool.status_code == 409
        assert "Gmail 授权已失效" in failed_tool.json()["detail"]
        assert store.connection(user["user_id"], "gmail") is None
        assert client.get("/api/user/me").status_code == 200


def test_github_scope_downgrade_keeps_connection_when_remote_revocation_fails(
    tmp_path: Path, monkeypatch,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user = register(client, "github-revoke-failure@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "broad-github-token", "", ["read:user", "repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-revoke-failure@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        class FailedResponse:
            status_code = 500

            def __init__(self, url: str):
                self.url = url

            def raise_for_status(self):
                request = httpx.Request("DELETE", self.url)
                response = httpx.Response(500, request=request)
                raise httpx.HTTPStatusError(
                    "GitHub revocation unavailable", request=request, response=response,
                )

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def delete(self, url, **kwargs):
                return FailedResponse(url)

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        response = client.post(
            "/api/user/plugins/github/disconnect",
            headers=ORIGIN,
            json={"require_provider_revocation": True},
        )
        assert response.status_code == 503
        assert "已保留当前连接" in response.json()["detail"]
        assert store.connection(user["user_id"], "github") is not None


def test_github_scope_downgrade_disconnects_only_after_confirmed_remote_revocation(
    tmp_path: Path, monkeypatch,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user = register(client, "github-revoke-success@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "broad-github-token", "", ["read:user", "repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-revoke-success@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        class SuccessResponse:
            status_code = 204

            def raise_for_status(self):
                return None

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def delete(self, url, **kwargs):
                assert url == "https://api.github.com/applications/gh-client/grant"
                assert kwargs["json"] == {"access_token": "broad-github-token"}
                return SuccessResponse()

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        response = client.post(
            "/api/user/plugins/github/disconnect",
            headers=ORIGIN,
            json={"require_provider_revocation": True},
        )
        assert response.status_code == 200
        assert response.json()["provider_revocation"] == "revoked"
        assert store.connection(user["user_id"], "github") is None



def test_github_read_tools_support_bounded_pagination_and_report_has_more(
    tmp_path: Path, monkeypatch,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    calls = []

    class FakeResponse:
        status_code = 200

        def __init__(self, payload, headers=None):
            self.payload = payload
            self.headers = headers or {}

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            calls.append((url, kwargs))
            assert kwargs["params"]["page"] == 2
            if url == "https://api.github.com/search/repositories":
                assert kwargs["params"]["per_page"] == 10
                return FakeResponse({
                    "total_count": 21, "incomplete_results": False,
                    "items": [{
                        "full_name": "acme/project", "html_url": "https://github.com/acme/project",
                        "description": "Project", "stargazers_count": 12,
                        "language": "Python", "private": False, "default_branch": "main",
                    }],
                }, {"Link": '<https://api.github.com/search/repositories?page=3>; rel="next"'})
            if url == "https://api.github.com/repos/acme/project/issues":
                assert kwargs["params"]["per_page"] == 20
                return FakeResponse([
                    {"number": 12, "title": "Issue 12", "state": "open", "html_url": "https://github.com/acme/project/issues/12"},
                    {"number": 13, "title": "PR 13", "pull_request": {"url": "https://api.github.com/repos/acme/project/pulls/13"}},
                ], {"Link": '<https://api.github.com/repos/acme/project/issues?page=3>; rel="next"'})
            if url == "https://api.github.com/repos/acme/project/pulls":
                assert kwargs["params"]["per_page"] == 20
                return FakeResponse([
                    {"number": 15, "title": "PR 15", "state": "open", "html_url": "https://github.com/acme/project/pull/15",
                     "draft": False, "head": {"ref": "feature"}, "base": {"ref": "main"}},
                ], {"Link": '<https://api.github.com/repos/acme/project/pulls?page=3>; rel="next"'})
            if url == "https://api.github.com/repos/acme/project/commits":
                assert kwargs["params"]["per_page"] == 20
                assert kwargs["params"]["sha"] == "main"
                return FakeResponse([
                    {"sha": "a" * 40, "commit": {"message": "Commit page 2", "author": {"name": "Dev", "date": "2026-11-26T00:00:00Z"}},
                     "html_url": "https://github.com/acme/project/commit/" + "a" * 40},
                ], {"Link": '<https://api.github.com/repos/acme/project/commits?page=3>; rel="next"'})
            if url == "https://api.github.com/search/code":
                assert kwargs["params"]["per_page"] == 10
                return FakeResponse({
                    "total_count": 31, "incomplete_results": False,
                    "items": [{
                        "repository": {"full_name": "acme/project"}, "path": "src/page_two.py",
                        "html_url": "https://github.com/acme/project/blob/main/src/page_two.py",
                        "sha": "b" * 40,
                    }],
                }, {"Link": '<https://api.github.com/search/code?page=3>; rel="next"'})
            raise AssertionError("unexpected GitHub URL: " + url)

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)

    with TestClient(app) as client:
        user = register(client, "github-pagination@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "user-access-token", "", ["read:user"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-pagination@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        cases = [
            ("search_repositories", {"query": "acme project", "page": 2}, 10),
            ("list_issues", {"repository": "acme/project", "state": "open", "page": 2}, 20),
            ("list_pull_requests", {"repository": "acme/project", "state": "open", "page": 2}, 20),
            ("list_commits", {"repository": "acme/project", "ref": "main", "page": 2}, 20),
            ("search_code", {"query": "repo:acme/project parser", "page": 2}, 10),
        ]
        for tool_name, payload, per_page in cases:
            response = execute_mode2_tool(app, user, tool_name, payload)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["pagination"]["page"] == 2
            assert result["pagination"]["per_page"] == per_page
            assert result["pagination"]["has_more"] is True
            if tool_name in {"search_repositories", "search_code"}:
                assert result["pagination"]["total_count"] in {21, 31}
                assert result["pagination"]["incomplete_results"] is False
            if tool_name == "list_issues":
                assert [row["number"] for row in result["data"]] == [12]
        assert len(calls) == 5

        invalid = client.post(
            "/api/user/plugins/github/tools/list_issues",
            headers=ORIGIN,
            json={"repository": "acme/project", "page": True},
        )
        assert invalid.status_code == 422
        assert len(calls) == 5


def test_github_extended_read_tools_are_bounded_and_use_connected_user(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store = app.state.plugin_oauth_store
    store.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    calls = []

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload
            self.headers = {}
        def raise_for_status(self):
            pass
        def json(self):
            return self.payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            assert kwargs["headers"]["Authorization"] == "Bearer own-token"
            calls.append((url, kwargs.get("params")))
            if url.endswith("/branches"):
                return FakeResponse([{"name": "feature/a", "commit": {"sha": "a" * 40}, "protected": True}])
            if url.endswith("/commits/" + "a" * 40):
                assert kwargs.get("params") is None, "commit detail must not pretend to support pagination"
                return FakeResponse({"sha": "a" * 40, "commit": {"message": "Fix"}, "files": [
                    {"filename": f"src/module-{index}.py", "patch": "+fix"}
                    for index in range(6)
                ]})
            if url.endswith("/contents/src"):
                return FakeResponse([{"name": "main.py", "path": "src/main.py", "type": "file", "sha": "b" * 40}])
            return FakeResponse([{"id": 42, "user": {"login": "reviewer"}, "body": "review",
                                  "state": "APPROVED", "path": "main.py", "line": 7,
                                  "html_url": "https://github.com/acme/project/pull/12#discussion_r42"}])

    with TestClient(app) as client:
        user = register(client, "extended-github@example.com")
        store.save_connection(user["user_id"], "github", "42", "octocat",
                              "own-token", "", ["read:user"], None)
        assert client.post("/api/user/login", json={"email": "extended-github@example.com", "password": PASSWORD}, headers=ORIGIN).status_code == 200
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        cases = [
            ("list_issue_comments", {"issue_number": 11}, "/issues/11/comments", "body", "review"),
            ("list_pull_reviews", {"pull_number": 12}, "/pulls/12/reviews", "state", "APPROVED"),
            ("list_pull_review_comments", {"pull_number": 12}, "/pulls/12/comments", "line", 7),
            ("list_pull_comments", {"pull_number": 12}, "/issues/12/comments", "author", "reviewer"),
            ("list_branches", {}, "/branches", "name", "feature/a"),
            ("get_commit", {"sha": "a" * 40}, "/commits/" + "a" * 40, "message", "Fix"),
            ("list_directory", {"path": "src", "ref": "main"}, "/contents/src", "path", "src/main.py"),
        ]
        for tool, args, suffix, field, value in cases:
            response = execute_mode2_tool(app, user, tool, {"repository": "acme/project", **args})
            assert response.status_code == 200, response.text
            assert response.json()["data"][0][field] == value
            assert response.json()["pagination"]["page"] == 1
            if tool in {"list_issue_comments","list_pull_reviews","list_pull_review_comments","list_pull_comments"}:
                assert response.json()["pagination"]["per_page"] == 5
                assert calls[-1][1]["per_page"] == 5
            elif tool == "list_branches":
                assert response.json()["pagination"]["per_page"] == 20
                assert calls[-1][1]["per_page"] == 20
            if tool == "get_commit":
                commit_row = response.json()["data"][0]
                assert commit_row["files_returned_by_github"] == 6
                assert commit_row["files_included"] == 6
                assert commit_row["files_truncated"] is False
                assert len(commit_row["files"]) == 6
            assert calls[-1][0] == "https://api.github.com/repos/acme/project" + suffix
        assert calls[-1][1] == {"ref": "main"}
        for tool, args in [
            ("list_directory", {"path": "../secret"}),
            ("get_commit", {"sha": "main"}),
            ("list_issue_comments", {"issue_number": True}),
            ("list_branches", {"page": 101}),
        ]:
            response = execute_mode2_tool(app, user, tool, {"repository": "acme/project", **args})
            assert response.status_code == 422, response.text
        assert len(calls) == len(cases)


def test_github_list_directory_treats_empty_repository_as_success(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    calls = []

    class FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self.payload = payload
            self.headers = {}

        def raise_for_status(self):
            if self.status_code >= 400:
                request = httpx.Request("GET", "https://api.github.com/repos/wikia2/test-git/contents")
                response = httpx.Response(self.status_code, json=self.payload, request=request)
                raise httpx.HTTPStatusError("GitHub API error", request=request, response=response)

        def json(self):
            return self.payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            calls.append((url, kwargs.get("params")))
            assert url == "https://api.github.com/repos/wikia2/test-git/contents"
            assert kwargs.get("params") == {"ref": "main"}
            return FakeResponse(404, {"message": "This repository is empty."})

    with TestClient(app) as client:
        user = register(client, "github-empty-repository@example.com")
        store.save_connection(user["user_id"], "github", "42", "wikia2",
                              "empty-repository-token", "", ["read:user"], None)
        login = client.post("/api/user/login", json={
            "email": "github-empty-repository@example.com", "password": PASSWORD,
        }, headers=ORIGIN)
        assert login.status_code == 200
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        response = client.post(
            "/api/user/plugins/github/tools/list_directory",
            headers=ORIGIN,
            json={"repository": "wikia2/test-git", "path": "", "ref": "main"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["data"] == []
        assert body["pagination"] == {
            "page": 1, "per_page": 20, "has_more": False, "total_count": 0,
            "incomplete_results": False, "empty_repository": True,
        }
        assert body["summary"]["empty_repository"] is True
        assert "no commits or files" in body["summary"]["note"]
        assert calls == [("https://api.github.com/repos/wikia2/test-git/contents", {"ref": "main"})]


def test_github_actions_releases_tags_issue_search_and_review_threads(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store = app.state.plugin_oauth_store
    store.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    calls = []

    class FakeResponse:
        status_code = 200

        def __init__(self, payload, headers=None):
            self.payload = payload
            self.headers = headers or {}
        def raise_for_status(self):
            pass
        def json(self):
            return self.payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            assert kwargs["headers"]["Authorization"] == "Bearer own-token"
            calls.append(("GET", url, kwargs.get("params")))
            if url.endswith("/search/issues"):
                assert kwargs["params"]["q"] == "repo:acme/project is:open bug is:public"
                return FakeResponse({"total_count": 1, "incomplete_results": False, "items": [{
                    "number": 7, "title": "Fix bug", "state": "open", "html_url": "https://github.com/acme/project/issues/7",
                    "repository_url": "https://api.github.com/repos/acme/project", "body": "Issue body",
                    "labels": [{"name": "bug"}],
                }]})
            if url.endswith("/releases"):
                return FakeResponse([{"id": 9, "name": "v1", "tag_name": "v1.0.0", "draft": False,
                                      "prerelease": False, "body": "Release notes", "html_url": "https://github.com/acme/project/releases/tag/v1.0.0",
                                      "assets": [{"name": "app.zip", "size": 123, "download_count": 4}]}])
            if url.endswith("/tags"):
                return FakeResponse([{"name": "v1.0.0", "commit": {"sha": "a" * 40}}])
            if url.endswith("/actions/runs"):
                return FakeResponse({"total_count": 1, "workflow_runs": [{
                    "id": 987654321, "name": "CI", "display_title": "Build", "run_number": 8,
                    "run_attempt": 1, "event": "push", "status": "completed", "conclusion": "success",
                    "head_branch": "main", "head_sha": "a" * 40, "actor": {"login": "octocat"},
                    "html_url": "https://github.com/acme/project/actions/runs/987654321",
                }]}, {"Link": '<https://api.github.com/next>; rel="next"'})
            if url.endswith("/actions/runs/987654321/jobs"):
                return FakeResponse({"total_count": 1, "jobs": [{
                    "id": 3, "name": "Tests", "status": "completed", "conclusion": "success",
                    "steps": [{"name": "pytest", "number": 1, "status": "completed", "conclusion": "success"}],
                }]})
            raise AssertionError(url)
        async def post(self, url, **kwargs):
            assert kwargs["headers"]["Authorization"] == "Bearer own-token"
            calls.append(("POST", url, kwargs.get("json")))
            if "node(id: $threadId)" in kwargs["json"]["query"]:
                variables = kwargs["json"]["variables"]
                assert variables["threadId"] == "PRRT_kw123"
                assert variables["after"] == "comment-next-cursor"
                return FakeResponse({"data": {"node": {
                    "id": "PRRT_kw123", "isResolved": False, "isOutdated": True,
                    "path": "src/main.py", "line": 17, "originalLine": 16,
                    "pullRequest": {"number": 12, "repository": {"nameWithOwner": "acme/project"}},
                    "comments": {
                        "nodes": [{
                            "databaseId": 45, "author": {"login": "maintainer"}, "body": "Fixed in the next commit",
                            "url": "https://github.com/acme/project/pull/12#discussion_r45",
                            "diffHunk": "@@ -1 +1 @@", "replyTo": {"databaseId": 44},
                        }],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    },
                }}})
            variables = kwargs["json"]["variables"]
            assert variables["owner"] == "acme" and variables["name"] == "project"
            assert variables["number"] == 12
            if variables.get("after"):
                assert variables["after"] == "opaque-next-cursor"
                return FakeResponse({"data": {"repository": {"pullRequest": {"reviewThreads": {
                    "nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None},
                }}}}})
            return FakeResponse({"data": {"repository": {"pullRequest": {"reviewThreads": {
                "nodes": [{
                    "id": "PRRT_kw123", "isResolved": False, "isOutdated": True,
                    "path": "src/main.py", "line": 17, "originalLine": 16,
                    "comments": {"nodes": [{
                        "databaseId": 44, "author": {"login": "reviewer"}, "body": "Please fix",
                        "url": "https://github.com/acme/project/pull/12#discussion_r44",
                        "diffHunk": "@@ -1 +1 @@", "replyTo": None,
                    }], "pageInfo": {"hasNextPage": True, "endCursor": "comment-next-cursor"}},
                }],
                "pageInfo": {"hasNextPage": True, "endCursor": "opaque-next-cursor"},
            }}}}})

    with TestClient(app) as client:
        user = register(client, "github-read-expansion@example.com")
        store.save_connection(user["user_id"], "github", "42", "octocat",
                              "own-token", "", ["read:user"], None)
        assert client.post("/api/user/login", json={"email": "github-read-expansion@example.com", "password": PASSWORD}, headers=ORIGIN).status_code == 200
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)

        def call(tool, payload):
            response = execute_mode2_tool(app, user, tool, payload)
            assert response.status_code == 200, response.text
            return response.json()

        issue = call("search_issues", {"query": "is:open bug", "repository": "acme/project"})
        assert issue["data"][0]["number"] == 7
        assert issue["data"][0]["repository"] == "acme/project"
        assert issue["pagination"]["total_count"] == 1
        release = call("list_releases", {"repository": "acme/project"})
        assert release["data"][0]["assets"][0]["name"] == "app.zip"
        tag = call("list_tags", {"repository": "acme/project"})
        assert tag["data"][0]["sha"] == "a" * 40
        runs = call("list_workflow_runs", {"repository": "acme/project", "branch": "main", "status": "completed"})
        assert runs["data"][0]["conclusion"] == "success"
        assert runs["pagination"]["has_more"] is True
        assert runs["pagination"]["total_count"] == 1
        jobs = call("list_workflow_jobs", {"repository": "acme/project", "run_id": 987654321})
        assert jobs["data"][0]["steps"][0]["name"] == "pytest"
        threads = call("list_pull_review_threads", {"repository": "acme/project", "pull_number": 12})
        assert threads["data"][0]["resolved"] is False
        assert threads["data"][0]["comments"][0]["id"] == 44
        assert threads["data"][0]["comments_truncated"] is True
        assert threads["data"][0]["comments_next_cursor"] == "comment-next-cursor"
        assert threads["pagination"]["next_cursor"] == "opaque-next-cursor"
        assert threads["pagination"]["per_page"] == 10
        threads_next = call("list_pull_review_threads", {
            "repository": "acme/project", "pull_number": 12, "cursor": "opaque-next-cursor",
        })
        assert threads_next["pagination"]["has_more"] is False
        assert calls[-1][2]["variables"]["after"] == "opaque-next-cursor"
        comment_page = call("list_pull_review_thread_comments", {
            "repository": "acme/project", "pull_number": 12,
            "thread_id": threads["data"][0]["thread_id"],
            "cursor": threads["data"][0]["comments_next_cursor"],
        })
        assert comment_page["data"][0]["comments"][0]["id"] == 45
        assert comment_page["data"][0]["comments"][0]["in_reply_to_id"] == 44
        assert comment_page["pagination"]["has_more"] is False
        assert comment_page["pagination"]["per_page"] == 8
        wrong_parent = client.post(
            "/api/user/plugins/github/tools/list_pull_review_thread_comments",
            headers=ORIGIN,
            json={"repository": "acme/project", "pull_number": 13,
                  "thread_id": "PRRT_kw123", "cursor": "comment-next-cursor"},
        )
        assert wrong_parent.status_code == 404

        for tool, payload in [
            ("search_issues", {"query": "is:open bug repo:other/project", "repository": "acme/project"}),
            ("list_workflow_runs", {"repository": "acme/project", "status": "invalid"}),
            ("list_workflow_runs", {"repository": "acme/project", "status": []}),
            ("list_workflow_jobs", {"repository": "acme/project", "run_id": True}),
            ("list_pull_review_threads", {"repository": "acme/project", "pull_number": 12, "cursor": "bad\nvalue"}),
            ("list_pull_review_thread_comments", {"repository": "acme/project", "pull_number": 12, "thread_id": "PRRT_kw123"}),
            ("list_pull_review_thread_comments", {"repository": "acme/project", "pull_number": 12, "thread_id": "bad\nthread", "cursor": "cursor"}),
        ]:
            response = execute_mode2_tool(app, user, tool, payload)
            assert response.status_code == 422, response.text
        assert len(calls) == 9


def test_stale_tab_cannot_access_replacement_accounts_plugins(tmp_path: Path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        old = register(client, "plugin-stale-tab@example.com")
        client.cookies.clear()
        new = register(client, "plugin-replacement@example.com")
        assert old["user_id"] != new["user_id"]
        headers = {**ORIGIN, "X-Chat2API-User-ID": old["user_id"]}
        assert client.get("/api/user/plugins", headers=headers).status_code == 409
        assert client.post("/api/user/plugins/github/disconnect", headers=headers, json={}).status_code == 409
        assert client.post("/api/user/plugins/github/tools/search_repositories",
                           headers=headers, json={"query":"test"}).status_code == 409
        assert client.get("/api/user/plugins", headers={
            "X-Chat2API-User-ID": new["user_id"]
        }).status_code == 200

def test_leased_plugin_tool_response_is_committed_before_http_ack(tmp_path: Path, monkeypatch):
    from app.web_chat_conversations_v1 import install_web_chat_conversations_v1

    app = make_app(tmp_path)
    install_web_chat_conversations_v1(app)
    oauth = app.state.plugin_oauth_store
    oauth.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    calls = []
    class FakeResponse:
        status_code = 200

        headers = {}
        def raise_for_status(self): pass
        def json(self):
            return {"items": [{"full_name":"owner/repo", "html_url":"https://github.com/owner/repo",
                               "description":"full result"}]}
    class FakeClient:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def get(self, url, **kwargs):
            calls.append(url)
            return FakeResponse()
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeClient)
    with TestClient(app) as client:
        user = register(client, "plugin-durable@example.com")
        uid = user["user_id"]
        oauth.save_connection(uid, "github", "42", "octocat", "token", "", ["read:user"], None)
        store = app.state.web_chat_conversations
        cid, mid, holder = "c2a_durable_plugin_123", "message_assistant_01", "holder_first"
        assert store.plugin_task(uid, cid, mid, "claim", holder)["granted"]
        args = {"query":"repo"}
        checkpoint = {"rounds":36,"tool_calls":35,"tool_events":[],"tool_event_limit":36,
                      "plan":{"request_id":"req_plugin_plan_123","model":"gpt-6",
                              "start_tool_calls":35,"calls":[{"name":"github.search_repositories","arguments":args}]}}
        assert store.plugin_task(uid,cid,mid,"checkpoint",holder,checkpoint)["granted"]
        headers = {**ORIGIN,"X-Chat2API-Plugin-Conversation":cid,
                   "X-Chat2API-Plugin-Message":mid,"X-Chat2API-Plugin-Holder":holder,
                   "X-Chat2API-Plugin-Round":"36"}
        url = "/api/user/plugins/github/tools/search_repositories"
        result = client.post(url,json=args,headers=headers)
        assert result.status_code == 200, result.text
        assert result.json()["data"][0]["description"] == "full result"
        assert store.plugin_result(uid,cid,mid,holder,36,"github.search_repositories",args)["result"]["body"] == result.json()
        assert client.post(url,json=args,headers=headers).json() == result.json()
        assert len(calls) == 1
        assert client.post(url,json={"query":"unplanned"},headers=headers).status_code == 409
        assert client.post(url,json=args,headers={**headers,"X-Chat2API-Plugin-Holder":"stale_holder"}).status_code == 409
        assert len(calls) == 1
        oauth.disconnect(uid,"github")
        assert client.post(url,json=args,headers=headers).status_code == 409



def test_leased_plugin_tool_retries_transient_rate_limit_without_caching_failure(tmp_path: Path, monkeypatch):
    from app.web_chat_conversations_v1 import install_web_chat_conversations_v1

    app = make_app(tmp_path)
    install_web_chat_conversations_v1(app)
    oauth = app.state.plugin_oauth_store
    oauth.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    calls = []

    class RateLimitedResponse:
        status_code = 403
        headers = {"Retry-After": "17", "X-RateLimit-Remaining": "10"}

        def __init__(self, url):
            self.url = url

        def json(self):
            return {"message": "You have exceeded a secondary rate limit."}

        def raise_for_status(self):
            request = httpx.Request("GET", self.url)
            response = httpx.Response(
                403, headers=self.headers, json=self.json(), request=request,
            )
            raise httpx.HTTPStatusError(
                "secondary rate limit", request=request, response=response,
            )

    class SuccessResponse:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            return None

        def json(self):
            return {"items": [{
                "full_name": "acme/project",
                "html_url": "https://github.com/acme/project",
                "description": "recovered after rate limit",
            }]}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            calls.append(url)
            return RateLimitedResponse(url) if len(calls) == 1 else SuccessResponse()

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeClient)
    with TestClient(app) as client:
        user = register(client, "plugin-durable-rate-limit@example.com")
        uid = user["user_id"]
        oauth.save_connection(uid, "github", "42", "octocat", "token", "", ["read:user"], None)
        login = client.post(
            "/api/user/login",
            json={"email": "plugin-durable-rate-limit@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        store = app.state.web_chat_conversations
        cid, mid, holder = "c2a_durable_rate_limit_123", "message_assistant_02", "holder_rate_limit"
        assert store.plugin_task(uid, cid, mid, "claim", holder)["granted"]
        args = {"query": "chat2api"}
        checkpoint = {
            "rounds": 36, "tool_calls": 35, "tool_events": [], "tool_event_limit": 36,
            "plan": {
                "request_id": "req_plugin_plan_rate_limit", "model": "gpt-6",
                "start_tool_calls": 35,
                "calls": [{"name": "github.search_repositories", "arguments": args}],
            },
        }
        assert store.plugin_task(uid, cid, mid, "checkpoint", holder, checkpoint)["granted"]
        headers = {
            **ORIGIN,
            "X-Chat2API-Plugin-Conversation": cid,
            "X-Chat2API-Plugin-Message": mid,
            "X-Chat2API-Plugin-Holder": holder,
            "X-Chat2API-Plugin-Round": "36",
        }
        url = "/api/user/plugins/github/tools/search_repositories"

        limited = client.post(url, json=args, headers=headers)
        assert limited.status_code == 429, limited.text
        assert limited.headers.get("Retry-After") == "17"
        assert "17 秒" in limited.json()["detail"]
        assert len(calls) == 1

        retried = client.post(url, json=args, headers=headers)
        assert retried.status_code == 200, retried.text
        assert retried.json()["data"][0]["full_name"] == "acme/project"
        assert len(calls) == 2

        saved = store.plugin_result(uid, cid, mid, holder, 36, "github.search_repositories", args)["result"]
        assert saved["status"] == 200
        assert saved["body"] == retried.json()
        replay = client.post(url, json=args, headers=headers)
        assert replay.status_code == 200
        assert replay.json() == retried.json()
        assert len(calls) == 2


def test_leased_plugin_tool_waits_for_existing_durable_result_after_browser_retry(tmp_path: Path, monkeypatch):
    from app.web_chat_conversations_v1 import install_web_chat_conversations_v1

    original_asyncio_sleep = asyncio.sleep
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr("app.plugin_connections_v1._plugin_sleep", no_sleep)
    assert asyncio.sleep is original_asyncio_sleep
    app = make_app(tmp_path)
    install_web_chat_conversations_v1(app)
    oauth = app.state.plugin_oauth_store
    oauth.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)

    with TestClient(app) as client:
        user = register(client, "plugin-durable-inflight@example.com")
        uid = user["user_id"]
        oauth.save_connection(uid, "github", "42", "octocat", "token", "", ["read:user"], None)
        login = client.post(
            "/api/user/login",
            json={"email": "plugin-durable-inflight@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        store = app.state.web_chat_conversations
        cid, mid, holder = "c2a_durable_inflight_123", "message_assistant_03", "holder_inflight"
        assert store.plugin_task(uid, cid, mid, "claim", holder)["granted"]
        args = {"query": "chat2api"}
        checkpoint = {
            "rounds": 36, "tool_calls": 35, "tool_events": [], "tool_event_limit": 36,
            "plan": {
                "request_id": "req_plugin_plan_inflight", "model": "gpt-6",
                "start_tool_calls": 35,
                "calls": [{"name": "github.search_repositories", "arguments": args}],
            },
        }
        assert store.plugin_task(uid, cid, mid, "checkpoint", holder, checkpoint)["granted"]
        assert store.plugin_result(uid, cid, mid, holder, 36, "github.search_repositories", args)["state"] == "claimed"

        binding = plugin_connection_binding(oauth, uid, "github")
        saved_body = {
            "provider": "github", "tool": "search_repositories",
            "data": [{"full_name": "acme/project", "url": "https://github.com/acme/project"}],
        }
        saved_result = {
            "status": 200, "body": saved_body, "connection_binding": binding,
        }
        poll_count = 0

        def delayed_result(*call_args, **kwargs):
            nonlocal poll_count
            poll_count += 1
            return {"state": "running"} if poll_count == 1 else {
                "state": "completed", "result": saved_result,
            }

        monkeypatch.setattr(store, "plugin_result", delayed_result)
        headers = {
            **ORIGIN,
            "X-Chat2API-Plugin-Conversation": cid,
            "X-Chat2API-Plugin-Message": mid,
            "X-Chat2API-Plugin-Holder": holder,
            "X-Chat2API-Plugin-Round": "36",
        }
        response = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=headers, json=args,
        )
        assert response.status_code == 200, response.text
        assert response.json() == saved_body
        assert poll_count == 2


def test_slack_user_oauth_and_read_only_message_tools(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider("slack", enabled=True, client_id="slack-client",
                        client_secret="slack-client-secret", private_repos=False)

    class FakeResponse:
        headers = {}
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    calls = []
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return False
        async def post(self, url, **kwargs):
            calls.append(("POST", url, kwargs))
            if url == "https://slack.com/api/oauth.v2.user.access":
                assert kwargs["data"]["code"] == "slack-code"
                assert "code_verifier" not in kwargs["data"]
                return FakeResponse({
                    "ok": True, "access_token": "xoxp-user-token", "token_type": "user",
                    "expires_in": 3600, "refresh_token": "xoxe-refresh-token",
                    "authed_user": {"id": "U12345678", "scope":
                        "search:read,channels:history,groups:history,im:history,mpim:history"},
                    "team": {"id": "T12345678", "name": "Example Workspace"},
                })
            if url == "https://slack.com/api/auth.test":
                assert kwargs["headers"]["Authorization"] == "Bearer xoxp-user-token"
                return FakeResponse({"ok": True, "user_id": "U12345678", "user": "alice",
                                     "team_id": "T12345678", "team": "Example Workspace"})
            raise AssertionError(url)
        async def get(self, url, **kwargs):
            calls.append(("GET", url, kwargs))
            assert kwargs["headers"]["Authorization"] == "Bearer xoxp-user-token"
            if url == "https://slack.com/api/search.messages":
                assert kwargs["params"]["query"] == "release decision"
                return FakeResponse({"ok": True, "messages": {
                    "matches": [{
                        "channel": {"id": "C12345678", "name": "engineering"},
                        "text": "Release is approved for Friday", "user": "U87654321",
                        "username": "bob", "ts": "1730000000.000001",
                        "thread_ts": "1730000000.000001", "reply_count": 1,
                        "permalink": "https://example.slack.com/archives/C12345678/p1730000000000001",
                    }],
                    "pagination": {"page": 1, "page_count": 1, "total_count": 1},
                }})
            if url == "https://slack.com/api/conversations.replies":
                assert kwargs["params"]["channel"] == "C12345678"
                assert kwargs["params"]["ts"] == "1730000000.000001"
                assert kwargs["params"]["cursor"] == "reply-cursor"
                return FakeResponse({"ok": True, "messages": [
                    {"user": "U87654321", "text": "Release is approved", "ts": "1730000000.000001",
                     "thread_ts": "1730000000.000001", "reply_count": 1},
                    {"user": "U12345678", "text": "Acknowledged", "ts": "1730000001.000002",
                     "thread_ts": "1730000000.000001"},
                ], "response_metadata": {"next_cursor": "next-reply-cursor"}})
            raise AssertionError(url)

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "slack-readonly@example.com")
        started = client.get("/api/user/plugins/oauth/slack/start", follow_redirects=False)
        assert started.status_code == 303
        auth_params = parse_qs(urlsplit(started.headers["location"]).query)
        requested = auth_params["user_scope"][0].split(",")
        assert "search:read" in requested
        assert "channels:history" in requested and "groups:history" in requested
        assert "chat:write" not in requested and "channels:write" not in requested
        assert "scope" not in auth_params
        assert "code_challenge" not in auth_params
        callback = client.get("/api/user/plugins/oauth/slack/callback",
                              params={"state": auth_params["state"][0], "code": "slack-code"},
                              follow_redirects=False)
        assert callback.status_code == 303
        connection = store.connection(user["user_id"], "slack")
        assert connection["access_token"] == "xoxp-user-token"
        assert connection["provider_subject"] == "T12345678:U12345678"
        assert "search:read" in connection["scopes"]

        search = client.post("/api/user/plugins/slack/tools/search_messages",
                             headers=ORIGIN, json={"query": "release decision", "page": 1})
        assert search.status_code == 200, search.text
        assert search.json()["data"][0]["channel"] == "engineering"
        assert search.json()["pagination"]["total_count"] == 1

        thread = client.post("/api/user/plugins/slack/tools/get_thread",
                             headers=ORIGIN, json={"channel": "C12345678",
                                                   "ts": "1730000000.000001",
                                                   "cursor": "reply-cursor"})
        assert thread.status_code == 200, thread.text
        assert thread.json()["data"][1]["text"] == "Acknowledged"
        assert thread.json()["pagination"]["next_cursor"] == "next-reply-cursor"

        write_attempt = client.post("/api/user/plugins/slack/tools/chat_postMessage",
                                    headers=ORIGIN, json={"channel": "C12345678", "text": "hello"})
        assert write_attempt.status_code == 404
        assert len([call for call in calls if call[0] == "GET"]) == 2


def test_slack_thread_scope_gate_is_conversation_specific():
    from app.plugin_connections_v1 import _slack_missing_scopes

    assert _slack_missing_scopes("search_messages", ["search:read"]) == []
    assert _slack_missing_scopes("get_thread", ["channels:history"], "C12345678") == []
    assert _slack_missing_scopes("get_thread", ["im:history"], "D12345678") == []
    assert _slack_missing_scopes("get_thread", ["groups:history"], "G12345678") == []
    assert _slack_missing_scopes("get_thread", ["channels:history"], "D12345678") == ["im:history"]




def test_github_actions_job_and_step_logs_follow_only_trusted_redirects_and_bound_output(tmp_path: Path, monkeypatch):
    from app.plugin_connections_v1 import _github_download_url, _github_log_excerpt

    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user = register(client, "github-actions-logs@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "github-actions-token", "", ["read:user"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-actions-logs@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        log_text = "\n".join(
            [f"line {index}: normal output" for index in range(120)]
            + ["Traceback (most recent call last):", "AssertionError: expected green build"]
            + [f"tail {index}" for index in range(10)]
        )
        calls = []
        class ApiResponse:
            status_code = 302
            headers = {"Location": "https://pipelines.actions.githubusercontent.com/signed/job-log"}
            def raise_for_status(self):
                return None

        class DownloadResponse:
            status_code = 200
            def raise_for_status(self):
                return None
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def aiter_bytes(self):
                yield log_text.encode("utf-8")

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def get(self, url, **kwargs):
                calls.append(("get",url,kwargs))
                assert url.endswith("/actions/jobs/987654/logs") or url.endswith("/actions/jobs/987654/steps/3/logs")
                assert kwargs["headers"]["Authorization"] == "Bearer github-actions-token"
                return ApiResponse()
            def stream(self, method, url, **kwargs):
                calls.append(("stream",method,url,kwargs))
                assert method == "GET"
                assert "Authorization" not in kwargs.get("headers",{})
                return DownloadResponse()

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        job = client.post(
            "/api/user/plugins/github/tools/get_workflow_job_logs",
            headers=ORIGIN,
            json={"repository":"owner/repo","run_id":123456,"job_id":987654},
        )
        assert job.status_code == 200, job.text
        row = job.json()["data"][0]
        assert "AssertionError: expected green build" in row["log_excerpt"]
        assert row["line_count"] == 132
        assert row["url"].endswith("/actions/runs/123456/job/987654")
        assert calls[0][1].endswith("/actions/jobs/987654/logs")
        assert calls[1][2] == "https://pipelines.actions.githubusercontent.com/signed/job-log"

        step = client.post(
            "/api/user/plugins/github/tools/get_workflow_step_logs",
            headers=ORIGIN,
            json={"repository":"owner/repo","run_id":123456,"job_id":987654,"step_number":3},
        )
        assert step.status_code == 200, step.text
        assert calls[2][1].endswith("/actions/jobs/987654/steps/3/logs")

        with pytest.raises(Exception):
            _github_download_url("https://evil.example/logs", "https://api.github.com/repos/owner/repo")
        excerpt, markers, line_count, truncated = _github_log_excerpt("x" * 30000, limit=1000)
        assert len(excerpt) <= 1000 and truncated and line_count == 1



def test_github_secondary_rate_limit_returns_retryable_429_without_disconnecting(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user = register(client, "github-secondary-rate@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "github-rate-token", "", ["read:user"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-secondary-rate@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        class RateLimitedResponse:
            status_code = 403
            headers = {"Retry-After": "17", "X-RateLimit-Remaining": "10"}
            def __init__(self, url: str):
                self.url = url
            def raise_for_status(self):
                request = httpx.Request("GET", self.url)
                response = httpx.Response(
                    403, headers=self.headers,
                    json={"message":"You have exceeded a secondary rate limit."},
                    request=request,
                )
                raise httpx.HTTPStatusError("secondary rate limit", request=request, response=response)
            def json(self):
                return {"message":"You have exceeded a secondary rate limit."}

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def get(self, url, **kwargs):
                return RateLimitedResponse(url)

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        response = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN, json={"query":"chat2api"},
        )
        assert response.status_code == 429
        assert "17 秒" in response.json()["detail"]
        assert store.connection(user["user_id"], "github") is not None



def test_github_artifacts_pr_file_patch_and_commit_compare_are_read_only_and_paginated(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store = app.state.plugin_oauth_store
    store.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    calls = []

    class FakeResponse:
        def __init__(self, payload, headers=None, status_code=200):
            self.payload, self.headers, self.status_code = payload, headers or {}, status_code
        def raise_for_status(self):
            if self.status_code >= 400:
                request = httpx.Request("GET", "https://api.github.com/mock")
                raise httpx.HTTPStatusError("mock", request=request,
                    response=httpx.Response(self.status_code, request=request))
        def json(self):
            return self.payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            assert kwargs["headers"]["Authorization"] == "Bearer own-token"
            calls.append((url, kwargs.get("params")))
            if url.endswith("/actions/runs/987654321/artifacts"):
                return FakeResponse({"total_count":1,"artifacts":[{
                    "id":765,"name":"windows-x64.zip","size_in_bytes":1048576,
                    "expired":False,"created_at":"2026-12-03T10:00:00Z","expires_at":"2027-01-02T10:00:00Z",
                }]})
            if url.endswith("/pulls/12") and "/files" not in url:
                return FakeResponse({"number":12,"base":{"sha":"a"*40},"head":{"sha":"b"*40}})
            if url.endswith("/pulls/12/files"):
                params=kwargs.get("params") or {}
                if params.get("per_page")==30:
                    if params["page"]==1:
                        return FakeResponse([{
                            "filename":"src/feature.py","previous_filename":None,"status":"modified",
                            "additions":2,"deletions":1,"changes":3,"sha":"c"*40,
                        },{
                            "filename":"src/no-patch.py","previous_filename":None,"status":"modified",
                            "additions":1,"deletions":1,"changes":2,"sha":"d"*40,
                        }], {"Link": '<https://api.github.com/repos/acme/project/pulls/12/files?page=2>; rel="next"'})
                    if params["page"]==2:
                        return FakeResponse([{
                            "filename":"src/deep.py","previous_filename":None,"status":"modified",
                            "additions":1,"deletions":1,"changes":2,"sha":"e"*40,
                        }])
                if params.get("per_page")==100:
                    page=params["page"]
                    if page==1:
                        return FakeResponse([{
                            "filename":"src/feature.py","previous_filename":None,"status":"modified",
                            "additions":2,"deletions":1,"changes":3,"sha":"c"*40,
                            "patch":"@@ -1 +1,2 @@\n-old\n+new\n+extra\n",
                        },{
                            "filename":"src/no-patch.py","previous_filename":None,"status":"modified",
                            "additions":1,"deletions":1,"changes":2,"sha":"d"*40,
                        }], {"Link": '<https://api.github.com/repos/acme/project/pulls/12/files?page=2>; rel="next"'})
                    if page in {2,3}:
                        return FakeResponse([], {"Link": f'<https://api.github.com/repos/acme/project/pulls/12/files?page={page+1}>; rel="next"'})
                    if page==4:
                        return FakeResponse([{
                            "filename":"src/deep.py","previous_filename":None,"status":"modified",
                            "additions":1,"deletions":1,"changes":2,"sha":"e"*40,
                            "patch":"@@ -1 +1 @@\n-old\n+deep\n",
                        }])
                return FakeResponse([{
                    "filename":"src/feature.py","previous_filename":None,"status":"modified",
                    "additions":2,"deletions":1,"changes":3,"sha":"c"*40,
                    "patch":"@@ -1 +1,2 @@\n-old\n+new\n+extra\n",
                    "html_url":"https://github.com/acme/project/pull/12/files",
                },{
                    "filename":"src/no-patch.py","previous_filename":None,"status":"modified",
                    "additions":1,"deletions":1,"changes":2,"sha":"d"*40,
                    "html_url":"https://github.com/acme/project/pull/12/files",
                }])
            if url.endswith("/contents/src/no-patch.py"):
                ref=kwargs["params"]["ref"]
                value="old\n" if ref=="a"*40 else "new\n"
                return FakeResponse({"size":len(value),"content":base64.b64encode(value.encode()).decode()})
            if "/compare/main...feature%2Fpatch" in url or "/compare/main...feature/patch" in url:
                page=(kwargs.get("params") or {}).get("page",1)
                return FakeResponse({
                    "status":"ahead","ahead_by":2,"behind_by":0,"total_commits":2,
                    "merge_base_commit":{"sha":"a"*40},
                    "commits":[{"sha":"b"*40,"commit":{"message":"Add feature"},"html_url":"https://github.com/acme/project/commit/"+"b"*40}],
                    "files":[{"filename":f"src/module-{index}.py","status":"modified","additions":2,"deletions":1,"changes":3,"patch":"@@ -1 +1 @@\n-old\n+new\n"} for index in range(25)] if page==1 else [],
                }, {"Link": '<https://api.github.com/next>; rel="next"'} if page==1 else {})
            raise AssertionError(url)

    with TestClient(app) as client:
        user = register(client, "github-artifact-review@example.com")
        store.save_connection(user["user_id"], "github", "42", "octocat",
                              "own-token", "", ["read:user"], None)
        assert client.post("/api/user/login", json={"email":"github-artifact-review@example.com","password":PASSWORD},headers=ORIGIN).status_code == 200
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)

        def call(tool, payload):
            response = execute_mode2_tool(app, user, tool, payload)
            assert response.status_code == 200, response.text
            return response.json()

        artifacts=call("list_workflow_run_artifacts",{"repository":"acme/project","run_id":987654321})
        artifact=artifacts["data"][0]
        assert (artifact["artifact_id"],artifact["name"],artifact["size_in_bytes"]) == (765,"windows-x64.zip",1048576)
        assert artifact["expires_at"] == "2027-01-02T10:00:00Z"
        assert artifacts["pagination"]["per_page"] == 20

        files=call("get_pull_request_files",{"repository":"acme/project","pull_number":12})
        assert files["data"][0]["filename"] == "src/feature.py"
        assert files["pagination"]["per_page"] == 30
        assert files["pagination"]["has_more"] is True
        files_next=call("get_pull_request_files",{"repository":"acme/project","pull_number":12,"page":2})
        assert files_next["data"][0]["filename"] == "src/deep.py"
        assert files_next["pagination"]["has_more"] is False
        patch=call("get_pull_request_file_patch",{"repository":"acme/project","pull_number":12,"path":"src/feature.py"})
        assert "extra" in patch["data"][0]["patch"]
        assert patch["data"][0]["patch_source"] == "github"
        assert patch["data"][0]["patch_available"] is True
        reconstructed=call("get_pull_request_file_patch",{"repository":"acme/project","pull_number":12,"path":"src/no-patch.py"})
        assert reconstructed["data"][0]["patch_source"] == "reconstructed"
        assert "-old" in reconstructed["data"][0]["patch"] and "+new" in reconstructed["data"][0]["patch"]
        deep=call("get_pull_request_file_patch",{"repository":"acme/project","pull_number":12,"path":"src/deep.py"})
        assert deep["data"][0]["filename"] == "src/deep.py"
        assert deep["data"][0]["patch_source"] == "github"
        assert sum(1 for url,params in calls if url.endswith("/pulls/12/files") and params and params.get("per_page")==100) == 6

        compared=call("compare_commits",{"repository":"acme/project","base":"main","head":"feature/patch"})
        row=compared["data"][0]
        assert (row["ahead_by"],row["behind_by"],row["total_commits"]) == (2,0,2)
        assert row["files"][0]["filename"] == "src/module-0.py"
        assert len(row["files"]) == 20
        assert row["files_has_more"] is True and row["next_file_offset"] == 20
        assert row["files_only_on_first_page"] is True
        assert row["files_available_on_this_page"] is True
        assert calls[-1][1] == {"per_page":100,"page":1}
        compared_tail=call("compare_commits",{"repository":"acme/project","base":"main","head":"feature/patch","file_offset":20})
        assert len(compared_tail["data"][0]["files"]) == 5
        assert compared_tail["data"][0]["files"][0]["filename"] == "src/module-20.py"
        assert compared_tail["data"][0]["files_has_more"] is False
        compared_next=call("compare_commits",{"repository":"acme/project","base":"main","head":"feature/patch","page":2})
        assert compared_next["data"][0]["files_available_on_this_page"] is False
        assert compared_next["data"][0]["files_returned_by_github"] is None

        for tool,payload in [
            ("get_pull_request_file_patch",{"repository":"acme/project","pull_number":12,"path":"../secret"}),
            ("get_pull_request_file_patch",{"repository":"acme/project","pull_number":12,"path":"src/feature.py","offset":-1}),
            ("compare_commits",{"repository":"acme/project","base":"main","head":"main"}),
            ("compare_commits",{"repository":"acme/project","base":"main","head":"feature/patch","file_offset":1}),
            ("list_workflow_run_artifacts",{"repository":"acme/project","run_id":True}),
        ]:
            response=execute_mode2_tool(app, user, tool, payload)
            assert response.status_code == 422, response.text



def test_github_read_retry_retries_transient_status_and_timeout(tmp_path: Path, monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr("app.plugin_connections_v1._plugin_sleep", no_sleep)
    class Response:
        def __init__(self, status):
            self.status_code=status
            self.headers={}
        def json(self):
            return {}
    class FakeClient:
        def __init__(self):
            self.calls=0
        async def get(self, url, **kwargs):
            self.calls+=1
            if self.calls==1:
                raise httpx.ReadTimeout("transient timeout")
            if self.calls==2:
                return Response(503)
            return Response(200)
    fake=FakeClient()
    response=asyncio.run(_github_request_with_retry(fake,"GET","https://api.github.com/repos/acme/project"))
    assert response.status_code == 200
    assert fake.calls == 3

    class RateLimitResponse:
        def __init__(self,status,headers=None,payload=None):
            self.status_code=status
            self.headers=headers or {}
            self.payload=payload or {}
        def json(self):
            return self.payload
    class RateLimitClient:
        def __init__(self):
            self.calls=0
        async def get(self,url,**kwargs):
            self.calls+=1
            if self.calls==1:
                return RateLimitResponse(429,{"Retry-After":"0"},{"message":"secondary rate limit"})
            if self.calls==2:
                return RateLimitResponse(403,{"Retry-After":"0"},{"message":"API rate limit exceeded"})
            return RateLimitResponse(200)
    rate_limited=RateLimitClient()
    recovered=asyncio.run(_github_request_with_retry(rate_limited,"GET","https://api.github.com/repos/acme/project"))
    assert recovered.status_code==200
    assert rate_limited.calls==3

    class ForbiddenClient:
        def __init__(self):
            self.calls=0
        async def get(self,url,**kwargs):
            self.calls+=1
            return RateLimitResponse(403,{},{"message":"Resource not accessible by integration"})
    forbidden=ForbiddenClient()
    forbidden_response=asyncio.run(_github_request_with_retry(forbidden,"GET","https://api.github.com/repos/acme/project"))
    assert forbidden_response.status_code==403
    assert forbidden.calls==1
    with pytest.raises(ValueError,match="read request"):
        asyncio.run(_github_request_with_retry(fake,"POST","https://api.github.com/repos/acme/project"))


def test_github_401_forces_refresh_before_marking_connection_invalid(tmp_path: Path, monkeypatch):
    app=make_app(tmp_path)
    store: PluginOAuthStore=app.state.plugin_oauth_store
    store.save_provider("github",enabled=True,client_id="gh-client",
                        client_secret="gh-secret",private_repos=False)
    with TestClient(app) as client:
        user=register(client,"github-refresh-after-401@example.com")
        store.save_connection(user["user_id"],"github","42","octocat",
                              "stale-token","refresh-token",["read:user"],int(time.time())+3600)
        login=client.post("/api/user/login",json={"email":"github-refresh-after-401@example.com",
            "password":PASSWORD},headers=ORIGIN)
        assert login.status_code==200
        calls=[]
        class Response:
            def __init__(self,status,payload=None):
                self.status_code=status
                self.payload=payload or {}
                self.headers={}
            def json(self):
                return self.payload
            def raise_for_status(self):
                if self.status_code>=400:
                    request=httpx.Request("GET","https://api.github.com/mock")
                    raise httpx.HTTPStatusError("mock",request=request,
                        response=httpx.Response(self.status_code,request=request))
        class FakeAsyncClient:
            def __init__(self,*args,**kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self,*args):
                return False
            async def post(self,url,**kwargs):
                calls.append(("post",url))
                assert kwargs["data"]["grant_type"]=="refresh_token"
                return Response(200,{"access_token":"fresh-token","refresh_token":"fresh-refresh","expires_in":3600})
            async def get(self,url,**kwargs):
                token=kwargs["headers"]["Authorization"]
                calls.append(("get",token))
                if token=="Bearer stale-token":
                    return Response(401,{"message":"Bad credentials"})
                assert token=="Bearer fresh-token"
                return Response(200,{"items":[{"full_name":"acme/project","html_url":"https://github.com/acme/project"}],"total_count":1})
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient",FakeAsyncClient)
        response=client.post("/api/user/plugins/github/tools/search_repositories",headers=ORIGIN,
                             json={"query":"acme/project"})
        assert response.status_code==200,response.text
        assert [kind for kind,_ in calls]==["get","post","get"]
        assert store.connection(user["user_id"],"github")["access_token"]=="fresh-token"



def test_github_primary_rate_limit_retries_when_reset_is_imminent(monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr("app.plugin_connections_v1._plugin_sleep", no_sleep)
    class Response:
        def __init__(self,status,headers=None,payload=None):
            self.status_code=status
            self.headers=headers or {}
            self.payload=payload or {}
        def json(self):
            return self.payload
    class FakeClient:
        def __init__(self):
            self.calls=0
        async def get(self,url,**kwargs):
            self.calls+=1
            if self.calls==1:
                return Response(403,{"X-RateLimit-Remaining":"0","X-RateLimit-Reset":str(int(time.time())+1)},
                                {"message":"API rate limit exceeded"})
            return Response(200)
    fake=FakeClient()
    response=asyncio.run(_github_request_with_retry(fake,"GET","https://api.github.com/repos/acme/project"))
    assert response.status_code == 200
    assert fake.calls == 2



def test_github_concurrent_401s_share_one_rotating_refresh_token(tmp_path: Path, monkeypatch):
    app=make_app(tmp_path)
    store: PluginOAuthStore=app.state.plugin_oauth_store
    store.save_provider("github",enabled=True,client_id="gh-client",
                        client_secret="gh-secret",private_repos=False)
    original_async_client=httpx.AsyncClient
    with TestClient(app) as client:
        user=register(client,"github-concurrent-refresh@example.com")
        store.save_connection(user["user_id"],"github","42","octocat",
                              "stale-token","rotating-refresh",["read:user"],int(time.time())+3600)
        assert client.post("/api/user/login",json={"email":"github-concurrent-refresh@example.com",
            "password":PASSWORD},headers=ORIGIN).status_code==200
        refresh_calls=[]
        class Response:
            def __init__(self,status,payload=None):
                self.status_code=status
                self.payload=payload or {}
                self.headers={}
            def json(self):
                return self.payload
            def raise_for_status(self):
                if self.status_code>=400:
                    request=httpx.Request("GET","https://api.github.com/mock")
                    raise httpx.HTTPStatusError("mock",request=request,
                        response=httpx.Response(self.status_code,request=request))
        class FakeAsyncClient:
            def __init__(self,*args,**kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self,*args):
                return False
            async def post(self,url,**kwargs):
                refresh_calls.append(url)
                await asyncio.sleep(0.03)
                return Response(200,{"access_token":"fresh-token","refresh_token":"fresh-refresh","expires_in":3600})
            async def get(self,url,**kwargs):
                token=kwargs["headers"]["Authorization"]
                if token=="Bearer stale-token":
                    await asyncio.sleep(0.02)
                    return Response(401,{"message":"Bad credentials"})
                assert token=="Bearer fresh-token"
                return Response(200,{"items":[{"full_name":"acme/project","html_url":"https://github.com/acme/project"}],"total_count":1})
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient",FakeAsyncClient)
        async def send_two():
            async with original_async_client(
                transport=httpx.ASGITransport(app=app),base_url="http://testserver",
                cookies=dict(client.cookies),
            ) as web:
                return await asyncio.gather(*[
                    web.post("/api/user/plugins/github/tools/search_repositories",headers=ORIGIN,
                             json={"query":"acme/project"})
                    for _ in range(2)
                ])
        responses=asyncio.run(send_two())
        assert [response.status_code for response in responses]==[200,200]
        assert len(refresh_calls)==1
        assert store.connection(user["user_id"],"github")["refresh_token"]=="fresh-refresh"



def test_github_invalid_grant_keeps_access_token_rotated_by_another_worker(tmp_path: Path, monkeypatch):
    app=make_app(tmp_path)
    store: PluginOAuthStore=app.state.plugin_oauth_store
    store.save_provider("github",enabled=True,client_id="gh-client",
                        client_secret="gh-secret",private_repos=False)
    with TestClient(app) as client:
        user=register(client,"github-cross-worker-refresh@example.com")
        store.save_connection(user["user_id"],"github","42","octocat",
                              "stale-token","old-refresh",["read:user"],int(time.time())+3600)
        assert client.post("/api/user/login",json={"email":"github-cross-worker-refresh@example.com",
            "password":PASSWORD},headers=ORIGIN).status_code==200
        class Response:
            def __init__(self,status,payload=None):
                self.status_code=status
                self.payload=payload or {}
                self.headers={}
            def json(self):
                return self.payload
            def raise_for_status(self):
                if self.status_code>=400:
                    request=httpx.Request("POST","https://github.com/login/oauth/access_token")
                    raise httpx.HTTPStatusError("mock",request=request,
                        response=httpx.Response(self.status_code,request=request))
        class FakeAsyncClient:
            def __init__(self,*args,**kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self,*args):
                return False
            async def post(self,url,**kwargs):
                store.update_access_token(user["user_id"],"github","fresh-token","fresh-refresh",int(time.time())+3600)
                return Response(400,{"error":"invalid_grant"})
            async def get(self,url,**kwargs):
                token=kwargs["headers"]["Authorization"]
                if token=="Bearer stale-token":
                    return Response(401,{"message":"Bad credentials"})
                assert token=="Bearer fresh-token"
                return Response(200,{"items":[{"full_name":"acme/project","html_url":"https://github.com/acme/project"}],"total_count":1})
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient",FakeAsyncClient)
        response=client.post("/api/user/plugins/github/tools/search_repositories",headers=ORIGIN,
                             json={"query":"acme/project"})
        assert response.status_code==200,response.text
        assert store.connection(user["user_id"],"github")["access_token"]=="fresh-token"



def test_github_linked_issue_pagination_preserves_cross_repository_references(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store = app.state.plugin_oauth_store
    store.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    calls = []

    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self.payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            assert url.endswith("/repos/acme/project/pulls/12")
            return FakeResponse({
                "number":12,"title":"Cross repository references","state":"open",
                "html_url":"https://github.com/acme/project/pull/12",
                "head":{"ref":"feature","sha":"b"*40},"base":{"ref":"main","sha":"a"*40},
            })
        async def post(self, url, **kwargs):
            assert url == "https://api.github.com/graphql"
            variables=kwargs["json"]["variables"]
            calls.append(variables)
            if variables.get("after") is None:
                nodes=[{"number":44,"title":"First linked issue","state":"open","url":"https://github.com/acme/shared/issues/44",
                        "repository":{"nameWithOwner":"acme/shared"}}]
                page_info={"hasNextPage":True,"endCursor":"linked-cursor-1"}
            else:
                assert variables["after"] == "linked-cursor-1"
                nodes=[{"number":45,"title":"Second linked issue","state":"closed","url":"https://github.com/acme/other/issues/45",
                        "repository":{"nameWithOwner":"acme/other"}}]
                page_info={"hasNextPage":False,"endCursor":"linked-cursor-2"}
            return FakeResponse({"data":{"repository":{"pullRequest":{
                "closingIssuesReferences":{"nodes":nodes,"pageInfo":page_info}
            }}}})

    with TestClient(app) as client:
        user=register(client,"github-linked-issues@example.com")
        store.save_connection(user["user_id"],"github","42","octocat","own-token","",["read:user"],None)
        login=client.post("/api/user/login",json={"email":"github-linked-issues@example.com","password":PASSWORD},headers=ORIGIN)
        assert login.status_code==200
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient",FakeAsyncClient)

        first=client.post("/api/user/plugins/github/tools/get_pull_request",headers=ORIGIN,
                          json={"repository":"acme/project","pull_number":12})
        assert first.status_code==200,first.text
        pr=first.json()["data"][0]
        assert pr["linked_issues_has_more"] is True
        assert pr["linked_issues_next_cursor"] == "linked-cursor-1"
        assert pr["linked_issue_refs"][0]["repository"] == "acme/shared"

        second=client.post("/api/user/plugins/github/tools/list_pull_request_linked_issues",headers=ORIGIN,
                           json={"repository":"acme/project","pull_number":12,"cursor":pr["linked_issues_next_cursor"]})
        assert second.status_code==200,second.text
        page=second.json()["data"][0]
        assert page["linked_issue_refs"][0]["repository"] == "acme/other"
        assert page["linked_issue_refs"][0]["number"] == 45
        assert page["linked_issues_has_more"] is False
        assert second.json()["pagination"]["has_more"] is False
        assert calls == [
            {"owner":"acme","name":"project","number":12,"after":None},
            {"owner":"acme","name":"project","number":12,"after":"linked-cursor-1"},
        ]


def test_github_concurrent_401_refresh_rotates_token_only_once(tmp_path: Path, monkeypatch):
    app=make_app(tmp_path)
    store: PluginOAuthStore=app.state.plugin_oauth_store
    store.save_provider("github",enabled=True,client_id="gh-client",
                        client_secret="gh-secret",private_repos=False)
    with TestClient(app) as client:
        user=register(client,"github-concurrent-refresh@example.com")
        store.save_connection(user["user_id"],"github","42","octocat",
                              "stale-token","refresh-token",["read:user"],int(time.time())+3600)
        login=client.post("/api/user/login",json={"email":"github-concurrent-refresh@example.com",
            "password":PASSWORD},headers=ORIGIN)
        assert login.status_code==200
        class Response:
            def __init__(self,status,payload=None):
                self.status_code=status
                self.payload=payload or {}
                self.headers={}
            def json(self):
                return self.payload
            def raise_for_status(self):
                if self.status_code>=400:
                    request=httpx.Request("GET","https://api.github.com/mock")
                    raise httpx.HTTPStatusError("mock",request=request,
                        response=httpx.Response(self.status_code,request=request))
        class FakeAsyncClient:
            refresh_calls=0
            def __init__(self,*args,**kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self,*args):
                return False
            async def get(self,url,**kwargs):
                token=kwargs["headers"]["Authorization"]
                if token=="Bearer stale-token":
                    return Response(401,{"message":"Bad credentials"})
                assert token=="Bearer fresh-token"
                return Response(200,{"total_count":1,"items":[{"full_name":"acme/project","html_url":"https://github.com/acme/project"}]})
            async def post(self,url,**kwargs):
                type(self).refresh_calls+=1
                await asyncio.sleep(0.05)
                return Response(200,{"access_token":"fresh-token","refresh_token":"fresh-refresh","expires_in":3600})
        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient",FakeAsyncClient)
        payload={"query":"acme/project"}
        def request():
            return client.post("/api/user/plugins/github/tools/search_repositories",headers=ORIGIN,json=payload)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda _index: request(),range(2)))
        assert all(response.status_code==200 for response in responses),[response.text for response in responses]
        assert FakeAsyncClient.refresh_calls==1
        assert store.connection(user["user_id"],"github")["access_token"]=="fresh-token"

def test_github_review_threads_and_comments_keep_exact_pagination_evidence(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store = app.state.plugin_oauth_store
    store.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    mode = ["valid"]
    calls = []

    class FakeResponse:
        status_code = 200
        headers = {}

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    def comment(index):
        return {
            "databaseId": 1000 + index,
            "author": {"login": "reviewer"},
            "body": f"Review comment {index}",
            "createdAt": "2026-12-04T01:00:00Z",
            "url": f"https://github.com/acme/project/pull/12#discussion_r{index}",
            "diffHunk": "@@ -1 +1 @@",
            "replyTo": None,
        }

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            assert url == "https://api.github.com/graphql"
            query = kwargs["json"]["query"]
            variables = kwargs["json"]["variables"]
            calls.append((query, variables))
            if "reviewThreads(first: 10" in query:
                if mode[0] == "missing-thread-cursor":
                    return FakeResponse({"data": {"repository": {"pullRequest": {
                        "reviewThreads": {"nodes": [], "pageInfo": {
                            "hasNextPage": True, "endCursor": None,
                        }},
                    }}}})
                if variables.get("after") == "thread-cursor-1":
                    return FakeResponse({"data": {"repository": {"pullRequest": {
                        "reviewThreads": {"nodes": [{
                            "id": "PRRT_2", "isResolved": True, "isOutdated": False,
                            "path": "src/other.py", "line": 8, "originalLine": 8,
                            "comments": {"nodes": [comment(2)], "pageInfo": {
                                "hasNextPage": False, "endCursor": None,
                            }},
                        }], "pageInfo": {"hasNextPage": False, "endCursor": None}},
                    }}}})
                return FakeResponse({"data": {"repository": {"pullRequest": {
                    "reviewThreads": {"nodes": [{
                        "id": "PRRT_1", "isResolved": False, "isOutdated": True,
                        "path": "src/auth.py", "line": 42, "originalLine": 40,
                        "comments": {"nodes": [comment(1)], "pageInfo": {
                            "hasNextPage": True, "endCursor": "comment-cursor-1",
                        }},
                    }], "pageInfo": {"hasNextPage": True, "endCursor": "thread-cursor-1"}},
                }}}})
            assert "node(id: $threadId)" in query
            assert variables["threadId"] == "PRRT_1"
            assert variables["after"] == "comment-cursor-1"
            if mode[0] == "missing-comment-cursor":
                page_info = {"hasNextPage": True, "endCursor": None}
                comments = []
            else:
                page_info = {"hasNextPage": True, "endCursor": "comment-cursor-2"}
                comments = [comment(index) for index in range(8)]
            return FakeResponse({"data": {"node": {
                "id": "PRRT_1", "isResolved": False, "isOutdated": True,
                "path": "src/auth.py", "line": 42, "originalLine": 40,
                "pullRequest": {"number": 12, "repository": {"nameWithOwner": "acme/project"}},
                "comments": {"nodes": comments, "pageInfo": page_info},
            }}})

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-review-threads@example.com")
        store.save_connection(user["user_id"], "github", "42", "octocat",
                              "review-thread-token", "", ["read:user"], None)
        login = client.post("/api/user/login", json={
            "email": "github-review-threads@example.com", "password": PASSWORD,
        }, headers=ORIGIN)
        assert login.status_code == 200

        first = client.post(
            "/api/user/plugins/github/tools/list_pull_review_threads",
            headers=ORIGIN, json={"repository": "acme/project", "pull_number": 12},
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        thread = first_body["data"][0]
        assert thread["thread_id"] == "PRRT_1"
        assert thread["resolved"] is False and thread["outdated"] is True
        assert thread["comments"][0]["body"] == "Review comment 1"
        assert thread["comments_truncated"] is True
        assert thread["comments_next_cursor"] == "comment-cursor-1"
        assert first_body["pagination"]["has_more"] is True
        assert first_body["pagination"]["next_cursor"] == "thread-cursor-1"

        comments_page = client.post(
            "/api/user/plugins/github/tools/list_pull_review_thread_comments",
            headers=ORIGIN,
            json={
                "repository": "acme/project", "pull_number": 12,
                "thread_id": "PRRT_1", "cursor": thread["comments_next_cursor"],
            },
        )
        assert comments_page.status_code == 200, comments_page.text
        comments_body = comments_page.json()
        assert len(comments_body["data"][0]["comments"]) == 8
        assert comments_body["data"][0]["comments_truncated"] is True
        assert comments_body["data"][0]["comments_next_cursor"] == "comment-cursor-2"
        assert comments_body["pagination"]["next_cursor"] == "comment-cursor-2"

        second = client.post(
            "/api/user/plugins/github/tools/list_pull_review_threads",
            headers=ORIGIN,
            json={"repository": "acme/project", "pull_number": 12, "cursor": "thread-cursor-1"},
        )
        assert second.status_code == 200, second.text
        assert second.json()["data"][0]["thread_id"] == "PRRT_2"
        assert second.json()["data"][0]["comments_truncated"] is False
        assert second.json()["data"][0]["comments_next_cursor"] is None
        assert second.json()["pagination"]["has_more"] is False
        assert second.json()["pagination"]["next_cursor"] is None
        assert [variables.get("after") for _query, variables in calls[:3]] == [
            None, "comment-cursor-1", "thread-cursor-1",
        ]

        mode[0] = "missing-thread-cursor"
        missing_thread_cursor = client.post(
            "/api/user/plugins/github/tools/list_pull_review_threads",
            headers=ORIGIN, json={"repository": "acme/project", "pull_number": 12},
        )
        assert missing_thread_cursor.status_code == 502

        mode[0] = "missing-comment-cursor"
        missing_comment_cursor = client.post(
            "/api/user/plugins/github/tools/list_pull_review_thread_comments",
            headers=ORIGIN,
            json={
                "repository": "acme/project", "pull_number": 12,
                "thread_id": "PRRT_1", "cursor": "comment-cursor-1",
            },
        )
        assert missing_comment_cursor.status_code == 502


def test_github_list_user_repositories_reads_later_segments_without_rescanning_inventory(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=True)
    with TestClient(app) as client:
        user = register(client, "github-inventory-page@example.com")
        store.save_connection(user["user_id"], "github", "42", "wikia2",
                              "inventory-page-token", "", ["read:user", "repo"], None)

        class FakeResponse:
            status_code = 200
            def __init__(self, payload, headers=None):
                self.payload = payload
                self.headers = headers or {}
            def raise_for_status(self):
                return None
            def json(self):
                return self.payload

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects):
                assert timeout is not None
                assert follow_redirects is False

            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def get(self, url, **kwargs):
                if url == "https://api.github.com/user":
                    return FakeResponse({"id":42,"login":"wikia2"})
                assert url == "https://api.github.com/user/repos"
                assert kwargs["params"]["page"] == 2
                assert kwargs["params"]["affiliation"] == "owner,collaborator,organization_member"
                assert kwargs["params"]["per_page"] == 50
                return FakeResponse([
                    {"full_name":f"wikia2/repo-{index}","private":False,
                     "html_url":f"https://github.com/wikia2/repo-{index}","language":"TypeScript"}
                    for index in range(50,65)
                ])

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        login = client.post("/api/user/login", json={
            "email":"github-inventory-page@example.com","password":PASSWORD,
        }, headers=ORIGIN)
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/list_user_repositories",
            headers=ORIGIN, json={"page":2},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["data"]) == 15
        assert body["data"][0]["full_name"] == "wikia2/repo-50"
        assert body["data"][-1]["full_name"] == "wikia2/repo-64"
        assert body["summary"]["page_only"] is True
        assert body["summary"]["account_login"] == "wikia2"
        assert body["pagination"] == {"page":2,"per_page":50,"has_more":False}
        assert "total_count" not in body["summary"]


def test_github_analyze_user_repositories_extracts_stack_dependencies_and_relationships(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=True)
    with TestClient(app) as client:
        user = register(client, "github-asset-analysis@example.com")
        store.save_connection(user["user_id"], "github", "42", "wikia2",
                              "asset-analysis-token", "", ["read:user", "repo"], None)

        class FakeResponse:
            status_code = 200
            def __init__(self, payload, headers=None):
                self.payload = payload
                self.headers = headers or {}
            def raise_for_status(self):
                return None
            def json(self):
                return self.payload

        manifest_by_repo = {
            "chat2api": '{"name":"chat2api","dependencies":{"next":"14","react":"18","qnbot":"workspace:*"}}',
            "qnbot": '{"name":"qnbot","dependencies":{"react":"18","chat2api":"workspace:*"}}',
        }
        readme_by_repo = {
            "chat2api": "# Chat2API\nRelated project: wikia2/qnbot",
            "qnbot": "# QnBot\nRelated project: wikia2/chat2api",
        }

        class FakeAsyncClient:
            def __init__(self, *, timeout, follow_redirects):
                assert timeout is not None
                assert follow_redirects is False

            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def get(self, url, **kwargs):
                if url == "https://api.github.com/user":
                    return FakeResponse({"id":42,"login":"wikia2"})
                if url == "https://api.github.com/user/repos":
                    assert kwargs["params"]["affiliation"] == "owner,collaborator,organization_member"
                    return FakeResponse([
                        {"full_name":"wikia2/chat2api","private":False,"html_url":"https://github.com/wikia2/chat2api",
                         "default_branch":"main","language":"TypeScript","description":"Chat2API web application"},
                        {"full_name":"wikia2/qnbot","private":False,"html_url":"https://github.com/wikia2/qnbot",
                         "default_branch":"main","language":"TypeScript","description":"QnBot web application"},
                    ])
                parts = url.split("/")
                if url.endswith("/contents"):
                    return FakeResponse([
                        {"name":"README.md","type":"file"},
                        {"name":"package.json","type":"file"},
                        {"name":"Dockerfile","type":"file"},
                    ])
                if url.endswith("/languages"):
                    return FakeResponse({"TypeScript":5000,"JavaScript":200})
                if "/contents/README.md" in url:
                    slug = parts[5]
                    return FakeResponse({"type":"file","content":base64.b64encode(
                        readme_by_repo[slug].encode()
                    ).decode()})
                if "/contents/package.json" in url:
                    slug = parts[5]
                    return FakeResponse({"type":"file","content":base64.b64encode(
                        manifest_by_repo[slug].encode()
                    ).decode()})
                raise AssertionError("Unexpected GitHub API URL: " + url)

        monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
        login = client.post("/api/user/login", json={
            "email":"github-asset-analysis@example.com","password":PASSWORD,
        }, headers=ORIGIN)
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/analyze_user_repositories",
            headers=ORIGIN, json={},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["pagination"] == {"page":1,"per_page":10,"has_more":False}
        assert body["summary"]["repositories_analyzed"] == 2
        assert body["summary"]["affiliation"] == "owner,collaborator,organization_member"
        assert "不递归扫描 monorepo 子目录" in body["summary"]["analysis_scope"]
        by_name = {row["full_name"]:row for row in body["data"]}
        first = by_name["wikia2/chat2api"]
        assert first["project_type"] == "Web 前端 / 全栈应用"
        assert "Next.js" in first["frameworks"] and "React" in first["frameworks"]
        assert {"next","react","qnbot"} <= set(first["dependencies"])
        assert first["internal_dependencies"] == ["wikia2/qnbot"]
        assert "react" in first["shared_dependencies"]
        assert first["related_repositories"] == ["wikia2/qnbot"]
        assert first["analysis_confidence"] == "high"
        assert "asset-analysis-token" not in response.text




def test_github_public_write_authorization_is_explicit_and_scope_limited(tmp_path: Path):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    with TestClient(app) as client:
        user = register(client, "github-public-write-oauth@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "read-only-token", "", ["read:user"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-public-write-oauth@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        catalog = client.get("/api/user/plugins")
        github = next(row for row in catalog.json()["data"] if row["id"] == "github")
        assert github["write_authorization_required"] is True
        assert github["write_authorization_mode"] == "public_repo"
        assert github["write_authorization_url"].endswith("?access=write")

        read_only_start = client.get(
            "/api/user/plugins/oauth/github/start", headers=ORIGIN, follow_redirects=False,
        )
        assert read_only_start.status_code == 303
        read_only_scope = set(parse_qs(urlsplit(read_only_start.headers["location"]).query)["scope"][0].split())
        assert read_only_scope == {"read:user"}

        write_start = client.get(
            "/api/user/plugins/oauth/github/start?access=write",
            headers=ORIGIN, follow_redirects=False,
        )
        assert write_start.status_code == 303
        write_scope = set(parse_qs(urlsplit(write_start.headers["location"]).query)["scope"][0].split())
        assert write_scope == {"read:user", "public_repo"}
        assert "repo" not in write_scope

        store.save_provider(
            "github", enabled=True, client_id="gh-client",
            client_secret="gh-secret", private_repos=True,
        )
        private_write_start = client.get(
            "/api/user/plugins/oauth/github/start?access=write",
            headers=ORIGIN, follow_redirects=False,
        )
        assert private_write_start.status_code == 303
        private_scope = set(parse_qs(urlsplit(private_write_start.headers["location"]).query)["scope"][0].split())
        assert private_scope == {"read:user", "repo"}
        assert "public_repo" not in private_scope
        assert _github_write_scope_available(False, ["read:user","repo"]) is True
        assert _github_write_scope_available(False, ["read:user","public_repo"]) is True
        assert _github_write_scope_available(True, ["read:user","public_repo"]) is True
        assert _github_write_scope_available(True, ["read:user","repo"]) is True


@pytest.mark.parametrize(
    ("private_repos","repository_private","granted_scopes","token_label"),
    [
        (False,False,["read:user","public_repo"],"public"),
        # Enabling private-repository access must not revoke an existing public_repo grant.
        (True,False,["read:user","public_repo"],"public"),
        # A repo scope also authorizes public repositories, even if private access is disabled.
        (False,False,["read:user","repo"],"repo"),
        (True,True,["read:user","repo"],"private"),
    ],
)
def test_github_create_file_uses_repository_specific_oauth_scope_and_checks_push_permission(
    tmp_path: Path, monkeypatch, private_repos: bool, repository_private: bool,
    granted_scopes: list[str], token_label: str,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=private_repos,
    )
    token = "user-a-" + token_label + "-write-token"
    calls = []
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            calls.append(("GET", url, kwargs))
            assert kwargs["headers"]["Authorization"] == "Bearer " + token
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": repository_private, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            if url == "https://api.github.com/repos/acme/project/contents/src/hello.py":
                assert kwargs.get("params") == {"ref": "main"}
                return FakeResponse({
                    "type": "file", "sha": "a" * 40, "size": len("print('hello')\n"),
                    "content": base64.b64encode(b"print('hello')\n").decode("ascii"),
                })
            if url == "https://api.github.com/repos/acme/project/commits/" + "b" * 40:
                return FakeResponse({
                    "sha": "b" * 40,
                    "files": [{"filename": "src/hello.py", "status": "added", "sha": "a" * 40}],
                })
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def put(self, url, **kwargs):
            calls.append(("PUT", url, kwargs))
            assert url == "https://api.github.com/repos/acme/project/contents/src/hello.py"
            assert base64.b64decode(kwargs["json"]["content"]).decode("utf-8") == "print('hello')\n"
            assert kwargs["json"]["message"] == "Add hello script"
            assert kwargs["headers"]["Authorization"] == "Bearer " + token
            return FakeResponse({
                "content": {"sha": "a" * 40},
                "commit": {"sha": "b" * 40},
            })

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user_a = register(client, "github-public-write-a@example.com")
        user_b = register(client, "github-public-write-b@example.com")
        store.save_connection(
            user_a["user_id"], "github", "42", "octocat",
            token, "", granted_scopes, None,
        )
        login_a = client.post(
            "/api/user/login",
            json={"email": "github-public-write-a@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login_a.status_code == 200
        written = execute_mode2_tool(app, user_a, "create_file", {
                "repository": "acme/project", "path": "src/hello.py",
                "content": "print('hello')\n", "message": "Add hello script",
            })
        assert written.status_code == 200, written.text
        row = written.json()["data"][0]
        assert row["operation"] == "created"
        assert row["repository"] == "acme/project"
        assert row["path"] == "src/hello.py"
        assert row["branch"] == "main"
        assert row["commit_sha"] == "b" * 40
        assert row["readback_verified"] is True
        assert token not in written.text
        assert [call[0] for call in calls] == ["GET", "GET", "PUT", "GET", "GET"]

        login_b = client.post(
            "/api/user/login",
            json={"email": "github-public-write-b@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login_b.status_code == 200
        denied = execute_mode2_tool(app, user_b, "create_file", {
                "repository": "acme/project", "path": "src/other.py",
                "content": "print('other')", "message": "Add other script",
            })
        assert denied.status_code == 409
        assert len(calls) == 5


def test_github_file_write_does_not_report_success_when_readback_content_mismatches(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    writes = []
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            if url == "https://api.github.com/repos/acme/project/contents/new.py":
                return FakeResponse({
                    "type": "file", "sha": "c" * 40, "size": 5,
                    "content": base64.b64encode(b"wrong").decode("ascii"),
                })
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def put(self, url, **kwargs):
            writes.append(url)
            return FakeResponse({
                "content": {"sha": "a" * 40},
                "commit": {"sha": "b" * 40},
            })
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-readback-mismatch@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "write-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-readback-mismatch@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, "create_file", {
                "repository": "acme/project", "path": "new.py",
                "content": "right", "message": "Add file",
            })
        assert response.status_code == 409
        assert "回读内容或 Blob SHA 不一致" in response.json()["detail"]
        assert len(writes) == 1


def test_github_file_write_does_not_report_success_when_commit_readback_mismatches(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    writes = []
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload, status_code=200):
            self.payload = payload
            self.status_code = status_code
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            if url == "https://api.github.com/repos/acme/project/contents/new.py":
                return FakeResponse({
                    "type": "file", "sha": "a" * 40,
                    "content": base64.b64encode(b"right").decode("ascii"),
                })
            if url == "https://api.github.com/repos/acme/project/commits/" + "b" * 40:
                return FakeResponse({
                    "sha": "c" * 40,
                    "files": [{"filename": "new.py", "status": "added", "sha": "a" * 40}],
                })
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def put(self, url, **kwargs):
            writes.append(url)
            return FakeResponse({
                "content": {"sha": "a" * 40},
                "commit": {"sha": "b" * 40},
            })
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-commit-readback-mismatch@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "write-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-commit-readback-mismatch@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, "create_file", {
                "repository": "acme/project", "path": "new.py",
                "content": "right", "message": "Add file",
            })
        assert response.status_code == 409
        assert "Commit 回读 SHA 不一致" in response.json()["detail"]
        assert len(writes) == 1




@pytest.mark.parametrize(
    ("private_repo", "push_permission", "private_repos", "granted_scopes", "expected_detail"),
    [
        (False, False, False, ["read:user","public_repo"], "没有 push 权限"),
        (True, True, False, ["read:user","repo"], "不包含该私有仓库"),
        (True, True, True, ["read:user","public_repo"], "不包含该私有仓库"),
        (False, True, False, ["read:user"], "公开仓库写入需要 public_repo 或 repo Scope"),
    ],
)
def test_github_write_fails_closed_for_private_scope_or_missing_push_permission(
    tmp_path: Path, monkeypatch, private_repo: bool, push_permission: bool,
    private_repos: bool, granted_scopes: list[str], expected_detail: str,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=private_repos,
    )
    calls = []
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            calls.append(("GET", url))
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": private_repo, "archived": False, "default_branch": "main",
                    "permissions": {"push": push_permission},
                })
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def put(self, url, **kwargs):
            calls.append(("PUT", url))
            raise AssertionError("Write must not reach GitHub when authorization is insufficient")
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-write-denied@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "public-only-token", "", granted_scopes, None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-write-denied@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, "create_file", {
                "repository": "acme/project", "path": "new.py",
                "content": "print('x')", "message": "Add file",
            })
        assert response.status_code == 403
        assert expected_detail in response.json()["detail"]
        assert all(method == "GET" for method, _url in calls)


@pytest.mark.parametrize(
    ("tool_name", "payload", "expected_method", "expected_suffix"),
    [
        (
            "update_file",
            {"repository": "acme/project", "path": "src/app.py", "content": "print('updated')",
             "message": "Update app", "sha": "a" * 40},
            "PUT", "/contents/src/app.py",
        ),
        (
            "delete_file",
            {"repository": "acme/project", "path": "src/app.py",
             "message": "Remove app", "sha": "a" * 40},
            "DELETE", "/contents/src/app.py",
        ),
    ],
)
def test_github_update_and_delete_file_use_optimistic_blob_sha(
    tmp_path: Path, monkeypatch, tool_name: str, payload: dict, expected_method: str, expected_suffix: str,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    write_calls = []
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload, status_code=200):
            self.payload = payload
            self.status_code = status_code
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            if url == "https://api.github.com/repos/acme/project/contents/src/app.py":
                assert kwargs.get("params") == {"ref": "main"}
                if tool_name == "update_file":
                    return FakeResponse({
                        "type": "file", "sha": "c" * 40,
                        "size": len("print('updated')"),
                        "content": base64.b64encode(b"print('updated')").decode("ascii"),
                    })
                return FakeResponse({}, status_code=404)
            if url == "https://api.github.com/repos/acme/project/commits/" + "d" * 40:
                return FakeResponse({
                    "sha": "d" * 40,
                    "files": [{
                        "filename": "src/app.py",
                        "status": "modified" if tool_name == "update_file" else "removed",
                        "sha": "c" * 40,
                    }],
                })
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def put(self, url, **kwargs):
            write_calls.append(("PUT", url, kwargs["json"]))
            return FakeResponse({"content": {"sha": "c" * 40}, "commit": {"sha": "d" * 40}})
        async def delete(self, url, **kwargs):
            write_calls.append(("DELETE", url, kwargs["json"]))
            return FakeResponse({"commit": {"sha": "d" * 40}})
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-update-delete@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "write-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-update-delete@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, tool_name, payload)
        assert response.status_code == 200, response.text
        assert write_calls[0][0] == expected_method
        assert write_calls[0][1].endswith(expected_suffix)
        assert write_calls[0][2]["sha"] == "a" * 40
        assert response.json()["data"][0]["commit_sha"] == "d" * 40
        assert response.json()["data"][0]["readback_verified"] is True


def test_github_update_pull_request_patches_metadata_and_verifies_readback(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    pull_row = {
        "number": 15, "title": "Old title", "body": "Old description",
        "state": "open", "merged": False, "draft": False,
        "head": {"ref": "feature/demo", "sha": "f" * 40},
        "base": {"ref": "main"}, "maintainer_can_modify": True,
        "html_url": "https://github.com/acme/project/pull/15",
    }
    patch_calls = []
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            if url == "https://api.github.com/repos/acme/project/pulls/15":
                return FakeResponse(dict(pull_row))
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def patch(self, url, **kwargs):
            patch_calls.append((url, kwargs["json"]))
            patch_body = kwargs["json"]
            for key in ("title", "body", "state", "maintainer_can_modify"):
                if key in patch_body:
                    pull_row[key] = patch_body[key]
            if "base" in patch_body:
                pull_row["base"] = {"ref": patch_body["base"]}
            return FakeResponse(dict(pull_row))
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-update-pr@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "write-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-update-pr@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, "update_pull_request", {
                "repository": "acme/project", "pull_number": 15,
                "title": "Revised title", "body": "Revised description",
                "base": "release", "maintainer_can_modify": False,
            })
        assert response.status_code == 200, response.text
        row = response.json()["data"][0]
        assert row["operation"] == "updated_pull_request"
        assert row["number"] == 15
        assert row["title"] == "Revised title"
        assert row["state"] == "open"
        assert row["base"] == "release"
        assert row["readback_verified"] is True
        assert patch_calls == [(
            "https://api.github.com/repos/acme/project/pulls/15",
            {
                "title": "Revised title", "body": "Revised description",
                "base": "release", "maintainer_can_modify": False,
            },
        )]




def test_github_update_pull_request_allows_triage_role_to_close_without_push_permission(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    pull_row = {
        "number": 16, "title": "Triage target", "body": "Needs closure",
        "state": "open", "merged": False, "draft": False,
        "head": {"ref": "feature/triage", "sha": "f" * 40},
        "base": {"ref": "main"}, "maintainer_can_modify": True,
        "html_url": "https://github.com/acme/project/pull/16",
    }
    patch_calls = []

    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": False, "triage": True},
                })
            if url == "https://api.github.com/repos/acme/project/pulls/16":
                return FakeResponse(dict(pull_row))
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def patch(self, url, **kwargs):
            patch_calls.append((url, kwargs["json"]))
            assert kwargs["json"] == {"state": "closed"}
            pull_row["state"] = "closed"
            return FakeResponse(dict(pull_row))

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-triage-close-pr@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "triage-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-triage-close-pr@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, "update_pull_request", {"repository": "acme/project", "pull_number": 16, "state": "closed"})
        assert response.status_code == 200, response.text
        row = response.json()["data"][0]
        assert row["operation"] == "updated_pull_request"
        assert row["state"] == "closed"
        assert row["readback_verified"] is True
        assert patch_calls == [(
            "https://api.github.com/repos/acme/project/pulls/16",
            {"state": "closed"},
        )]


@pytest.mark.parametrize("tool_name", ["create_branch", "create_pull_request", "merge_pull_request"])
def test_github_branch_and_pull_request_write_tools_call_scoped_api_endpoints(
    tmp_path: Path, monkeypatch, tool_name: str,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    writes = []
    merge_written = False
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            if url == "https://api.github.com/repos/acme/project/git/ref/heads/main":
                return FakeResponse({"object": {"sha": "c" * 40}})
            if url == "https://api.github.com/repos/acme/project/git/ref/heads/feature/demo":
                return FakeResponse({"ref": "refs/heads/feature/demo", "object": {"sha": "c" * 40}})
            if url == "https://api.github.com/repos/acme/project/pulls/12":
                if tool_name == "create_pull_request":
                    return FakeResponse({
                        "number": 12, "state": "open", "draft": False,
                        "head": {"ref": "feature/demo", "repo": {"full_name": "acme/project"}},
                        "base": {"ref": "main", "repo": {"full_name": "acme/project"}},
                    })
                if merge_written:
                    return FakeResponse({
                        "state": "closed", "merged_at": "2026-12-07T01:00:00Z",
                        "merge_commit_sha": "e" * 40,
                    })
                return FakeResponse({"state": "open", "merged": False, "mergeable": True, "head": {"sha": "f" * 40}})
            raise AssertionError("Unexpected GET: " + url)
        async def post(self, url, **kwargs):
            writes.append(("POST", url, kwargs["json"]))
            if url.endswith("/git/refs"):
                return FakeResponse({"ref": "refs/heads/feature/demo"})
            if url.endswith("/pulls"):
                return FakeResponse({
                    "number": 12, "html_url": "https://github.com/acme/project/pull/12",
                    "title": "Feature", "state": "open", "draft": False,
                })
            raise AssertionError("Unexpected POST: " + url)
        async def put(self, url, **kwargs):
            nonlocal merge_written
            writes.append(("PUT", url, kwargs["json"]))
            merge_written = True
            return FakeResponse({"merged": True, "sha": "e" * 40, "message": "Pull Request successfully merged"})
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-branch-pr-write@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "write-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-branch-pr-write@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        payloads = {
            "create_branch": {"repository": "acme/project", "branch": "feature/demo"},
            "create_pull_request": {
                "repository": "acme/project", "title": "Feature",
                "head": "feature/demo", "base": "main", "body": "Implements feature",
            },
            "merge_pull_request": {"repository": "acme/project", "pull_number": 12, "merge_method": "squash"},
        }
        response = execute_mode2_tool(app, user, tool_name, payloads[tool_name])
        assert response.status_code == 200, response.text
        if tool_name == "create_branch":
            assert writes[0][0] == "POST" and writes[0][1].endswith("/git/refs")
            assert response.json()["data"][0]["branch"] == "feature/demo"
            assert response.json()["data"][0]["readback_verified"] is True
        elif tool_name == "create_pull_request":
            assert writes[0][0] == "POST" and writes[0][1].endswith("/pulls")
            assert response.json()["data"][0]["number"] == 12
            assert response.json()["data"][0]["readback_verified"] is True
        else:
            assert writes[0][0] == "PUT" and writes[0][1].endswith("/pulls/12/merge")
            assert writes[0][2]["sha"] == "f" * 40
            assert response.json()["data"][0]["merge_commit_sha"] == "e" * 40
            assert response.json()["data"][0]["readback_verified"] is True


@pytest.mark.parametrize(
    ("head_push", "head_source", "expected_status", "expected_write_count"),
    [
        (True, "org/upstream", 200, 1),
        (False, "org/upstream", 403, 0),
        (True, "other/unrelated", 422, 0),
    ],
)
def test_github_create_pull_request_from_fork_uses_head_push_and_same_network(
    tmp_path: Path, monkeypatch, head_push: bool, head_source: str,
    expected_status: int, expected_write_count: int,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    pull_row = {
        "number": 17, "title": "Fork contribution", "body": "Change from fork",
        "state": "open", "draft": False,
        "head": {
            "ref": "feature/fork-fix",
            "repo": {"full_name": "octocat/upstream-fork"},
        },
        "base": {
            "ref": "main",
            "repo": {"full_name": "org/upstream"},
        },
    }
    writes = []

    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/org/upstream":
                return FakeResponse({
                    "full_name": "org/upstream", "private": False,
                    "archived": False, "fork": False, "default_branch": "main",
                    "permissions": {"pull": True, "push": False},
                })
            if url == "https://api.github.com/repos/octocat/upstream-fork":
                return FakeResponse({
                    "full_name": "octocat/upstream-fork", "private": False,
                    "archived": False, "fork": True, "default_branch": "main",
                    "owner": {"login": "octocat"},
                    "parent": {"full_name": head_source},
                    "source": {"full_name": head_source},
                    "permissions": {"pull": True, "push": head_push},
                })
            if url == "https://api.github.com/repos/org/upstream/pulls/17":
                return FakeResponse(dict(pull_row))
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def post(self, url, **kwargs):
            writes.append((url, kwargs["json"]))
            assert url == "https://api.github.com/repos/org/upstream/pulls"
            return FakeResponse({
                "number": 17, "html_url": "https://github.com/org/upstream/pull/17",
            })

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-fork-pr@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "fork-pr-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-fork-pr@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, "create_pull_request", {
                "repository": "org/upstream", "title": "Fork contribution",
                "head": "feature/fork-fix", "head_repo": "octocat/upstream-fork",
                "base": "main", "body": "Change from fork",
            })
        assert response.status_code == expected_status, response.text
        assert len(writes) == expected_write_count
        if expected_status == 200:
            request_body = writes[0][1]
            assert request_body["head"] == "octocat:feature/fork-fix"
            assert request_body["head_repo"] == "octocat/upstream-fork"
            row = response.json()["data"][0]
            assert row["operation"] == "created_pull_request"
            assert row["repository"] == "org/upstream"
            assert row["head"] == "feature/fork-fix"
            assert row["head_repo"] == "octocat/upstream-fork"
            assert row["base"] == "main"
            assert row["readback_verified"] is True


@pytest.mark.parametrize(
    ("pull_payload", "expected_status", "expected_detail"),
    [
        ({"state": "open", "merged": False, "mergeable": None, "head": {"sha": "f" * 40}}, 409, "尚未确认"),
        ({"state": "open", "merged": False, "mergeable": True, "head": {}}, 502, "head SHA"),
    ],
)
def test_github_merge_fails_closed_without_current_merge_evidence(
    tmp_path: Path, monkeypatch, pull_payload: dict, expected_status: int, expected_detail: str,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    writes = []

    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            if url == "https://api.github.com/repos/acme/project/pulls/12":
                return FakeResponse(pull_payload)
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def put(self, url, **kwargs):
            writes.append((url, kwargs.get("json")))
            raise AssertionError("Merge must not be sent without verified merge evidence")

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-merge-evidence@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "write-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-merge-evidence@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, "merge_pull_request", {"repository": "acme/project", "pull_number": 12, "merge_method": "squash"})
        assert response.status_code == expected_status
        assert expected_detail in response.json()["detail"]
        assert writes == []


def test_github_ambiguous_write_transport_failure_is_not_automatically_retried(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    write_attempts = []
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            raise AssertionError("Unexpected GET: " + url)
        async def put(self, url, **kwargs):
            write_attempts.append(url)
            raise httpx.ReadTimeout("response lost after write")
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-write-timeout@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "write-token", "", ["read:user", "public_repo"], None,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-write-timeout@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = execute_mode2_tool(app, user, "create_file", {
                "repository": "acme/project", "path": "new.py",
                "content": "print('x')", "message": "Add file",
            })
        assert response.status_code == 409
        assert "结果暂不确定" in response.json()["detail"]
        assert len(write_attempts) == 1


@pytest.mark.parametrize("granted_scopes",[
    ["read:user","public_repo"],
    ["read:user","repo"],
])
def test_github_public_repo_scope_lists_public_owner_collaborator_and_org_repositories(
    tmp_path: Path, monkeypatch, granted_scopes: list[str],
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    calls = []
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            calls.append((url, kwargs.get("params") or {}))
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            assert url == "https://api.github.com/user/repos"
            params = kwargs["params"]
            assert params["affiliation"] == "owner,collaborator,organization_member"
            assert params["visibility"] == "public"
            assert "type" not in params
            return FakeResponse([
                {"full_name":"octocat/owned-public","private":False,"html_url":"https://github.com/octocat/owned-public"},
                {"full_name":"partner/collab-public","private":False,"html_url":"https://github.com/partner/collab-public"},
                {"full_name":"org/team-public","private":False,"html_url":"https://github.com/org/team-public"},
                {"full_name":"org/hidden-private","private":True,"html_url":"https://github.com/org/hidden-private"},
            ])
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-public-affiliation@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "public-affiliation-token", "", granted_scopes, None,
        )
        login = client.post(
            "/api/user/login",
            json={"email":"github-public-affiliation@example.com","password":PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/list_user_repositories",
            headers=ORIGIN, json={},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert {row["full_name"] for row in body["data"]} == {
            "octocat/owned-public","partner/collab-public","org/team-public",
        }
        assert body["summary"]["affiliation"] == "owner,collaborator,organization_member"
        assert body["summary"]["visibility_scope"] == "public_only"
        assert body["summary"]["public_access_available"] is True
        assert body["summary"]["private_access_available"] is False
        assert body["summary"]["public_count_complete"] is True
        assert body["summary"]["private_count"] is None
        assert body["summary"]["total_count"] is None
        assert "Private 仓库不会被请求或返回" in body["summary"]["note"]
        assert calls[1][0] == "https://api.github.com/user/repos"


@pytest.mark.parametrize("granted_scopes",[
    ["read:user","public_repo"],
    ["read:user","repo"],
])
def test_github_public_repo_scope_is_reused_by_repository_stack_analysis(
    tmp_path: Path, monkeypatch, granted_scopes: list[str],
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            if url == "https://api.github.com/user":
                return FakeResponse({"id":42,"login":"octocat"})
            if url == "https://api.github.com/user/repos":
                assert kwargs["params"]["affiliation"] == "owner,collaborator,organization_member"
                assert kwargs["params"]["visibility"] == "public"
                return FakeResponse([
                    {"full_name":"partner/collab-public","private":False,
                     "html_url":"https://github.com/partner/collab-public",
                     "default_branch":"main","language":"Python","description":"Public collaborator project"},
                ])
            if url == "https://api.github.com/repos/partner/collab-public/contents":
                return FakeResponse([])
            if url == "https://api.github.com/repos/partner/collab-public/languages":
                return FakeResponse({"Python":100})
            raise AssertionError("Unexpected GitHub GET: " + url)
    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-public-analysis-scope@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "public-analysis-token", "", granted_scopes, None,
        )
        login = client.post(
            "/api/user/login",
            json={"email":"github-public-analysis-scope@example.com","password":PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/analyze_user_repositories",
            headers=ORIGIN, json={},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["summary"]["affiliation"] == "owner,collaborator,organization_member"
        assert body["summary"]["visibility_scope"] == "public_only"
        assert body["summary"]["public_access_available"] is True
        assert body["summary"]["repositories_analyzed"] == 1
        assert body["data"][0]["full_name"] == "partner/collab-public"

def test_github_create_file_from_owned_binary_attachment_uses_exact_blob_readback(
    tmp_path: Path, monkeypatch,
):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    token = "owned-binary-asset-write-token"
    binary = b"\x89PNG\r\n\x1a\n" + b"\x01" * (1_100_000 - 8)
    blob_sha = hashlib.sha1(
        b"blob " + str(len(binary)).encode("ascii") + b"\x00" + binary
    ).hexdigest()
    commit_sha = "b" * 40
    calls = []

    class FakeResponse:
        status_code = 200
        headers = {}
        def __init__(self, payload):
            self.payload = payload
        def json(self):
            return self.payload
        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            calls.append(("GET", url, kwargs))
            assert kwargs["headers"]["Authorization"] == "Bearer " + token
            if url == "https://api.github.com/user":
                return FakeResponse({"id": 42, "login": "octocat"})
            if url == "https://api.github.com/repos/acme/project":
                return FakeResponse({
                    "private": False, "archived": False, "default_branch": "main",
                    "permissions": {"push": True},
                })
            if url == "https://api.github.com/repos/acme/project/contents/assets/moon.png":
                assert kwargs.get("params") == {"ref": "main"}
                # Contents API may omit the body for larger files. The returned
                # size and Git blob SHA are still independently verifiable.
                return FakeResponse({
                    "type": "file", "sha": blob_sha, "size": len(binary),
                    "content": "", "encoding": "none",
                })
            if url == "https://api.github.com/repos/acme/project/commits/" + commit_sha:
                return FakeResponse({
                    "sha": commit_sha,
                    "files": [{
                        "filename": "assets/moon.png", "status": "added",
                        "sha": blob_sha,
                    }],
                })
            raise AssertionError("Unexpected GitHub GET: " + url)
        async def put(self, url, **kwargs):
            calls.append(("PUT", url, kwargs))
            assert url == "https://api.github.com/repos/acme/project/contents/assets/moon.png"
            assert base64.b64decode(kwargs["json"]["content"], validate=True) == binary
            assert kwargs["json"]["message"] == "Add generated moon image"
            assert kwargs["headers"]["Authorization"] == "Bearer " + token
            return FakeResponse({
                "content": {"sha": blob_sha},
                "commit": {"sha": commit_sha},
            })

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-binary-asset@example.com")
        login = client.post(
            "/api/user/login",
            json={"email": "github-binary-asset@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        created_key = client.post(
            "/api/user/keys", json={"name": "github-binary-asset-test"}, headers=ORIGIN,
        )
        assert created_key.status_code == 200, created_key.text
        owner_key_id = created_key.json()["key"]["key_id"]
        item = asyncio.run(app.state.file_store.create(
            filename="moon.png",
            data_base64=base64.b64encode(binary).decode("ascii"),
            mime_type="image/png",
            owner_key_id=owner_key_id,
            purpose="vision",
            source="web_chat",
        ))
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            token, "", ["read:user", "public_repo"], None,
        )
        written = execute_mode2_tool(app, user, "create_file", {
                "repository": "acme/project", "path": "assets/moon.png",
                "file_id": item.file_id, "message": "Add generated moon image",
            })
        assert written.status_code == 200, written.text
        row = written.json()["data"][0]
        assert row["operation"] == "created"
        assert row["size"] == len(binary)
        assert row["sha256"] == hashlib.sha256(binary).hexdigest()
        assert row["content_sha"] == blob_sha
        assert row["commit_sha"] == commit_sha
        assert row["readback_verified"] is True
        assert token not in written.text
        assert [call[0] for call in calls] == ["GET", "GET", "PUT", "GET", "GET"]



def test_github_oauth_refresh_502_is_not_replayed_and_keeps_connection(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    calls = []

    class FakeResponse:
        def __init__(self, status, payload=None):
            self.status_code = status
            self.payload = payload or {}
            self.headers = {}
        def json(self):
            return self.payload
        def raise_for_status(self):
            if self.status_code >= 400:
                request = httpx.Request("POST", "https://github.com/login/oauth/access_token")
                response = httpx.Response(self.status_code, request=request, json=self.payload)
                raise httpx.HTTPStatusError("mock OAuth upstream failure", request=request, response=response)

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, **kwargs):
            calls.append(("POST", url))
            return FakeResponse(502, {"message": "Bad Gateway"})
        async def get(self, url, **kwargs):
            calls.append(("GET", url))
            return FakeResponse(200, {"total_count": 0, "items": []})

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-oauth-refresh-502@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "old-access-token", "rotating-refresh-token",
            ["read:user", "public_repo"], int(time.time()) - 60,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-oauth-refresh-502@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN,
            json={"query": "owner/repo"},
        )
        assert response.status_code == 502, response.text
        assert response.headers.get("X-Chat2API-OAuth-Refresh-Outcome") == "unknown"
        assert "不会自动重试" in response.json()["detail"]
        assert calls == [("POST", "https://github.com/login/oauth/access_token")]
        saved = store.connection(user["user_id"], "github")
        assert saved is not None
        assert saved["access_token"] == "old-access-token"
        assert saved["refresh_token"] == "rotating-refresh-token"
        assert saved["refresh_status"] == "unknown"

        # A different tool call must not try the same old rotating token again.
        second = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN,
            json={"query": "another/repository"},
        )
        assert second.status_code == 409, second.text
        assert second.headers.get("X-Chat2API-OAuth-Refresh-Outcome") == "unknown"
        assert len([call for call in calls if call[0] == "POST"]) == 1

        catalog = client.get("/api/user/plugins")
        github = next(row for row in catalog.json()["data"] if row["id"] == "github")
        assert github["connected"] is True
        assert github["reauthorization_required"] is True
        assert github["reauthorization_mode"] == "refresh_unknown"

        # A fresh OAuth callback replaces the old grant and clears quarantine.
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "new-access-token", "new-refresh-token",
            ["read:user", "public_repo"], int(time.time()) + 3600,
        )
        refreshed = store.connection(user["user_id"], "github")
        assert refreshed["refresh_status"] == "ready"
        assert refreshed["access_token"] == "new-access-token"
        third = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN,
            json={"query": "owner/repo"},
        )
        assert third.status_code == 200, third.text
        assert len([call for call in calls if call[0] == "POST"]) == 1
        assert len([call for call in calls if call[0] == "GET"]) >= 1


def test_github_unknown_refresh_blocks_even_when_cached_access_expiry_is_future(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    calls = []

    class FakeResponse:
        def __init__(self, status, payload=None):
            self.status_code = status
            self.payload = payload or {}
            self.headers = {}
        def json(self):
            return self.payload
        def raise_for_status(self):
            if self.status_code >= 400:
                request = httpx.Request("GET", "https://api.github.com/mock")
                response = httpx.Response(self.status_code, request=request, json=self.payload)
                raise httpx.HTTPStatusError("mock GitHub failure", request=request, response=response)

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, **kwargs):
            calls.append(("GET", url))
            return FakeResponse(401, {"message": "Bad credentials"})
        async def post(self, url, **kwargs):
            calls.append(("POST", url))
            return FakeResponse(502, {"message": "Bad Gateway"})

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-refresh-future-expiry@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "old-access-token", "rotating-refresh-token",
            ["read:user", "public_repo"], int(time.time()) + 3600,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-refresh-future-expiry@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200

        first = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN, json={"query": "owner/repo"},
        )
        assert first.status_code == 502, first.text
        assert first.headers.get("X-Chat2API-OAuth-Refresh-Outcome") == "unknown"
        assert len([call for call in calls if call[0] == "GET"]) == 1
        assert len([call for call in calls if call[0] == "POST"]) == 1

        second = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN, json={"query": "another/repository"},
        )
        assert second.status_code == 409, second.text
        assert second.headers.get("X-Chat2API-OAuth-Refresh-Outcome") == "unknown"
        # The quarantined token is rejected before another API request or refresh.
        assert len([call for call in calls if call[0] == "GET"]) == 1
        assert len([call for call in calls if call[0] == "POST"]) == 1


def test_github_bad_refresh_token_is_treated_as_expired_not_ambiguous(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    store: PluginOAuthStore = app.state.plugin_oauth_store
    store.save_provider(
        "github", enabled=True, client_id="gh-client",
        client_secret="gh-secret", private_repos=False,
    )
    calls = []

    class FakeResponse:
        status_code = 400
        headers = {}
        def json(self):
            return {"error": "bad_refresh_token"}
        def raise_for_status(self):
            request = httpx.Request("POST", "https://github.com/login/oauth/access_token")
            response = httpx.Response(400, request=request, json={"error": "bad_refresh_token"})
            raise httpx.HTTPStatusError("bad refresh token", request=request, response=response)

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, **kwargs):
            calls.append(("POST", url))
            return FakeResponse()
        async def get(self, url, **kwargs):
            raise AssertionError("GitHub API must not be called after bad_refresh_token")

    monkeypatch.setattr("app.plugin_connections_v1.httpx.AsyncClient", FakeAsyncClient)
    with TestClient(app) as client:
        user = register(client, "github-bad-refresh-token@example.com")
        store.save_connection(
            user["user_id"], "github", "42", "octocat",
            "expired-access-token", "expired-refresh-token",
            ["read:user", "public_repo"], int(time.time()) - 60,
        )
        login = client.post(
            "/api/user/login",
            json={"email": "github-bad-refresh-token@example.com", "password": PASSWORD},
            headers=ORIGIN,
        )
        assert login.status_code == 200
        response = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN,
            json={"query": "owner/repo"},
        )
        assert response.status_code == 409, response.text
        assert "授权已失效" in response.json()["detail"]
        assert response.headers.get("X-Chat2API-OAuth-Refresh-Outcome") is None
        assert response.headers.get("X-Chat2API-OAuth-Reauthorization-Required") == "true"
        saved = store.connection(user["user_id"], "github")
        assert saved is not None
        assert saved["refresh_status"] == "invalid"
        assert saved["refresh_token"] == "expired-refresh-token"
        second = client.post(
            "/api/user/plugins/github/tools/search_repositories",
            headers=ORIGIN,
            json={"query": "another/repository"},
        )
        assert second.status_code == 409
        assert second.headers.get("X-Chat2API-OAuth-Reauthorization-Required") == "true"
        assert calls == [("POST", "https://github.com/login/oauth/access_token")]
        catalog = client.get("/api/user/plugins")
        github = next(row for row in catalog.json()["data"] if row["id"] == "github")
        assert github["reauthorization_required"] is True
        assert github["reauthorization_mode"] == "reconnect"


def test_plugin_oauth_store_quarantines_interrupted_refresh_after_restart(tmp_path: Path):
    store = PluginOAuthStore(tmp_path)
    store.save_connection(
        "user-1", "github", "42", "octocat",
        "old-access-token", "old-refresh-token",
        ["read:user", "public_repo"], int(time.time()) - 60,
    )
    assert store.begin_refresh("user-1", "github", "old-refresh-token") == "claimed"

    restarted_store = PluginOAuthStore(tmp_path)
    connection = restarted_store.connection("user-1", "github")
    assert connection is not None
    assert connection["refresh_status"] == "unknown"
    assert connection["refresh_token"] == "old-refresh-token"


def test_github_refresh_without_replacement_token_never_keeps_consumed_refresh_token(tmp_path: Path):
    store = PluginOAuthStore(tmp_path)
    store.save_connection(
        "user-1", "github", "42", "octocat",
        "old-access-token", "old-refresh-token",
        ["read:user", "public_repo"], int(time.time()) - 60,
    )
    assert store.begin_refresh("user-1", "github", "old-refresh-token") == "claimed"
    updated = store.update_access_token(
        "user-1", "github", "new-access-token", None,
        int(time.time()) + 3600, expected_refresh_token="old-refresh-token",
    )
    assert updated is True
    connection = store.connection("user-1", "github")
    assert connection is not None
    assert connection["access_token"] == "new-access-token"
    assert connection["refresh_token"] == ""
    assert connection["refresh_status"] == "ready"


def test_direct_github_write_endpoint_is_blocked_even_with_or_without_a_lease(tmp_path: Path, monkeypatch):
    app = make_app(tmp_path)
    oauth = app.state.plugin_oauth_store
    oauth.save_provider("github", enabled=True, client_id="gh-client",
                        client_secret="gh-secret", private_repos=False)
    calls = []
    monkeypatch.setattr(
        app.state, "execute_plugin_provider_tool",
        lambda *args: calls.append(args),
        raising=False,
    )
    with TestClient(app) as client:
        register(client, "plugin-write-direct-block@example.com")
        login = client.post("/api/user/login",
            json={"email":"plugin-write-direct-block@example.com","password":PASSWORD},headers=ORIGIN)
        assert login.status_code == 200
        args = {"repository":"owner/repo","path":"snake.py","content":"print('snake')",
                "message":"Add snake","branch":"main"}
        direct = client.post("/api/user/plugins/github/tools/create_file",json=args,headers=ORIGIN)
        assert direct.status_code == 403, direct.text
        assert "Mode 2" in direct.json()["detail"]
        leased = client.post("/api/user/plugins/github/tools/create_file",json=args,headers={
            **ORIGIN,"X-Chat2API-Plugin-Conversation":"c2a_direct_block_123",
            "X-Chat2API-Plugin-Message":"message_assistant_04",
            "X-Chat2API-Plugin-Holder":"holder_direct_1",
            "X-Chat2API-Plugin-Round":"1",
        })
        assert leased.status_code == 403, leased.text
        assert calls == []




def test_github_artifact_archive_reader_is_bounded_redacted_and_zip_slip_safe():
    archive_buffer = io.BytesIO()
    secret = "ghp_" + "A" * 32
    db_url = "postgres://qnbot:db-secret-123@db.example.test:5432/qnbot"
    aws_access_key = "ASIA" + "A" * 16
    slack_token = "xoxb-" + "B" * 32
    google_api_key = "AIza" + "C" * 35
    openai_key = "sk-proj-" + "D" * 40
    package_token = "npm_" + "E" * 32
    long_text = (
        "A" * 24010 + "\npassword=super-secret-value\n" + secret + "\n"
        + "DATABASE_URL=" + db_url + "\n" + db_url + "\n"
        + "AWS_SESSION_TOKEN=" + "F" * 32 + "\n"
        + "AWS_ACCESS_KEY_ID=" + aws_access_key + "\n"
        + "SLACK_BOT_TOKEN=" + slack_token + "\n"
        + "GOOGLE_API_KEY=" + google_api_key + "\n"
        + "OPENAI_API_KEY=" + openai_key + "\n"
        + "NPM_TOKEN=" + package_token + "\n"
    )
    with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("reports/results.txt", long_text)
        archive.writestr("../outside.txt", "must never be exposed")
        archive.writestr("binary.bin", b"\x00\xff\x00")

    common = {"repository":"owner/repo","run_id":1234,"artifact_id":5678}
    manifest = _github_artifact_archive_result(archive_buffer.getvalue(), **common)
    paths = {row["path"] for row in manifest["files"]}
    assert "reports/results.txt" in paths
    assert "binary.bin" in paths
    assert "../outside.txt" not in paths

    first = _github_artifact_archive_result(
        archive_buffer.getvalue(), **common, file_path="reports/results.txt", offset=0,
    )
    assert first["text_available"] is True
    assert len(first["text"]) <= 24000
    assert first["pagination"]["has_more"] is True
    second = _github_artifact_archive_result(
        archive_buffer.getvalue(), **common, file_path="reports/results.txt",
        offset=first["pagination"]["next_offset"],
    )
    assert "[REDACTED]" in second["text"]
    assert "[REDACTED_GITHUB_TOKEN]" in second["text"]
    assert "[REDACTED_AWS_KEY]" in second["text"]
    assert "[REDACTED_SLACK_TOKEN]" in second["text"]
    assert "[REDACTED_PACKAGE_TOKEN]" in second["text"]
    for secret_value in (db_url, "db-secret-123", aws_access_key, slack_token,
                         google_api_key, openai_key, package_token, "F" * 32):
        assert secret_value not in second["text"]

    binary = _github_artifact_archive_result(
        archive_buffer.getvalue(), **common, file_path="binary.bin", offset=0,
    )
    assert binary["text_available"] is False
    with pytest.raises(HTTPException):
        _github_artifact_archive_result(
            archive_buffer.getvalue(), **common, file_path="../outside.txt", offset=0,
        )
