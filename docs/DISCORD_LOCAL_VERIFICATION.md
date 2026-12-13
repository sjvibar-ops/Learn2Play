# Controlled Local Discord OAuth Verification Guide

Use this guide to run **one controlled local Discord OAuth linking attempt** after any active cooldown expires, and compare the sanitized `discord_diagnostic` log against Render Staging (`https://learn2play-staging.onrender.com`).

> **Important:**
> - Never print, commit, or paste your `DISCORD_CLIENT_SECRET` or OAuth `code` / `state` values into chat, docs, or logs.
> - Do **not** run automated tests against the shared Supabase Development database. Leave `DATABASE_URL` unset so local testing uses an isolated local SQLite file (`<repo-root>/learn2play.db`).
> - Do **not** trigger another attempt while a `Retry-After` cooldown is still active.

---

## 1. Prerequisites in Discord Developer Portal

Before starting locally, confirm in [Discord Developer Portal](https://discord.com/developers/applications) for Application ID `1571496625321414748`:
1. **OAuth2 → General:** `Public Client` is **Disabled**.
2. **OAuth2 → Redirects:** `http://127.0.0.1:5000/api/me/discord/callback` is listed exactly as written (in addition to `https://learn2play-staging.onrender.com/api/me/discord/callback`).
3. Keep `DISCORD_SESSIONS_ENABLED=false` during this test.

---

## 2. Secure Local PowerShell Setup (No Secrets Written to Disk)

Open PowerShell in `C:\Users\User\Documents\Learn2Play`:

```powershell
# 1. Create and activate an isolated Python 3.12 virtual environment (if not already present)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. Ensure isolated local SQLite (never shared Supabase)
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
Remove-Item Env:SUPABASE_URL -ErrorAction SilentlyContinue
Remove-Item Env:SUPABASE_SERVICE_ROLE_KEY -ErrorAction SilentlyContinue

# 3. Apply local SQLite migrations
python -m flask --app wsgi:app db upgrade

# 4. Configure local Discord OAuth env vars (prompting securely for the secret)
$env:APP_ENV = "development"
$env:DISCORD_LINKING_ENABLED = "true"
$env:DISCORD_SESSIONS_ENABLED = "false"
$env:DISCORD_CLIENT_ID = "1571496625321414748"
$env:DISCORD_REDIRECT_URI = "http://127.0.0.1:5000/api/me/discord/callback"

$sec = Read-Host "Enter DISCORD_CLIENT_SECRET (input hidden)" -AsSecureString
$env:DISCORD_CLIENT_SECRET = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
)

# 5. Run offline config check (verifies formatting without printing secrets)
python scripts/check_configuration.py

# 6. Start the local development server on http://127.0.0.1:5000
python -m Backend.app
```

---

## 3. Execute One Controlled Authorization Attempt

1. Open `http://127.0.0.1:5000/register` (or `/auth`) in your browser and sign in with a disposable local student account (for example `local.student@learn2play.test`).
2. Visit `http://127.0.0.1:5000/settings#roles`.
   - Note: Use `127.0.0.1:5000` consistently (not `localhost:5000`), so the Flask session cookie matches `DISCORD_REDIRECT_URI`.
3. Click **Link Discord** once and authorize on Discord.
4. Inspect the local terminal log for the single `discord_diagnostic` line.

---

## 4. Comparing Local vs. Render Staging Outcomes

- **If local succeeds (`event=discord_link_success outcome=ok`) while Render Staging returns `http_status=429`:**
  - That strengthens an environment-specific hypothesis (such as shared outbound IP throttling on Render Free's outbound range), while keeping in mind that missing headers alone do not prove the exact upstream limiter.
  - Do not implement retries, proxy rotation, or rate-limit bypasses. If needed, inspect Render's sanitized `discord_diagnostic` metadata (`rate_limit_scope`, `rate_limit_global`, `discord_error_code`, `upstream_proxy_hint`, `retry_after`) to evaluate next hosting/infrastructure options with full cost visibility.
- **If local also returns `http_status=429` with `event=discord_rate_limited`:**
  - Respect the full `retry_after` cooldown shown in the Settings UI (`discordCooldownNotice`) before testing again, and share only the sanitized `discord_diagnostic` line (never secrets or URLs).
- **If local returns `token_exchange_invalid_client` (`401`):**
  - Check that `DISCORD_CLIENT_SECRET` in Render matches the current secret for app `1571496625321414748` without surrounding quotes or trailing spaces.

When finished, close the PowerShell session so the in-memory `$env:DISCORD_CLIENT_SECRET` is cleared.
