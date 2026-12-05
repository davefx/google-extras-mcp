# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Interactive helper to obtain a Google master token for gkeepapi.

1. Open https://accounts.google.com/EmbeddedSetup in a browser and sign in.
2. After "I agree", open DevTools → Application → Cookies and copy the value
   of the `oauth_token` cookie (starts with "oauth2_4/").
3. Run this script and paste it. With --write ENV_FILE the token is stored
   straight into that file (GOOGLE_MASTER_TOKEN=...) and never printed.
"""

import argparse
import getpass
import os
import re
import secrets
from pathlib import Path

import gpsoauth


def write_env(path: Path, key: str, value: str) -> None:
    lines = path.read_text().splitlines() if path.exists() else []
    pattern = re.compile(rf"^\s*{re.escape(key)}=")
    lines = [line for line in lines if not pattern.match(line)]
    lines.append(f"{key}={value}")
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", help="Google account email")
    parser.add_argument("--write", type=Path, metavar="ENV_FILE", help="store the token in this env file")
    args = parser.parse_args()

    email = args.email or input("Google account email: ").strip()
    oauth_token = getpass.getpass("oauth_token cookie value (hidden): ").strip()
    response = gpsoauth.exchange_token(email, oauth_token, secrets.token_hex(8))
    token = response.get("Token")
    if not token:
        raise SystemExit(f"Exchange failed: {response.get('Error', response)}")
    if args.write:
        write_env(args.write, "GOOGLE_MASTER_TOKEN", token)
        print(f"Master token stored in {args.write}")
    else:
        print("\nGOOGLE_MASTER_TOKEN=" + token)


if __name__ == "__main__":
    main()
