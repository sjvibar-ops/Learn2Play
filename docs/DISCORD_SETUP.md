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
- `discord_rate_limited` — HTTP 429 (includes bounded `retry_after`)
- `network_timeout` / `network_connection_error` — outbound timeout or connection failure
- `discord_account_already_linked` — 1-to-1 unique Discord identity conflict
- `database_link_failed` — inactive user or database commit error
- `discord_link_success` — linked account persisted cleanly (`INFO`)

Secrets, bot tokens, OAuth codes, access tokens, state values, cookies, full callback URLs, and raw Discord responses are **never** logged. Gunicorn uses `gunicorn.conf.py` (`%(U)s` query-free path, no `Referer`) to prevent OAuth callback query strings from appearing in application WSGI access logs; note that Render's platform-level edge HTTP logs are controlled by Render and may still record request query strings independently.
