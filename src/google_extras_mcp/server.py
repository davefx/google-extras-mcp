# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Remote MCP server for the parts of a Google account that official connectors don't
cover, protected by Google OAuth + an email allowlist.

Designed to be reached by Claude.ai (web and mobile) as a custom connector.
Every MCP request is re-validated against Google and the caller's verified
email must be in ALLOWED_EMAILS, otherwise the request is rejected.

Each module (Keep, Contacts, Search Console, Analytics, PageSpeed, Play, AdSense, AdMob) turns itself on when its
credentials are set, unless DISABLED_MODULES names it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.oauth_proxy import OAuthProxy
from fastmcp.server.auth.providers.google import GoogleTokenVerifier

from . import admob, adsense, analytics, contacts, keep, pagespeed, play, search_console
from .config import env, env_list

log = logging.getLogger("google_extras_mcp")

EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"

# Claude.ai's OAuth callbacks. Restricting redirect URIs means that only Claude
# can complete the OAuth flow: a third-party MCP client could register itself,
# but would never receive an authorization code.
DEFAULT_REDIRECT_URIS = [
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
]


# --------------------------------------------------------------------------
# Authentication
# --------------------------------------------------------------------------


class AllowlistGoogleTokenVerifier(GoogleTokenVerifier):
    """Google token verifier that only accepts verified emails from an allowlist."""

    def __init__(self, *, allowed_emails: set[str], **kwargs: Any):
        super().__init__(**kwargs)
        self.allowed_emails = allowed_emails

    async def verify_token(self, token: str) -> AccessToken | None:
        result = await super().verify_token(token)
        if result is None:
            return None
        email = (result.claims.get("email") or "").lower()
        verified = str(result.claims.get("email_verified")).lower() == "true"
        if not verified or email not in self.allowed_emails:
            log.warning("Rejected Google account (unverified or not allowed): %s", email or "<none>")
            return None
        return result


def build_auth() -> OAuthProxy:
    allowed_emails = {e.lower() for e in env_list("ALLOWED_EMAILS")}
    if not allowed_emails:
        raise SystemExit("ALLOWED_EMAILS must list at least one Google account")

    client_id = env("GOOGLE_OAUTH_CLIENT_ID", required=True)
    verifier = AllowlistGoogleTokenVerifier(
        allowed_emails=allowed_emails,
        required_scopes=["openid", EMAIL_SCOPE],
        audience=client_id,
        # Re-check with Google at most every 5 minutes per token.
        cache_ttl_seconds=300,
    )
    return OAuthProxy(
        upstream_authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
        upstream_token_endpoint="https://oauth2.googleapis.com/token",
        upstream_client_id=client_id,
        upstream_client_secret=env("GOOGLE_OAUTH_CLIENT_SECRET", required=True),
        token_verifier=verifier,
        base_url=env("PUBLIC_BASE_URL", required=True),
        jwt_signing_key=env("JWT_SIGNING_KEY", required=True),
        allowed_client_redirect_uris=env_list("ALLOWED_REDIRECT_URIS", DEFAULT_REDIRECT_URIS),
        require_authorization_consent=True,
        valid_scopes=["openid", EMAIL_SCOPE],
        extra_authorize_params={"access_type": "offline", "prompt": "consent"},
    )


# --------------------------------------------------------------------------
# Modules
# --------------------------------------------------------------------------

# A module registers its tools on the server and returns its instructions, or
# returns None (registering nothing) when it isn't configured.
Module = Callable[[FastMCP], "str | None"]

MODULES: dict[str, Module] = {
    "play": play.setup,
    "keep": keep.setup,
    "contacts": contacts.setup,
    "search-console": search_console.setup,
    "analytics": analytics.setup,
    "pagespeed": pagespeed.setup,
    "adsense": adsense.setup,
    "admob": admob.setup,
}


def build_server(auth: OAuthProxy | None, modules: dict[str, Module]) -> FastMCP:
    disabled = {name.lower() for name in env_list("DISABLED_MODULES")}
    unknown = disabled - set(modules)
    if unknown:
        raise SystemExit(f"DISABLED_MODULES names unknown modules {sorted(unknown)}: "
                         f"use {', '.join(modules)}")
    mcp = FastMCP("Google Extras", auth=auth)
    parts = []
    for name, module in modules.items():
        if name in disabled:
            log.info("Module %s disabled by DISABLED_MODULES", name)
            continue
        text = module(mcp)
        if text:
            parts.append(text)
    if not parts:
        raise SystemExit(
            "No module is configured: set GOOGLE_EMAIL + GOOGLE_MASTER_TOKEN (Keep) "
            "and/or GOOGLE_CONTACTS_REFRESH_TOKEN (Contacts) "
            "and/or GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN (Search Console) "
            "and/or GOOGLE_ANALYTICS_REFRESH_TOKEN (Analytics) "
            "and/or GOOGLE_PAGESPEED_API_KEY (PageSpeed) "
            "and/or GOOGLE_PLAY_REFRESH_TOKEN (Google Play) "
            "and/or GOOGLE_ADSENSE_REFRESH_TOKEN (AdSense) "
            "and/or GOOGLE_ADMOB_REFRESH_TOKEN (AdMob), and check DISABLED_MODULES"
        )
    mcp.instructions = " ".join(parts)
    return mcp


def main() -> None:
    logging.basicConfig(
        level=env("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    public_host = env("PUBLIC_BASE_URL", required=True).split("://", 1)[-1].split("/", 1)[0]
    server = build_server(build_auth(), MODULES)
    server.run(
        transport="http",
        host=env("HOST", "127.0.0.1"),
        port=int(env("PORT", "8000")),
        path="/mcp",
        allowed_hosts=[public_host],
        show_banner=False,
    )


if __name__ == "__main__":
    main()
