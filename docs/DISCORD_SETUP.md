# Discord Integration Setup & Operations

Learn2Play separates Discord integration into three independent operational stages:

1. **Account Linking (OAuth2 `identify` scope)** — `/api/me/discord/connect`, `/api/me/discord/callback`, `/api/me/discord`, `/api/me/discord/disconnect`
2. **Guild Membership Verification (Bot REST API)** — `/api/me/discord/guild-status`
3. **Private Voice Room Provisioning & Admin Recovery (Bot REST API)** — `/api/sessions/<id>/discord-channel`, `/api/admin/discord/rooms/<id>*`

A missing bot token or guild ID does **not** break OAuth account linking; keep troubleshooting separated by stage.

---

## Configuration Matrix

| Variable Name | Required / Optional | Purpose | Safe Example | Consequence if Missing | Server-Side Only |
| --- | --- | --- | --- | --- | --- |
| `DISCORD_LINKING_ENABLED` | Optional (default `false`) | Enables `/api/me/discord/*` routes and Settings UI panel | `true` | Linking routes return `404`; UI panel hidden | Yes (flag exposed to template as boolean) |
| `DISCORD_CLIENT_ID` | Required when linking enabled | Discord OAuth2 application client ID | `1571496625321414748` | `/connect` returns `503`; callback logs `oauth_configuration` and redirects `discord_link=unavailable` | Yes |
| `DISCORD_CLIENT_SECRET` | Required when linking enabled | Discord OAuth2 client secret for server-side token exchange | `<from-discord-developer-portal>` | `/connect` returns `503`; wrong secret causes HTTP `401` on `token_exchange` -> `discord_link=unavailable` | **Yes (STRICT)** |
| `DISCORD_REDIRECT_URI` | Required when linking enabled | Exact callback URI sent to Discord authorize & token endpoints | `https://learn2play-staging.onrender.com/api/me/discord/callback` | `/connect` returns `503`; mismatch with Discord Portal causes HTTP `400` on authorize or `token_exchange` | Yes |
| `DISCORD_SERVER_INVITE_URL` | Optional | Direct HTTPS invite button in Settings (`discord.gg/...` or `discord.com/invite/...`) | `https://discord.gg/exampleInvite` | Invite link omitted; invalid/non-HTTPS URLs are ignored | Exposed as link in Settings |
| `DISCORD_GUILD_ID` | Required for membership checks & rooms | 15-25 digit Discord server (guild) snowflake ID | `123456789012345678` | `/guild-status` returns `BOT_CONFIG_ERROR`; rooms return `503` | Yes |
| `DISCORD_BOT_TOKEN` | Required for membership checks & rooms | Discord bot REST API credential (`Authorization: Bot ...`) | `<from-discord-bot-tab>` | `/guild-status` returns `BOT_CONFIG_ERROR`; rooms return `503` | **Yes (STRICT)** |
| `DISCORD_SESSIONS_ENABLED` | Optional (default `false`) | Enables private voice room creation and admin recovery endpoints | `false` | Room endpoints return `404`; Sessions UI hides Discord room button | Yes (flag exposed to template as boolean) |

> [!WARNING]
> **`DISCORD_GUILD_TOKEN` is unused by Learn2Play.** If present in Render, remove it and set `DISCORD_GUILD_ID` (numeric Discord server ID) and `DISCORD_BOT_TOKEN` (Discord bot token) separately. Never place a token in `DISCORD_GUILD_ID`, and never wrap environment values in literal quotation marks (`"..."`).

---

## Discord Developer Portal Callback URLs

Register the **exact** callback path `/api/me/discord/callback` (note: **not** `/api/auth/discord/callback`):

- **Local development**: `http://127.0.0.1:5000/api/me/discord/callback`
- **Direct Render staging**: `https://learn2play-staging.onrender.com/api/me/discord/callback`
- **Vercel-fronted staging** (if users browse via Vercel): `https://<your-vercel-domain>/api/me/discord/callback`

### Critical Cross-Domain Cookie Rule (Vercel vs Render)

Learn2Play stores the Flask login session and single-use OAuth `state` inside a host-scoped cookie (`HttpOnly`, `SameSite=Lax`, `Secure=True` in production).

- If a user browses via `https://<your-vercel-domain>` while `DISCORD_REDIRECT_URI` points directly to `https://learn2play-staging.onrender.com/api/me/discord/callback`, the browser **will not send** the Vercel session cookie to Render on callback.
- Result: either `@login_required` redirects to `/auth`, or callback state validation fails with `stage=state_validation error_code=missing_session_state`.
- **Rule**: `DISCORD_REDIRECT_URI` MUST share the exact scheme and host that users actually browse, AND must be listed identically in Discord Developer Portal → OAuth2 → Redirects.
- Learn2Play emits a sanitized warning (`stage=oauth_configuration error_code=redirect_host_mismatch`) whenever `POST /api/me/discord/connect` sees a request host that differs from `DISCORD_REDIRECT_URI`'s host.

---

## OAuth2 Security Guarantees

- Requests **only** the `identify` scope.
- Enforces cryptographically random single-use `state` bound to `current_user.id` with a 600-second TTL, popped immediately upon callback.
- Rejects redirects on backend Discord HTTP requests (`NoDiscordRedirects`), enforces 8-second timeouts and 64 KiB response bounds.
- Discards the Discord access token immediately after `GET /api/v10/users/@me` and never persists it.
- Enforces 1-to-1 unique Discord account linking (`discord_accounts` table) without modifying Learn2Play user roles.

---

## Minimum Bot Permissions (No Administrator Permission)

Learn2Play uses Discord's REST API only; no Gateway bot process or privileged `GUILD_MEMBERS` intent is required for single-member lookup (`GET /guilds/{guild_id}/members/{user_id}`).

Do **not** grant the `Administrator` permission by default. Based on `Backend/discord/discord_oauth.py` (`build_private_voice_overwrites`, `create_private_voice_channel`, `delete_voice_channel`), the minimum guild permissions required for full membership + voice room operations are:

| Permission | Bit Value | Required By |
| --- | --- | --- |
| **View Channels** (`VIEW_CHANNEL`) | `1024` | Reading channels and applying `VIEW_CHANNEL` overwrites |
| **Manage Channels** (`MANAGE_CHANNELS`) | `16` | Creating (`POST /guilds/{id}/channels`) and deleting (`DELETE /channels/{id}`) voice channels |
| **Manage Roles** (`MANAGE_ROLES` / Manage Permissions) | `268435456` | Setting custom `permission_overwrites` on created channels |
| **Connect** (`CONNECT`) | `1048576` | Applying `CONNECT` permission overwrites |
| **Speak** (`SPEAK`) | `2097152` | Applying `SPEAK` permission overwrites |
| **Video / Stream** (`STREAM`) | `512` | Applying `STREAM` permission overwrites |
| **Use Voice Activity** (`USE_VAD`) | `33554432` | Applying `USE_VAD` permission overwrites |

- **Combined minimum permission integer**: `305136656` (membership-only checks require only that the bot is in the guild without channel-management permissions).
- **Role Hierarchy & Overwrite Caveat**: Private voice channels deny `@everyone` `VIEW_CHANNEL | CONNECT` and allow only the student and provider snowflakes (3 exact overwrites verified for provenance). Before enabling `DISCORD_SESSIONS_ENABLED=true` in staging, test in a dedicated staging guild to verify that the bot's role can `GET` and `DELETE` created private channels without `Administrator` and document any server-owner/admin visibility expectations.

---

## Room Eligibility & Operational Safeguards

- Paid appointments **cannot** open Discord voice rooms while `PAYMENT_DEMO=true`.
- Rooms require: accepted/scheduled upcoming session, approved provider for the booking's role, active student, no open attendance dispute, satisfied payment, both users linked and verified in the configured guild.
- Ambiguous create outcomes (timeout/5xx/unverified 2xx) remain in `provisioning` state to prevent duplicate channels; administrators resolve them via:
  - `GET /api/admin/discord/rooms/<booking_id>`
  - `POST /api/admin/discord/rooms/<booking_id>/recover` (JSON `{"channel_id": "..."}`)
  - `POST /api/admin/discord/rooms/<booking_id>/cleanup` (idempotent; treats confirmed 404/10003 as removed)
- Unlinking Discord is blocked (`409`) while an account has an active `provisioning` or `ready` voice room.

---

## Sanitized Operator Diagnostics

Server logs emit structured `discord_diagnostic` lines containing only safe fields (`stage`, `event`, `outcome`, `error_code`, `exception`, `correlation_id`, optional allowlisted `provider_error`, `http_status`, and `retry_after`). Error redirects also pass a non-sensitive `discord_ref=<correlation_id>` for operator lookup:

- `configuration_error` / `configuration_warning` — missing settings, quoted values, invalid redirect URI, host mismatch warning
- `authorization_denied` — user cancelled (`access_denied`) or provider authorization error
- `state_validation_failed` — `missing_session_state`, `user_mismatch`, `state_expired`, `state_mismatch`
- `missing_authorization_code` — missing, duplicate, or invalid length OAuth code
- `token_exchange_invalid_client` — HTTP 401 or allowlisted `provider_error=invalid_client` (check `DISCORD_CLIENT_ID` / `DISCORD_CLIENT_SECRET`)
- `token_exchange_invalid_grant` — allowlisted `provider_error=invalid_grant` (redirect URI mismatch, expired/replayed code)
- `token_exchange_failed` — other HTTP 400/403/5xx, non-JSON error page, or malformed token response
- `identity_request_failed` — HTTP error on `GET /api/v10/users/@me`
- `identity_validation_failed` — missing or invalid Discord snowflake ID
- `discord_rate_limited` — HTTP 429; logs bounded `retry_after`, `rate_limit_limit`, `rate_limit_remaining`, `rate_limit_reset_after`, `rate_limit_scope`, `rate_limit_global`, `content_type`, `response_format` (`json`/`html`/`other`/`empty`), allowlisted `discord_error_code`, and evidence-based `upstream_proxy_hint` (`cloudflare_edge_429`, `shared_or_global_scope`, `discord_api_json`, `cloudflare_proxied_unclassified`, or `insufficient_headers`). Missing headers never claim a specific rate-limit source.
- `network_timeout` / `network_connection_error` — outbound timeout or connection failure
- `discord_account_already_linked` — 1-to-1 unique Discord identity conflict
- `database_link_failed` — inactive user or database commit error
- `discord_link_success` — linked account persisted cleanly (`INFO`)

Secrets, bot tokens, OAuth codes, access tokens, state values, cookies, full callback URLs, and raw Discord responses are **never** logged. Gunicorn uses `gunicorn.conf.py` (`%(U)s` query-free path, no `Referer`) to prevent OAuth callback query strings from appearing in application WSGI access logs; note that Render's platform-level edge HTTP logs are controlled by Render and may still record request query strings independently.

---

## HTTP 429 Cooldown Protection & Controlled Local vs Render Comparison

### Multi-Worker Rate-Limit & Duplicate-Callback Guard

`Backend/discord/discord_guard.py` enforces two server-side safeguards across Gunicorn workers sharing a container (using a local SQLite guard store in the OS temp directory—zero paid dependencies, zero database schema migrations):

1. **Duplicate callback suppression**: Atomically claims the SHA-256 digest of each validated OAuth `state` before calling `POST /api/v10/oauth2/token`, ensuring concurrent duplicate callbacks across workers never trigger more than one token exchange.
2. **Scoped cooldown enforcement**:
   - Always applies a cooldown to the requesting user for `Retry-After` (or a safe 60-second fallback when missing).
   - Applies a shared/global cooldown across all users **only** when Discord's response positively confirms `X-RateLimit-Global: true`, `X-RateLimit-Scope: shared|global`, or a confirmed Cloudflare HTML 429 (`upstream_proxy_hint=cloudflare_edge_429`). When scope headers are absent, unrelated users are **not** blocked.
   - `GET /api/me/discord` returns active cooldown metadata so Settings restores the live countdown after page refresh and disables **Link Discord** until the cooldown expires (without auto-retrying).

### Controlled Local Environment Comparison Procedure

To distinguish Render shared-egress IP rate limits from application or Discord app-level limits (wait until any active provider cooldown has expired first):

1. Ensure `http://127.0.0.1:5000/api/me/discord/callback` is registered in **Discord Developer Portal → OAuth2 → Redirects**.
2. Open a fresh terminal in the repository root with an **isolated local SQLite database** (do **not** set `DATABASE_URL` to Supabase or production):
   ```powershell
   $env:APP_ENV = "development"
   Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
   $env:DISCORD_LINKING_ENABLED = "true"
   $env:DISCORD_CLIENT_ID = "<your-discord-client-id>"
   $env:DISCORD_CLIENT_SECRET = "<your-discord-client-secret>"
   $env:DISCORD_REDIRECT_URI = "http://127.0.0.1:5000/api/me/discord/callback"
   .\.venv\Scripts\python.exe scripts/check_configuration.py
   .\.venv\Scripts\python.exe -m flask --app wsgi:app run --host 127.0.0.1 --port 5000
   ```
3. Browse to `http://127.0.0.1:5000`, sign in with a disposable local account, open **Settings → Roles & Access**, and click **Link Discord** **once**.
4. Record the exact outcome:
   - **Local succeeds (`discord_link=linked`) while Render Free returns HTTP 429** (especially with `response_format=html` + `upstream_proxy_hint=cloudflare_edge_429` or `rate_limit_scope=shared`/`global` and multi-minute `retry_after`): strongly indicates shared outbound NAT IP rate limiting on Render Free rather than an application defect.
   - **Both Local and Render return HTTP 429** with `response_format=json` and `rate_limit_scope=user` or `global`: indicates a Discord application-level or account-level restriction rather than Render egress IP sharing.
   - **Never** repeat rapid attempts while a cooldown is active; inspect the `discord_diagnostic` log line first.
