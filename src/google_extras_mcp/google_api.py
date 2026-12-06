# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Small client for Google's official REST APIs, shared by the OAuth-based modules.

Each module keeps its own refresh token for the owner's account (obtained once with
google-extras-oauth-token) and uses it, with the server's OAuth client, to mint
short-lived access tokens.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from fastmcp.exceptions import ToolError

TOKEN_URL = "https://oauth2.googleapis.com/token"


class GoogleApiClient:
    """Owner-scoped client for one Google API, backed by a stored refresh token."""

    #: Prefix of every request path, e.g. "https://people.googleapis.com/v1".
    base_url = ""
    #: Name used in error messages, e.g. "Google Contacts".
    service = "Google"
    #: Seconds to wait for an answer.
    timeout = 60

    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self._lock = threading.Lock()
        self._access = ""
        self._access_exp = 0.0

    def _access_token(self) -> str:
        with self._lock:
            now = time.monotonic()
            if self._access and now < self._access_exp - 60:
                return self._access
            data = urllib.parse.urlencode({
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            }).encode()
            try:
                resp = urllib.request.urlopen(TOKEN_URL, data=data, timeout=30)
                tok = json.loads(resp.read())
            except urllib.error.HTTPError as e:
                body = e.read()[:300].decode("utf-8", "replace")
                raise ToolError(
                    f"Could not renew access to {self.service} ({e.code}): "
                    f"the refresh token may have been revoked. {body}"
                ) from None
            self._access = tok["access_token"]
            self._access_exp = now + int(tok.get("expires_in", 3600))
            return self._access

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": "Bearer " + self._access_token()}

    def request(self, method: str, path: str, params: dict | None = None,
                body: dict | None = None) -> dict[str, Any]:
        """Call base_url + path (or path itself, if it is a full https:// URL).
        The path must already be percent-encoded."""
        url = path if path.startswith("https://") else self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        for name, value in self._auth_headers().items():
            req.add_header(name, value)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
            raw = resp.read()
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            raise ToolError(f"{self.service} {method} {path}: {e.code} {detail}") from None


    def download(self, path: str) -> bytes | None:
        """GET base_url + path (or a full https:// URL) and return the raw bytes,
        or None if there is no such object (404)."""
        url = path if path.startswith("https://") else self.base_url + path
        req = urllib.request.Request(url, method="GET")
        for name, value in self._auth_headers().items():
            req.add_header(name, value)
        try:
            return urllib.request.urlopen(req, timeout=self.timeout).read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            detail = e.read()[:300].decode("utf-8", "replace")
            raise ToolError(f"{self.service} GET {path.split('?')[0]}: {e.code} {detail}") from None


class ApiKeyClient(GoogleApiClient):
    """Client for a Google API that only needs an API key (public data, such as
    PageSpeed Insights). The key goes in a header, never in the URL."""

    def __init__(self, api_key: str):
        self.api_key = api_key

    def _auth_headers(self) -> dict[str, str]:
        return {"X-goog-api-key": self.api_key}
