# Render Deployment Guide

Learn2Play is configured for Render via the root `render.yaml` Blueprint and runs directly from the repository root.

---

## Render Service Settings (`render.yaml`)

| Setting | Value |
| --- | --- |
| Runtime | Python (`3.12.10` via `PYTHON_VERSION` / `.python-version`) |
| Region | `singapore` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `gunicorn -c gunicorn.conf.py -w 2 --timeout 60 -b 0.0.0.0:$PORT wsgi:app` |
| Health Check Path | `/healthz` |

### Why Root `wsgi:app` Still Works After Reorganization

Root `wsgi.py` imports `app` from `Backend.app`, which calls `Backend.create_app()`:
- `template_folder` resolves via `pathlib.Path` to `<repo-root>/Frontend/templates`
- `static_folder` resolves via `pathlib.Path` to `<repo-root>/Frontend/static` (URL prefix `/static`)
- `migrations` resolves to `<repo-root>/migrations`
- All paths are Linux case-sensitive (`Backend`, `Frontend`).

No changes to Render's Root Directory, Build Command, Start Command, or Health Check Path are required.

---

## Required & Feature-Specific Render Environment Variables

Configure these in the Render dashboard (**never** put real secrets in `render.yaml`):

### Core (Required)
- `APP_ENV=production`
- `PYTHON_VERSION=3.12.10`
- `DATABASE_URL` — Supabase PostgreSQL connection string (Session pooler recommended)
- `SECRET_KEY` — stable, high-entropy random string (>= 32 characters)

### Supabase Storage
- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`

### Payments
- `PAYMENT_DEMO` — defaults to `true` when unset. Set to `false` **only** when ready to display the private QR image in `payment-qr`.
- `PAYMENT_QR_BUCKET` (e.g., `payment-qr`)
- `PAYMENT_QR_OBJECT` (exact filename in `payment-qr`, e.g., `staging-qr.png`)
- `PAYMENT_RECEIPTS_BUCKET` (optional; defaults to `payment-receipts`)
- `PAYMENT_INSTRUCTIONS`
- `PAYMENT_LEDGER_APPROVAL_ENABLED` — keep unset (`false`) until `c83d9f2a71e4` prerequisites are verified

### Discord OAuth & Bot
- `DISCORD_LINKING_ENABLED` (`true` to enable linking)
- `DISCORD_CLIENT_ID` (confirm unmasked value matches your Discord Developer Portal app)
- `DISCORD_CLIENT_SECRET` (confirm it matches the exact `DISCORD_CLIENT_ID`)
- `DISCORD_REDIRECT_URI` (must match the exact origin users browse AND the Discord Developer Portal Redirect URI, ending in `/api/me/discord/callback`)
- `DISCORD_SERVER_INVITE_URL` (optional HTTPS invite)
- `DISCORD_GUILD_ID` & `DISCORD_BOT_TOKEN` (required for guild membership verification & voice rooms)
- `DISCORD_SESSIONS_ENABLED` — keep `false` until bot permissions & cleanup workflow are verified in a staging guild

### Google OAuth & JaaS (Optional)
- `GOOGLE_SIGN_IN_ENABLED`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`
- `JAAS_APP_ID`, `JAAS_API_KEY_ID`, `JAAS_PRIVATE_KEY`

---

## Reverse Proxy & Logging Checklist

- `Backend/__init__.py` wraps `app.wsgi_app` with `ProxyFix(x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=0)`.
- `SESSION_COOKIE_SECURE`, `SESSION_COOKIE_HTTPONLY`, and `SESSION_COOKIE_SAMESITE="Lax"` are automatically enforced when `APP_ENV=production` or `RENDER=true`.
- Monitor Render runtime logs for structured `discord_diagnostic` and `payment_diagnostic` lines when troubleshooting staging issues.
- `gunicorn.conf.py` logs query-free paths (`%(U)s`) and omits `Referer` so Gunicorn WSGI access logs never expose OAuth `code` or `state` query parameters. Note that Render's platform-controlled edge HTTP request logs operate outside Gunicorn and may still display query strings in Render's HTTP Logs tab.
