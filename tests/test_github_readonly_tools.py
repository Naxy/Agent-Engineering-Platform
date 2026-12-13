from __future__ import annotations

import base64
import json
import urllib.error

import pytest

from agent_engineering import github_readonly_tools as github_tools
from agent_engineering.github_readonly_tools import GitHubReadOnlyClient


class FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        return self.payload if size < 0 else self.payload[:size]


def client(**kwargs):
    return GitHubReadOnlyClient(allowed_repositories="acme/platform", **kwargs)


def test_repository_allowlist_fails_closed_and_rejects_invalid_names():
    github = GitHubReadOnlyClient(allowed_repositories="")
    with pytest.raises(ValueError, match="allowlist"):
        github.list_open_pull_requests("acme/platform")

    github = client()
    for repository in ("other/platform", "acme/platform/extra", "https://api.github.com/acme/platform"):
        with pytest.raises(ValueError):
            github.list_open_pull_requests(repository)


def test_pull_request_listing_uses_fixed_get_endpoint_and_redacts_token(monkeypatch):
    captured = {}
    payload = [{
        "number": 12,
        "title": "Improve task scheduling",
        "state": "open",
        "html_url": "https://github.com/acme/platform/pull/12",
        "updated_at": "2026-12-13T10:00:00Z",
        "head": {"ref": "feature/scheduler"},
        "base": {"ref": "main"},
        "body": "not returned by the listing endpoint",
    }]

    def fake_open(request, timeout):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["authorization"] = request.get_header("Authorization")
        captured["timeout"] = timeout
        return FakeResponse(json.dumps(payload).encode())

    monkeypatch.setattr(github_tools, "_open_url", fake_open)
    result = client(token="secret-token").list_open_pull_requests("acme/platform", 5)

    assert captured == {
        "url": "https://api.github.com/repos/acme/platform/pulls?state=open&per_page=5",
        "method": "GET",
        "authorization": "Bearer secret-token",
        "timeout": 5,
    }
    assert result == [{
        "number": 12,
        "title": "Improve task scheduling",
        "state": "open",
        "url": "https://github.com/acme/platform/pull/12",
        "updated_at": "2026-12-13T10:00:00Z",
        "head_branch": "feature/scheduler",
        "base_branch": "main",
    }]
    assert "secret-token" not in json.dumps(result)


def test_pull_request_number_and_page_size_are_bounded():
    github = client()
    with pytest.raises(ValueError):
        github.list_open_pull_requests("acme/platform", 21)
    with pytest.raises(ValueError):
        github.get_pull_request("acme/platform", True)
    with pytest.raises(ValueError):
        github.list_pull_request_files("acme/platform", 0)


@pytest.mark.parametrize("path", [
    "../secrets.txt",
    "/etc/passwd",
    "src/../secrets.txt",
    "src\\\\secrets.txt",
    "src//empty.txt",
])
def test_repository_file_path_rejects_traversal_and_absolute_paths(path):
    with pytest.raises(ValueError):
        client().read_repository_file("acme/platform", path)


def test_repository_file_is_decoded_and_bounded(monkeypatch):
    payload = {
        "type": "file",
        "path": "docs/guide.md",
        "encoding": "base64",
        "sha": "abc123",
        "content": base64.b64encode(b"# Guide\\nSafe text").decode(),
    }
    monkeypatch.setattr(
        github_tools, "_open_url",
        lambda _request, _timeout: FakeResponse(json.dumps(payload).encode()),
    )
    result = client().read_repository_file("acme/platform", "docs/guide.md", "main")
    assert result == {
        "path": "docs/guide.md",
        "size": len(b"# Guide\\nSafe text"),
        "sha": "abc123",
        "content": "# Guide\\nSafe text",
    }


def test_github_http_errors_are_sanitized(monkeypatch):
    def fail(_request, _timeout):
        raise urllib.error.HTTPError(
            "https://api.github.com/private", 403, "Forbidden",
            hdrs=None, fp=None,
        )

    monkeypatch.setattr(github_tools, "_open_url", fail)
    with pytest.raises(RuntimeError, match="HTTP 403") as error:
        client(token="secret-token").list_open_pull_requests("acme/platform")
    assert "secret-token" not in str(error.value)
    assert "private" not in str(error.value)


def test_github_timeout_is_sanitized(monkeypatch):
    def fail(_request, _timeout):
        raise TimeoutError("secret endpoint detail")

    monkeypatch.setattr(github_tools, "_open_url", fail)
    with pytest.raises(RuntimeError, match="timed out") as error:
        client().list_open_pull_requests("acme/platform")
    assert "secret endpoint detail" not in str(error.value)


def test_github_response_size_is_bounded(monkeypatch):
    monkeypatch.setattr(
        github_tools, "_open_url",
        lambda _request, _timeout: FakeResponse(b"x" * (github_tools._MAX_RESPONSE_BYTES + 1)),
    )
    with pytest.raises(ValueError, match="size limit"):
        client().list_open_pull_requests("acme/platform")


def test_console_registry_exposes_only_fixed_github_read_tools(monkeypatch):
    from agent_engineering.console_tools import build_console_tool_registry, list_console_tools

    monkeypatch.setenv("AGENT_GITHUB_ALLOWED_REPOS", "acme/platform")
    registry = build_console_tool_registry()
    expected = {
        "calculator",
        "get_utc_time",
        "github_list_open_pull_requests",
        "github_get_pull_request",
        "github_list_pull_request_files",
        "github_read_repository_file",
        "knowledge_search",
    }
    assert registry.names == expected
    assert {item["name"] for item in list_console_tools()} == (
        expected | {"memory_search", "memory_save"}
    )
    assert registry.schemas({"github_read_repository_file"})[0]["function"]["name"] == (
        "github_read_repository_file"
    )
