# Environment Variables Reference

All configuration is read from the OS process environment in `Backend/config.py`. See `.env.example` for a copyable template with safe placeholders.

Run `python scripts/check_configuration.py` from the repository root to validate your environment offline without revealing secrets.

---

## Application & Deployment

| Variable | Default | Required | Notes |
| --- | --- | --- | --- |
| `APP_ENV` | `development` | Recommended | `development`, `testing`, or `production` |
| `SECRET_KEY` | Ephemeral (dev only) | **Yes in prod** | Must be >= 32 characters when `APP_ENV=production`, `RENDER=true`, or `VERCEL=1` |
| `PORT` | `5000` (Render sets automatically) | Platform | Bound by Gunicorn (`-b 0.0.0.0:$PORT`) |
| `PYTHON_VERSION` | `3.12.10` | Platform | Pin Python 3.12 on Render |
| `RENDER` / `VERCEL` | Unset | Platform | Automatically enables production security checks (`Secure` cookies, DB URL guard) |

## Database

| Variable | Default | Required | Notes |
| --- | --- | --- | --- |
| `DATABASE_URL` | `sqlite:///<repo-root>/learn2play.db` (non-prod) | **Yes in prod** | Must be valid PostgreSQL URL in production; normalized to `postgresql+psycopg://` |

## Google OAuth (OpenID Connect)

| Variable | Default | Required | Notes |
| --- | --- | --- | --- |
| `GOOGLE_SIGN_IN_ENABLED` | `false` | Optional | Set `true` to enable `/api/auth/google/*` |
| `GOOGLE_CLIENT_ID` | `""` | When enabled | OAuth client ID |
| `GOOGLE_CLIENT_SECRET` | `""` | When enabled | Server-only OAuth client secret |
| `GOOGLE_REDIRECT_URI` | `""` | When enabled | Exact callback URL ending in `/api/auth/google/callback` |

## Discord OAuth & Bot

| Variable | Default | Required | Notes |
| --- | --- | --- | --- |
| `DISCORD_LINKING_ENABLED` | `false` | Optional | Set `true` to enable `/api/me/discord/*` |
| `DISCORD_CLIENT_ID` | `None` | When linking enabled | Discord application client ID |
| `DISCORD_CLIENT_SECRET` | `None` | When linking enabled | Server-only OAuth client secret |
| `DISCORD_REDIRECT_URI` | `None` | When linking enabled | Exact callback URL ending in `/api/me/discord/callback` |
| `DISCORD_SERVER_INVITE_URL` | `None` | Optional | Direct HTTPS `discord.gg/...` or `discord.com/invite/...` link |
| `DISCORD_GUILD_ID` | `None` | For guild check / rooms | 15-25 digit numeric server snowflake |
| `DISCORD_BOT_TOKEN` | `None` | For guild check / rooms | Server-only Discord bot token |
| `DISCORD_SESSIONS_ENABLED` | `false` | Optional | Set `true` only after staging guild permission & cleanup validation |

## Supabase Storage

| Variable | Default | Required | Notes |
| --- | --- | --- | --- |
| `SUPABASE_URL` | `""` | For Storage features | HTTPS Supabase project URL (`https://<ref>.supabase.co`) |
| `SUPABASE_SERVICE_ROLE_KEY` | `""` | For Storage features | Server-only key; never expose to frontend |

## Payments

| Variable | Default | Required | Notes |
| --- | --- | --- | --- |
| `PAYMENT_DEMO` | `true` | Optional | Fail-safe demo mode; suppresses QR retrieval and blocks paid Discord rooms when `true`. Set `false` explicitly to serve private QR |
| `PAYMENT_QR_BUCKET` | `""` | When `PAYMENT_DEMO=false` | Private Supabase bucket (`payment-qr`), must differ from receipts bucket |
| `PAYMENT_QR_OBJECT` | `""` | When `PAYMENT_DEMO=false` | Flat `.png`/`.jpg`/`.jpeg` filename inside `PAYMENT_QR_BUCKET` |
| `PAYMENT_RECEIPTS_BUCKET` | `payment-receipts` | Optional | Private Supabase bucket for uploaded receipts |
| `PAYMENT_INSTRUCTIONS` | Built-in guidance text | Optional | Shown on payment detail page once QR loads |
| `PAYMENT_RECEIPTS_LOCAL_ENABLED` | `false` | Dev only | Forbidden outside `APP_ENV=development` |
| `PAYMENT_RECEIPTS_LOCAL_DIR` | `""` | When local receipts enabled | Must reside inside the OS temporary directory |
| `PAYMENT_LEDGER_APPROVAL_ENABLED` | `false` | Optional | Keep `false` until PostgreSQL `c83d9f2a71e4` prerequisites are verified |

## JaaS Video Calling

| Variable | Default | Required | Notes |
| --- | --- | --- | --- |
| `JAAS_APP_ID` | `""` | For JaaS meetings | 8x8 JaaS App ID |
| `JAAS_API_KEY_ID` | `""` | For JaaS meetings | 8x8 JaaS API Key ID |
| `JAAS_PRIVATE_KEY` | `""` | For JaaS meetings | RSA PEM private key (escaped `\n` normalized automatically) |
