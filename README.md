# Learn2Play

Learn2Play is a Python Flask web application for booking and managing academic mentoring and gaming coaching sessions, with manual QR/receipt payment review, JaaS video meetings, optional Google sign-in, and optional Discord account linking and private voice rooms.

## Repository Layout

```text
Learn2Play/
  Backend/           # Flask application factory, config, models, blueprints, domain modules
  Frontend/          # Jinja2 templates (Frontend/templates) and static assets (Frontend/static)
  migrations/        # Alembic / Flask-Migrate database schema history
  scripts/           # Offline configuration preflight and database security/backup utilities
  tests/             # Pytest regression/integration tests and Node.js browser-script tests
  docs/              # Architecture, setup, deployment, testing, and handoff guides
  wsgi.py            # Production WSGI entrypoint (gunicorn ... wsgi:app)
  build.py           # Vercel static asset build helper (Frontend/static -> public/static)
  render.yaml        # Render Blueprint configuration
  vercel.mjs         # Vercel edge rewrite routing to Render staging backend
```

See [docs/PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md) for the full file mapping and import conventions.

## Quick Local Startup

1. Create and activate a Python 3.12 virtual environment:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```
2. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
3. Confirm `DATABASE_URL` is unset to use local SQLite (`<repo-root>/learn2play.db`), then run the offline configuration check:
   ```powershell
   python scripts/check_configuration.py
   ```
4. Apply Alembic migrations if initializing a new local database:
   ```powershell
   python -m flask --app wsgi:app db upgrade
   ```
5. Start the development server from the repository root using either:
   ```powershell
   python -m Backend.app
   ```
   or:
   ```powershell
   python -m flask --app wsgi:app run
   ```
   Open `http://127.0.0.1:5000` (health check: `http://127.0.0.1:5000/healthz`).

Note: `Backend/app.py` and `wsgi.py` read configuration from the process environment and do not load `.env` automatically. See [docs/LOCAL_SETUP.md](docs/LOCAL_SETUP.md) and [docs/ENVIRONMENT_VARIABLES.md](docs/ENVIRONMENT_VARIABLES.md).

## Running Automated Tests

From the repository root (without production database or storage credentials):

```powershell
python -m compileall Backend
python -m pytest -q
python scripts/check_configuration.py
```

See [docs/TESTING.md](docs/TESTING.md) for Node.js script tests, linting, and SQLite isolation notes.

## Documentation Index

- [Architecture Overview](docs/ARCHITECTURE.md)
- [Project Structure & Relocation Map](docs/PROJECT_STRUCTURE.md)
- [Local Setup Guide](docs/LOCAL_SETUP.md)
- [Environment Variables Reference](docs/ENVIRONMENT_VARIABLES.md)
- [Discord OAuth & Sessions Setup](docs/DISCORD_SETUP.md)
- [Payment System Setup](docs/PAYMENT_SETUP.md)
- [Supabase Database & Storage Setup](docs/SUPABASE_SETUP.md)
- [Render Deployment Guide](docs/RENDER_DEPLOYMENT.md)
- [Vercel Routing & Asset Build](docs/VERCEL_ROUTING.md)
- [Testing & QA Guide](docs/TESTING.md)
- [Rollback Procedures](docs/ROLLBACK.md)
- [Staging Handoff & Manual Actions](docs/STAGING_HANDOFF.md)

### Historical Design & Operations Records
- [Booking Concurrency](docs/booking-concurrency.md)
- [Database Security Diagnostic](docs/database-security-diagnostic.md)
- [Development Backup](docs/development-backup.md)
- [Discord Integration Plan](docs/discord-integration-plan.md)
- [Gamification & Attendance](docs/gamification-attendance.md)
- [Leaderboard UI Integration](docs/leaderboard-ui-integration.md)
- [Payment Ledger Activation](docs/payment-ledger-activation.md)
- [Provider Applications](docs/provider-applications.md)
- [Release Readiness Runbook](docs/release-readiness.md)
