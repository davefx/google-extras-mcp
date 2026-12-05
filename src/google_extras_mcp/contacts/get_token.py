# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""google-extras-contacts-token: shortcut for `google-extras-oauth-token ... contacts`.

  google-extras-contacts-token authurl
  google-extras-contacts-token exchange <code>
"""

from ..oauth_token import main as _main


def main() -> None:
    _main(module="contacts", prog="google-extras-contacts-token")


if __name__ == "__main__":
    main()
