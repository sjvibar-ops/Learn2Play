# Staging Handoff & Remaining Manual Actions

This handoff documents everything completed locally on branch `refactor/staging-organization-integrations` (from `release/staging-routing` @ `3fd90083796dfe07f1a58eae0f9d483b942a9851`) and the **external manual configuration steps** still required before live staging Discord linking and payment QR retrieval can be verified.

---

## Confirmed Root Causes vs External Configuration Required

### 1. Discord OAuth Linking (`discord_link=unavailable`)
- **Confirmed Code Defects Fixed Locally**:
  - `Backend/discord/discord_accounts.py` previously swallowed `DiscordConfigurationError` and `DiscordOAuthError` with zero server logging, hiding whether failure occurred during configuration, token exchange (e.g., HTTP 400 `redirect_uri` mismatch vs HTTP 401 bad `DISCORD_CLIENT_SECRET`), identity fetch, or DB commit. Structured sanitized diagnostics (`discord_diagnostic`) now log the exact failing stage, exception category, HTTP status, and correlation ID without exposing secrets.
  - `Backend/config.py` previously used strict `== "true"` without `.strip().lower()` and did not strip whitespace on Discord env vars.
  - `Backend/discord/discord_oauth.py` now closes `HTTPError` handles cleanly, rejects userinfo/query in `DISCORD_REDIRECT_URI`, and attaches structured `stage`/`error_code`/`http_status` metadata.
- **Required External Configuration (Not Verifiable Locally)**:
  1. **Canonical Initial Staging Origin**: Test first directly on `https://learn2play-staging.onrender.com` with `DISCORD_REDIRECT_URI=https://learn2play-staging.onrender.com/api/me/discord/callback` (registered identically in Discord Developer Portal for app `1571496625321414748`, Public Client disabled).
  2. **Render Environment Variables**: Confirm that `DISCORD_CLIENT_ID=1571496625321414748` and `DISCORD_CLIENT_SECRET` belong to the same Discord application with **no trailing whitespace and no surrounding quotation marks**. Remove the unused/misnamed `DISCORD_GUILD_TOKEN` variable and replace it with `DISCORD_GUILD_ID` (numeric server ID) and `DISCORD_BOT_TOKEN` (bot token) when ready for membership checks.
  3. **Vercel vs Render Cookie Alignment**: Do not browse via Vercel while setting `DISCORD_REDIRECT_URI` to direct Render (`learn2play-staging.onrender.com`), or the browser will drop the Flask session cookie on callback.
  4. **Gunicorn Access Log Redaction**: Deploy with `gunicorn -c gunicorn.conf.py -w 2 --timeout 60 -b 0.0.0.0:$PORT wsgi:app` (updated in `render.yaml`) so application WSGI access logs use query-free paths (`%(U)s`). Note that Render's own edge HTTP request log view is platform-controlled.

### 2. Payment QR Retrieval (`DEMO / TEST ONLY`)
- **Confirmed Root Cause**:
  - `PAYMENT_DEMO` defaults to `true` when unset. Render environment screenshots showed `PAYMENT_INSTRUCTIONS`, `PAYMENT_QR_BUCKET`, `PAYMENT_QR_OBJECT`, `SUPABASE_URL`, and `SUPABASE_SERVICE_ROLE_KEY`, with `PAYMENT_DEMO` absent — so demo mode stayed active and intentionally suppressed `/payments/bookings/<id>/qr`.
- **Confirmed Code Improvements Made Locally**:
  - `Backend/config.py` now strips whitespace from `PAYMENT_DEMO`, `PAYMENT_QR_BUCKET`, `PAYMENT_QR_OBJECT`, `PAYMENT_RECEIPTS_BUCKET`, and `PAYMENT_LEDGER_APPROVAL_ENABLED` while preserving `PAYMENT_DEMO=true` and `PAYMENT_LEDGER_APPROVAL_ENABLED=false` defaults.
  - `Backend/finance/payments.py` now emits structured sanitized `payment_diagnostic` logs distinguishing all 12 failure categories (demo mode, missing config, invalid bucket/filename, public bucket rejection, storage auth/timeout/404, invalid image, DB error, ledger prerequisite).
- **Required External Configuration**:
  1. Confirm the centralized GCash QR PNG exists in the **private** `payment-qr` Supabase bucket at `PAYMENT_QR_OBJECT=gcash-learn2play.png` (`<= 2 MB`, static PNG).
  2. Confirm `payment-qr` and `payment-receipts` remain **Private** (`public = false`) in Supabase Storage.
  3. Set `PAYMENT_DEMO=false` in Render **only** when ready to test private centralized QR display in staging (use synthetic receipt uploads; never send real money).
  4. Keep `PAYMENT_LEDGER_APPROVAL_ENABLED=false` until all PostgreSQL migration `c83d9f2a71e4` prerequisites (`learn2play_financial_runtime` role, triggers, READ COMMITTED) are independently verified. Note: while `PAYMENT_LEDGER_APPROVAL_ENABLED=false`, admin payment **approval** (`POST /api/admin/payments/<id>/approve`) is intentionally blocked (`503`) while receipt submission, receipt download, and rejection continue working.

### 3. Discord Bot & Private Voice Rooms
- Keep `DISCORD_SESSIONS_ENABLED=false` until:
  - A dedicated staging Discord guild is configured with `DISCORD_GUILD_ID` and `DISCORD_BOT_TOKEN`.
  - The bot holds the documented minimum permissions (`305136656`, no `Administrator`).
  - Live guild membership checks, room creation, provenance verification, and admin cleanup are validated in the staging guild.
  - Note: Paid bookings cannot create Discord voice rooms while `PAYMENT_DEMO=true`.

---

## Post-Deploy Staging Smoke Test Checklist

1. `GET /healthz` returns `200 {"status": "ok"}`.
2. Static assets (`/static/js/payments.js`, `/static/css/styles.css`) return `200` on both Render and Vercel.
3. Run `python scripts/check_configuration.py` against staging env (offline/locally or in Render shell) — verify `0 FAIL`.
4. Test Discord linking from the canonical staging hostname; if it fails, inspect Render logs for `discord_diagnostic stage=... error_code=... http_status=...`.
5. With `PAYMENT_DEMO=false` and a synthetic QR image in private `payment-qr`, verify `/payments/bookings/<id>/qr` returns `200` for the booking's student and `404` for non-owners; inspect Render logs for `payment_diagnostic` on any failure.
