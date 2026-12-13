"""Bounded, read-only GitHub API client for the local Agent Console."""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_API_ROOT = "https://api.github.com"
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_MAX_RESPONSE_BYTES = 512 * 1024
_MAX_FILE_BYTES = 128 * 1024
_TIMEOUT_SECONDS = 5


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _open_url(request: urllib.request.Request, timeout: int):
    """Open only the requested API endpoint; do not follow redirects."""
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


class GitHubReadOnlyClient:
    """Access explicitly allowlisted repositories through fixed GitHub GET endpoints."""

    def __init__(
        self, *, allowed_repositories: str | None = None, token: str | None = None,
    ) -> None:
        configured = (
            os.environ.get("AGENT_GITHUB_ALLOWED_REPOS", "")
            if allowed_repositories is None else allowed_repositories
        )
        self.allowed_repositories = frozenset(
            item.strip() for item in configured.split(",")
            if item.strip() and _REPOSITORY.fullmatch(item.strip())
        )
        self.token = os.environ.get("GITHUB_TOKEN") if token is None else token

    def _repository(self, repository: str) -> str:
        if not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository):
            raise ValueError("repository must use the owner/name format")
        if repository not in self.allowed_repositories:
            raise ValueError("repository is not in the host allowlist")
        return repository

    @staticmethod
    def _pull_number(number: int) -> int:
        if type(number) is not int or not 1 <= number <= 2_147_483_647:
            raise ValueError("pull_number must be a positive integer")
        return number

    @staticmethod
    def _path(path: str) -> str:
        if (
            not isinstance(path, str) or not path or len(path) > 500
            or path.startswith("/") or "\\" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or any(ord(char) < 32 for char in path)
        ):
            raise ValueError("path must be a safe repository-relative file path")
        return path

    def _get(self, endpoint: str) -> Any:
        request = urllib.request.Request(
            _API_ROOT + endpoint,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                **({"Authorization": f"Bearer {self.token}"} if self.token else {}),
            },
            method="GET",
        )
        try:
            with _open_url(request, _TIMEOUT_SECONDS) as response:
                payload = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(payload) > _MAX_RESPONSE_BYTES:
                    raise ValueError("GitHub response exceeds the configured size limit")
                return json.loads(payload.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                raise RuntimeError("GitHub API redirects are not permitted") from None
            raise RuntimeError(f"GitHub API request failed with HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise RuntimeError("GitHub API request failed or timed out") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RuntimeError("GitHub API returned an invalid response") from None

    def list_open_pull_requests(self, repository: str, per_page: int = 20) -> list[dict]:
        repository = self._repository(repository)
        if type(per_page) is not int or not 1 <= per_page <= 20:
            raise ValueError("per_page must be between 1 and 20")
        encoded = urllib.parse.quote(repository, safe="/")
        data = self._get(f"/repos/{encoded}/pulls?state=open&per_page={per_page}")
        if not isinstance(data, list):
            raise RuntimeError("GitHub API returned an unexpected pull request list")
        return [
            {
                "number": item.get("number"),
                "title": item.get("title"),
                "state": item.get("state"),
                "url": item.get("html_url"),
                "updated_at": item.get("updated_at"),
                "head_branch": (item.get("head") or {}).get("ref"),
                "base_branch": (item.get("base") or {}).get("ref"),
            }
            for item in data[:per_page] if isinstance(item, dict)
        ]

    def get_pull_request(self, repository: str, pull_number: int) -> dict:
        repository = self._repository(repository)
        pull_number = self._pull_number(pull_number)
        encoded = urllib.parse.quote(repository, safe="/")
        item = self._get(f"/repos/{encoded}/pulls/{pull_number}")
        if not isinstance(item, dict):
            raise RuntimeError("GitHub API returned an unexpected pull request")
        return {
            "number": item.get("number"),
            "title": item.get("title"),
            "body": (item.get("body") or "")[:8000],
            "state": item.get("state"),
            "draft": item.get("draft"),
            "url": item.get("html_url"),
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
            "head_branch": (item.get("head") or {}).get("ref"),
            "base_branch": (item.get("base") or {}).get("ref"),
        }

    def list_pull_request_files(self, repository: str, pull_number: int) -> list[dict]:
        repository = self._repository(repository)
        pull_number = self._pull_number(pull_number)
        encoded = urllib.parse.quote(repository, safe="/")
        data = self._get(f"/repos/{encoded}/pulls/{pull_number}/files?per_page=100")
        if not isinstance(data, list):
            raise RuntimeError("GitHub API returned an unexpected changed-file list")
        return [
            {
                "filename": item.get("filename"),
                "status": item.get("status"),
                "additions": item.get("additions"),
                "deletions": item.get("deletions"),
                "changes": item.get("changes"),
            }
            for item in data[:50] if isinstance(item, dict)
        ]

    def read_repository_file(self, repository: str, path: str, ref: str = "") -> dict:
        repository = self._repository(repository)
        path = self._path(path)
        if not isinstance(ref, str) or len(ref) > 200 or any(
            ord(char) < 32 for char in ref
        ):
            raise ValueError("ref must be a valid branch, tag, or commit reference")
        encoded_repo = urllib.parse.quote(repository, safe="/")
        encoded_path = urllib.parse.quote(path, safe="/")
        query = f"?ref={urllib.parse.quote(ref, safe='')}" if ref else ""
        item = self._get(f"/repos/{encoded_repo}/contents/{encoded_path}{query}")
        if not isinstance(item, dict) or item.get("type") != "file":
            raise ValueError("requested path is not a file")
        if item.get("encoding") != "base64" or not isinstance(item.get("content"), str):
            raise ValueError("GitHub did not return a supported file representation")
        try:
            raw = base64.b64decode(item["content"], validate=False)
        except (ValueError, base64.binascii.Error):
            raise RuntimeError("GitHub returned invalid file content") from None
        if len(raw) > _MAX_FILE_BYTES:
            raise ValueError("repository file exceeds the 128 KiB limit")
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("repository file is not UTF-8 text") from None
        return {
            "path": item.get("path"),
            "size": len(raw),
            "sha": item.get("sha"),
            "content": content,
        }
