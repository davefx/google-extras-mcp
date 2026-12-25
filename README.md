# google-extras-mcp

A remote [MCP](https://modelcontextprotocol.io) server for the parts of your Google account that
Claude's official connectors don't cover: **Google Keep**, **Google Contacts**, **Google
Search Console**, **Google Analytics**, **PageSpeed Insights / Chrome UX Report**, **Google Play**, **AdSense** and **AdMob**. You run it on
your own machine and add it to **Claude.ai** as a custom connector, so it works on the web and in
the mobile apps, for your account only.

> **Unofficial.** This project is not affiliated with Google or Anthropic. The Keep module uses
> Keep's **internal, undocumented API** (through [gkeepapi](https://github.com/kiwiz/gkeepapi)),
> which Google can change or block at any time, and which needs a *master token* with broad
> access to your account. Read "Security model" before you deploy it. It's a personal project,
> shared as is, with no promise of support.

## Modules

Each module turns itself on when its credentials are set. Configure any of them. To switch a
configured module off without removing its credentials, list it in `DISABLED_MODULES`
(comma-separated: `keep`, `contacts`, `search-console`, `analytics`, `pagespeed`, `play`, `adsense`,
`admob`) and restart.
Claude.ai can also turn single tools off in the connector's settings.

| Module | Google API | Credentials | Tools |
|---|---|---|---|
| Keep | Internal, unofficial (gkeepapi) | `GOOGLE_EMAIL` + `GOOGLE_MASTER_TOKEN` | `search_notes`, `get_note`, `list_labels`, `create_note`, `create_list`, `update_note`, `add_list_items`, `set_list_item`, `move_list_item`, `reorder_list_items`, `set_list_item_parent`, `share_note`, `trash_note` |
| Contacts | Official People API | `GOOGLE_CONTACTS_REFRESH_TOKEN` | `search_contacts`, `list_contacts`, `get_contact`, `create_contact`, `update_contact` |
| Search Console | Official Search Console API | `GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN` | `list_sites`, `search_analytics`, `inspect_url`, `list_sitemaps`, `submit_sitemap` |
| Analytics (GA4) | Official Analytics Admin + Data APIs | `GOOGLE_ANALYTICS_REFRESH_TOKEN` | `list_analytics_properties`, `run_report`, `run_realtime_report`, `get_analytics_fields` |
| PageSpeed | Official PageSpeed Insights + Chrome UX Report APIs | `GOOGLE_PAGESPEED_API_KEY` | `pagespeed`, `crux_record`, `crux_history` |
| Google Play | Official Play Android Developer + Play Developer Reporting APIs | `GOOGLE_PLAY_REFRESH_TOKEN` (+ `GOOGLE_PLAY_REPORTS_BUCKET`) | `list_play_apps`, `list_reviews`, `reply_to_review`, `get_vitals`, `list_error_issues`, `list_releases` (+ `get_installs`, `get_ratings`, `get_review_history`) |
| AdSense | Official AdSense Management API v2 | `GOOGLE_ADSENSE_REFRESH_TOKEN` | `list_adsense_accounts`, `adsense_report`, `adsense_payments`, `adsense_alerts` |
| AdMob | Official AdMob API v1 | `GOOGLE_ADMOB_REFRESH_TOKEN` | `list_admob_accounts`, `admob_network_report` |

### Keep

* **Notes and checklists**: search, read, create, update, archive, pin, color, labels, trash.
  Nothing is ever deleted permanently.
* **List order.** `add_list_items` takes an optional `position` (0 = first; omitted = last).
  `move_list_item` moves one item to a position. `reorder_list_items` puts the given items
  first, in that order, and keeps the rest after them in their current order. Positions count
  among siblings: the top-level items, or the subitems of one parent. A top-level item moves
  with its subitems.
* **Subitems.** Each list item reports its `parent_id`. `add_list_items` takes `parent_id` to
  create subitems, and `set_list_item_parent` nests an item under another or takes it out again.
  Keep allows only one level of nesting.
* **Sharing.** Notes report `shared`, `shared_with_family` and `collaborators` (owner,
  collaborators, pending invitations, and the family group). `search_notes` can filter by
  `shared`. `share_note` adds or removes collaborators by email, and shares or unshares the note
  with your Google **family group** (`family_group: true/false`). The family group's address is
  taken from any note already shared with it; if there is none, set `KEEP_FAMILY_GROUP_EMAIL`.
* **Safe mode** (default): notes created through the server get the `keep-mcp` label
  (`KEEP_LABEL`), and only notes with that label can be changed, shared or trashed. Every note
  can be read. `UNSAFE_MODE=true` lifts the restriction.

### Contacts

Search, list, read, create and update contacts. Contacts are never deleted through the server.

### Search Console

* `list_sites`: your properties and your permission on each.
* `search_analytics`: clicks, impressions, CTR and average position, grouped by query, page,
  country, device, date or search appearance, with filters and any date range (the last 28 days
  by default). Web, image, video, news, Discover and Google News results.
* `inspect_url`: whether Google has indexed a URL, and if not why; last crawl, robots.txt and the
  canonical Google chose.
* `list_sitemaps` and `submit_sitemap`.

Tools take a property as Search Console names it (`sc-domain:example.com`,
`https://example.com/`), a bare host, or any URL inside it. Properties and sitemaps are never
removed through the server.

### Analytics (GA4)

Read-only (`analytics.readonly`).

* `list_analytics_properties`: the GA4 properties you can read.
* `run_report`: any metrics and dimensions over any date range, with filters, ordering, paging
  and totals.
* `run_realtime_report`: what is happening in the last 30 minutes.
* `get_analytics_fields`: the dimensions and metrics a property offers, including custom ones.

Tools take a property's numeric id or (part of) its name.

### PageSpeed

Public data only, for any URL, with an API key (no OAuth).

* `pagespeed`: a Lighthouse run (mobile or desktop): scores, lab metrics, the failing audits with
  the biggest savings first, and Chrome's field data for the page and its origin.
* `crux_record`: real Chrome users' Core Web Vitals over the last 28 days (75th percentile and
  good / needs improvement / poor shares), for a page or a whole origin.
* `crux_history`: their weekly trend over about six months.

A bare host (`example.com`) means the whole origin; a page with too little traffic falls back
to its origin.

### Google Play

* `list_play_apps`: your apps and their package names.
* `list_reviews`: reviews with text from the last 7 days (an API limit), optionally only the
  unanswered ones or translated.
* `reply_to_review`: publishes your public reply (up to 350 characters). It is the only change the
  module can make.
* `get_vitals`: daily crash or ANR rate, user-perceived rate and users, optionally broken down by
  version, Android version, device, country...
* `list_error_issues`: crash, ANR and non-fatal clusters, most reported first.
* `list_releases`: tracks and releases, read through a temporary edit that is always discarded.

Tools take a package name or (part of) the app's name. The Google account needs access to the
apps in the Play Console.

The Play APIs give no installs or ratings. Those, and the full review history, come from the
monthly reports Play exports to a Cloud Storage bucket of your developer account (updated daily,
1-2 days behind). Set `GOOGLE_PLAY_REPORTS_BUCKET` to it (Play Console → Download reports →
Copy Cloud Storage URI; `gs://pubsite_prod_...` as copied is fine) to add:

* `get_installs`: daily installs, uninstalls, upgrades and active devices, or one line per
  country, app version, Android version, device, language or carrier.
* `get_ratings`: each day's average rating and the running total average.
* `get_review_history`: every review in a date range, filterable by stars or unanswered.

Columns come from each report's header, so they follow whatever Google exports.

### AdSense and AdMob

Read-only (`adsense.readonly`, `admob.readonly`): the modules never change an ad setting.

* `list_adsense_accounts`: your AdSense accounts, their time zone and their sites.
* `adsense_report`: earnings, page views, page RPM, impressions, clicks and CTR (or any other
  AdSense metric), by date, site, ad unit, country... with totals. `domain` keeps one site.
* `adsense_payments`: the unpaid balance and past payments.
* `adsense_alerts`: account alerts and policy issues (pages with restricted ad serving).
* `list_admob_accounts`: your AdMob accounts and their apps, with the store package name.
* `admob_network_report`: earnings, impressions, clicks, eCPM, ad requests, match rate and show
  rate, by date, app, ad unit, country, format... with totals. `app` takes a package name
  (`com.example.app`), an AdMob app id or the app's name.

Both reports take dates as `YYYY-MM-DD`, `today`, `yesterday` or `NdaysAgo` in the account's time
zone, give money in the account's currency (with its code), and can compare with the period of
the same length just before (`compare_previous`). Figures arrive about a day late, and a
day without ad traffic has none either: each report says the last day with figures, and when a
period has none it says so (`has_data: false`) instead of reporting zeros.

## Security model

| Layer | What it does |
|---|---|
| Cloudflare Tunnel | No ports open on your router. Your home IP is never exposed. |
| Cloudflare WAF (optional) | `/mcp`, `/token` and `/register` answer only Anthropic's egress IPs. |
| Restricted OAuth redirect URIs | Only Claude's callback (`claude.ai` / `claude.com`) can complete login. Any other MCP client is refused when it tries to register. |
| Google login + **email allowlist** | Every MCP request is checked against Google. The account must have a verified email listed in `ALLOWED_EMAILS`. Anyone else gets `401`. |
| Consent screen | You must approve each new client before it is sent on to Google. |
| Keep safe mode (default) | Only notes with the `keep-mcp` label can be changed. |
| systemd hardening | The service runs as an unprivileged user with a read-only filesystem. Secrets live in a `0600` file. |

The secret that matters most is the **Keep master token**. It gives broad access to your Google
account, not just Keep. It lives only in the server's env file. Back that machine up carefully,
and if the token is ever exposed, revoke it (see "Revoking access").

---

The steps below use a Proxmox LXC and a Cloudflare Tunnel, which is how I run it. Any Debian
machine and any way to publish an HTTPS hostname will do. Replace `mcp.example.com` with your
hostname and `you@gmail.com` with your Google account.

## 1. Install

* A Debian 12 or 13 machine or container (an **unprivileged** LXC with 1 vCPU, 512 MB RAM and
  4 GB disk is plenty). It needs outbound internet only.
* Copy this repository onto it, then run as root:

```bash
./deploy/install.sh
```

This creates the `google-extras-mcp` user and service, the virtualenv in
`/opt/google-extras-mcp`, and `/etc/google-extras-mcp/google-extras-mcp.env` with a fresh
`JWT_SIGNING_KEY`.

## 2. Create the Google OAuth client (used to log you in)

In <https://console.cloud.google.com/>:

1. Create a project.
2. **Google Auth Platform → Branding / Audience**: User type **External**. Under *Data access*,
   add the scopes `openid` and `.../auth/userinfo.email`. These are non-sensitive, so Google
   doesn't need to verify the app.
   * **Audience → Publishing status:** leave it in *Testing* and add your account as the only
     test user. Google itself then blocks every other account, on top of this server's
     allowlist. (If you enable Contacts, see step 6: it needs the app *In production*.)
3. **Clients → Create client → Web application**, with authorized redirect URI
   `https://mcp.example.com/auth/callback`.
4. Put the client ID and secret into `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET`,
   and fill in `ALLOWED_EMAILS` and `PUBLIC_BASE_URL` in the env file.

## 3. Keep: get the master token

You can do this on your desktop or on the server, with the package installed:

1. Open <https://accounts.google.com/EmbeddedSetup> and sign in with your account.
2. Click "I agree". The page may then spin forever. That's fine.
3. Open DevTools → Application → Cookies → `accounts.google.com` and copy the `oauth_token`
   value (it starts with `oauth2_4/`). It's only valid for a few minutes.
4. On the server, as root, run:

   ```bash
   /opt/google-extras-mcp/venv/bin/google-extras-keep-token \
       --email you@gmail.com --write /etc/google-extras-mcp/google-extras-mcp.env
   ```

   and paste the value. The token is written straight into the env file and never printed.
5. Set `GOOGLE_EMAIL` in the env file, then start the service:

```bash
systemctl enable --now google-extras-mcp
journalctl -u google-extras-mcp -f
```

## 4. Publish it: Cloudflare Tunnel

On the server:

```bash
# Install cloudflared (official Debian repository)
mkdir -p --mode=0755 /usr/share/keyrings
curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" \
  > /etc/apt/sources.list.d/cloudflared.list
apt-get update && apt-get install -y cloudflared
```

A **locally managed** tunnel doesn't need Zero Trust onboarding:

```bash
cloudflared tunnel login                 # open the URL, pick your zone, click Authorize
cloudflared tunnel create google-extras-mcp
cloudflared tunnel route dns google-extras-mcp mcp.example.com
mkdir -p /etc/cloudflared && mv ~/.cloudflared/<TUNNEL_ID>.json /etc/cloudflared/
cat > /etc/cloudflared/config.yml <<EOF
tunnel: <TUNNEL_ID>
credentials-file: /etc/cloudflared/<TUNNEL_ID>.json
no-autoupdate: true
ingress:
  - hostname: mcp.example.com
    service: http://127.0.0.1:8000
  - service: http_status:404
EOF
cloudflared service install && systemctl enable --now cloudflared
shred -u ~/.cloudflared/cert.pem         # the zone cert isn't needed to run the tunnel
```

Check it: `curl https://mcp.example.com/.well-known/oauth-protected-resource/mcp` should return
JSON, and `curl -X POST https://mcp.example.com/mcp` should return `401` (or `403` once the WAF
rule below is active).

> Don't put **Cloudflare Access** (Zero Trust login) in front of this hostname. Claude's
> servers can't pass an Access login, so the connector would break. Google OAuth handles
> authentication instead.

### Optional, recommended: Cloudflare WAF rule

In your zone, **Security → WAF → Custom rules → Create rule**, *Edit expression*, action
**Block**:

```
(http.host eq "mcp.example.com"
 and (starts_with(http.request.uri.path, "/mcp")
      or http.request.uri.path in {"/token" "/register"})
 and not ip.src in {160.79.104.0/21 2607:6bc0::/48})
```

These endpoints are only ever called by Anthropic's servers. `/authorize`, `/consent` and
`/auth/callback` must stay open because your own browser opens them while you log in.
Anthropic's egress range is shared by every Claude user, so this rule only filters out noise;
the allowlist is what keeps people out. If connecting fails while the rule is active, first try
removing `/token` and `/register` from it. Anthropic's current ranges:
<https://platform.claude.com/docs/en/api/ip-addresses>.

## 5. Add the connector in Claude

1. On claude.ai, go to **Settings → Connectors → Add custom connector**.
2. Give it a name and the URL `https://mcp.example.com/mcp`. Leave the advanced OAuth fields
   empty.
3. Click *Connect*, approve the consent page, then sign in with Google.
4. The connector shows up in the Claude mobile apps too (same account).

Claude reads the tool list when a conversation starts: after an update that adds tools, open a
new conversation to see them.

To let another person in, add their Google account to `ALLOWED_EMAILS` and restart the
service. Note that they'll be using **your** Keep, Contacts, Search Console, Analytics, Play,
AdSense and AdMob.

## 6. Contacts, Search Console, Analytics, Play, AdSense, AdMob and PageSpeed (optional)

These modules use Google's **official APIs**, not the master token (a master-token flow is
rejected for them: Google bills it to its own project, which you can't configure). Each needs a
normal OAuth2 refresh token for your account, from the same OAuth client that logs you in.

1. **Enable the APIs** you want in the project (APIs & Services → Library): **People API** for
   Contacts, **Google Search Console API** for Search Console, **Google Analytics Admin API** and
   **Google Analytics Data API** for Analytics, **Google Play Android Developer API** and **Google
   Play Developer Reporting API** for Play, **AdSense Management API** for AdSense, **AdMob API**
   for AdMob.
2. **Google Auth Platform → Data access**: add the scopes you need: `.../auth/contacts`,
   `.../auth/webmasters`, `.../auth/analytics.readonly`, `.../auth/androidpublisher`,
   `.../auth/playdeveloperreporting`, `.../auth/devstorage.read_only` (for Play's reports),
   `.../auth/adsense.readonly` and `.../auth/admob.readonly`. They are *sensitive* scopes.
3. **Branding**: fill in the app home page and a privacy policy URL (required before you can
   publish). Then **Audience → Publishing status → Publish app** (*In production*). This
   matters: in *Testing*, refresh tokens for sensitive scopes expire after 7 days. Unverified is
   fine for a single owner; you click past a one-time "unverified app" warning.
4. Temporarily add a redirect URI you can read the code back from (a page of your own that keeps
   the `?code=...` query visible) to the OAuth client, then run on the server as root, once per
   module (`contacts`, `search-console`, `analytics`, `play`, `adsense` or `admob`):

   ```bash
   T=/opt/google-extras-mcp/venv/bin/google-extras-oauth-token
   export OAUTH_REDIRECT_URI=https://your-site.example/
   $T authurl search-console           # open it, approve, copy the code
   $T exchange search-console <code>   # stores the refresh token (never printed)
   systemctl restart google-extras-mcp
   ```

   Then remove that temporary redirect URI again.

**PageSpeed** only needs an API key: enable the **PageSpeed Insights API** and the **Chrome UX
Report API** in the project, create a key (APIs & Services → Credentials → Create credentials →
API key), restrict it to those two APIs, and set it as `GOOGLE_PAGESPEED_API_KEY`.

## Monitoring (optional)

- **Is the server up?** Watch `https://mcp.example.com/.well-known/oauth-authorization-server`:
  it answers 200 without logging in. `/mcp` needs a login, and the WAF rule blocks it.
- **Do the Google credentials still work?** The server stays up when a token is
  revoked, so `google-extras-check` makes one light, read-only call per configured
  module and exits with 1 if any fails (after 3 attempts). To run it daily:
  `systemctl enable --now google-extras-check.timer`.
  Set `HEALTH_PUSH_URL` to the URL of an [Uptime Kuma](https://github.com/louislam/uptime-kuma)
  *push* monitor to be told; give the monitor a heartbeat interval a bit over a day (e.g. 90000 s),
  so that it also warns when the check itself stops running. The report is
  sent with POST, so that no cache answers for the monitor. Only module names are
  sent; the errors are in `journalctl -u google-extras-check`.

## Revoking access

* Remove someone: take them out of `ALLOWED_EMAILS` and restart. They're cut off within
  5 minutes (token check cache).
* Log out every client: change `JWT_SIGNING_KEY` and restart.
* Leaked master token: change your Google password, which revokes master tokens, or remove the
  device in <https://myaccount.google.com/device-activity>. Then generate a new token.
* Revoke Contacts, Search Console, Analytics, Play, AdSense or AdMob: remove the app at
  <https://myaccount.google.com/permissions>, then clear the module's `GOOGLE_*_REFRESH_TOKEN`
  and restart.

## Development

```bash
uv venv && uv pip install -e . pytest pytest-asyncio
.venv/bin/pytest
```

The tests use fakes for Keep and the Google APIs; they never touch a real account. To run the
server locally, set the variables from `deploy/google-extras-mcp.env.example`, with
`PUBLIC_BASE_URL` pointing to a tunnel, and run `google-extras-mcp`.

### A note on gkeepapi

gkeepapi 0.17 loses note collaborators when it restores a saved state, and drops the field that
identifies the family group. `keep/sharing.py` patches both until
[kiwiz/gkeepapi#194](https://github.com/kiwiz/gkeepapi/pull/194) is released.

## License

Copyright (C) 2026 David Marín Carreño

This program is free software: you can redistribute it and/or modify it under the terms of the
GNU Affero General Public License as published by the Free Software Foundation, either version 3
of the License, or (at your option) any later version. See [LICENSE](LICENSE).

In short: if you modify it and let others use it, including as a hosted service, you must
publish your source code under the same license and keep this copyright notice.
