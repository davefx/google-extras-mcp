# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Obtain (or renew) the refresh token of a module that uses an official Google API.

Keep is reached with a gpsoauth master token, but Contacts, Search Console, Analytics, Play, AdSense and AdMob use
official OAuth2: each needs a refresh token for the owner's account. This helper
runs the one-time code flow with the same OAuth client as the login proxy, and
stores the token in the env file (it is never printed).

Usage (run on the server, as root, so it can read/write the env file):

  1. google-extras-oauth-token authurl <module>
       Prints a Google consent URL. Open it in a browser, sign in as the owner
       account, and approve. You land on the redirect page with ?code=... in the
       address bar; copy that code.
  2. google-extras-oauth-token exchange <module> <code>
       Exchanges the code and stores the module's refresh token in the env file.
       Restart the service afterwards.

Modules: contacts, search-console, analytics, play, adsense, admob.

The redirect URI (--redirect, or OAUTH_REDIRECT_URI) must be a page that keeps
the ?code=... query visible, registered as an authorized redirect URI on the
OAuth client in the Google Cloud console, and the app must be "In production"
so the refresh token does not expire after 7 days.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DEFAULT_ENV = "/etc/google-extras-mcp/google-extras-mcp.env"

# module -> (OAuth scope, env variable that holds its refresh token)
MODULES = {
    "contacts": ("https://www.googleapis.com/auth/contacts", "GOOGLE_CONTACTS_REFRESH_TOKEN"),
    "search-console": ("https://www.googleapis.com/auth/webmasters",
                       "GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN"),
    "analytics": ("https://www.googleapis.com/auth/analytics.readonly",
                  "GOOGLE_ANALYTICS_REFRESH_TOKEN"),
    "play": ("https://www.googleapis.com/auth/androidpublisher "
             "https://www.googleapis.com/auth/playdeveloperreporting "
             "https://www.googleapis.com/auth/devstorage.read_only",
             "GOOGLE_PLAY_REFRESH_TOKEN"),
    "adsense": ("https://www.googleapis.com/auth/adsense.readonly", "GOOGLE_ADSENSE_REFRESH_TOKEN"),
    "admob": ("https://www.googleapis.com/auth/admob.readonly", "GOOGLE_ADMOB_REFRESH_TOKEN"),
}


def load(path: str) -> dict:
    d = {}
    with open(path) as f:
        for line in f:
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                d[k] = v
    return d


def write_env(path: str, key: str, value: str) -> None:
    lines = open(path).read().splitlines() if os.path.exists(path) else []
    pat = re.compile(rf"^\s*{re.escape(key)}=")
    lines = [l for l in lines if not pat.match(l)]
    lines.append(f"{key}={value}")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def main(argv: list[str] | None = None, *, module: str | None = None, prog: str | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog=prog, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["authurl", "exchange"])
    if module is None:
        parser.add_argument("module", choices=sorted(MODULES))
    parser.add_argument("code", nargs="?", help="authorization code (for 'exchange')")
    parser.add_argument("--env", default=DEFAULT_ENV, help="env file path")
    parser.add_argument(
        "--redirect",
        default=os.environ.get("OAUTH_REDIRECT_URI") or os.environ.get("CONTACTS_REDIRECT_URI"),
        help="redirect URI (default: $OAUTH_REDIRECT_URI)")
    args = parser.parse_args(argv)
    if not args.redirect:
        raise SystemExit("Give the redirect URI with --redirect or OAUTH_REDIRECT_URI")
    scope, key = MODULES[module or args.module]

    env = load(args.env)
    cid = env["GOOGLE_OAUTH_CLIENT_ID"]
    csec = env["GOOGLE_OAUTH_CLIENT_SECRET"]

    if args.command == "authurl":
        params = {
            "client_id": cid,
            "redirect_uri": args.redirect,
            "response_type": "code",
            "scope": scope,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "false",
        }
        print(AUTH_URL + "?" + urllib.parse.urlencode(params))
        return

    if not args.code:
        raise SystemExit("exchange needs the authorization code as an argument")
    data = urllib.parse.urlencode({
        "code": args.code,
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": args.redirect,
        "grant_type": "authorization_code",
    }).encode()
    try:
        resp = urllib.request.urlopen(TOKEN_URL, data=data, timeout=30)
        tok = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Exchange failed: {e.code} {e.read()[:300].decode('utf-8', 'replace')}")
    rt = tok.get("refresh_token")
    if not rt:
        raise SystemExit(f"No refresh_token returned (keys: {list(tok.keys())}). "
                         "Make sure prompt=consent and access_type=offline.")
    write_env(args.env, key, rt)
    print(f"{key} stored in {args.env}. Restart the service.")


if __name__ == "__main__":
    main()
