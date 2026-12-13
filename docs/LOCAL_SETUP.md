# Local Setup Guide

## Prerequisites

- **Python 3.12** (matches `.python-version` and `render.yaml`)
- **Node.js 20+** (optional, required only for browser-script `.cjs` tests)
- **Git**

## 1. Create an Isolated Virtual Environment

### Windows PowerShell
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### macOS / Linux
```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

For automated testing and linting, also install:
```powershell
pip install pytest ruff
```

## 2. Configure Local Environment Variables

Learn2Play reads configuration directly from the process environment (`os.environ`). `python-dotenv` is **not** a runtime dependency, so `.env` files are **not** loaded automatically by `python -m Backend.app` or `wsgi:app`.

- Reference `.env.example` for all supported variables and safe defaults.
- For standard local SQLite development, leave `DATABASE_URL` unset. The app uses `<repo-root>/learn2play.db`.
- Set variables in your shell session before starting the app, for example:
  ```powershell
  $env:APP_ENV = "development"
  $env:DISCORD_LINKING_ENABLED = "false"
  $env:PAYMENT_DEMO = "true"
  ```
- Note: If you install `python-dotenv` separately, `flask run` can read `.env`/`.flaskenv`; confirm `DATABASE_URL` is not pointing at a remote database before running any `flask db` commands.

## 3. Run Offline Configuration Preflight

Before starting the server, verify your environment without contacting external services:

```powershell
python scripts/check_configuration.py
```

## 4. Initialize or Upgrade Local SQLite Database

Never run migrations against a shared or production database from local development. For a fresh local SQLite database (`DATABASE_URL` unset):

```powershell
python -m flask --app wsgi:app db upgrade
python -m flask --app wsgi:app db current
```

## 5. Start the Application

From the repository root, use either:

```powershell
python -m Backend.app
```

or:

```powershell
python -m flask --app wsgi:app run
```

Verify startup by visiting:
- `http://127.0.0.1:5000/`
- `http://127.0.0.1:5000/healthz` (returns `{"status": "ok"}`)

## 6. Local Development Receipt Storage (Optional)

To exercise manual receipt uploads locally without Supabase Storage credentials, opt in to temp-directory receipt storage:

```powershell
$env:APP_ENV = "development"
$env:PAYMENT_RECEIPTS_LOCAL_ENABLED = "true"
$env:PAYMENT_RECEIPTS_LOCAL_DIR = "$env:TEMP\learn2play-local-receipts"
```

This mode is strictly blocked in `production`, `RENDER=true`, or `VERCEL=1` environments and refuses directories outside the OS temp tree.
