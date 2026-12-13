# Testing & Quality Assurance Guide

All automated tests run strictly offline against disposable SQLite databases (or isolated local loopback PostgreSQL clusters when Postgres binaries are installed locally) and mocked external services.

**Never** run automated tests with production or shared development `DATABASE_URL`, Supabase, Discord, or payment credentials.

---

## Standard Verification Commands

Run from the repository root (using the project's Python 3.12 virtual environment):

### 1. Bytecode Compilation Check
```powershell
python -m compileall Backend
```

### 2. Offline Configuration Preflight
```powershell
python scripts/check_configuration.py
```

### 3. Full Pytest Suite (Isolated SQLite)
```powershell
$env:DATABASE_URL = ""
$env:SUPABASE_URL = ""
$env:SUPABASE_SERVICE_ROLE_KEY = ""
$env:APP_ENV = "development"
python -B -m pytest -p no:cacheprovider -q tests
```

### 4. Targeted Suites for Reorganization, Discord, and Payments
```powershell
python -B -m pytest -p no:cacheprovider -q `
  tests/test_project_structure_and_preflight.py `
  tests/test_discord_diagnostics_and_flows.py `
  tests/test_payment_diagnostics_and_qr.py `
  tests/test_discord_accounts.py `
  tests/test_session_coordination.py `
  tests/test_payments.py `
  tests/test_backend_render.py `
  tests/test_production_database_config.py
```

### 5. Node.js Browser-Script & Routing Tests
```powershell
Get-ChildItem tests\*.cjs | ForEach-Object { node $_.FullName }
```

### 6. Linting (Ruff)
```powershell
ruff check --select F,E9 Backend scripts/check_configuration.py build.py wsgi.py tests/test_project_structure_and_preflight.py tests/test_discord_diagnostics_and_flows.py tests/test_payment_diagnostics_and_qr.py
```

---

## Scope & Limitations of Automated Tests

- **Mocked Integrations Only**: Discord OAuth2 token/identity calls, Discord Bot guild/channel API calls, Google OIDC, Supabase Storage, and JaaS JWT issuance are verified using mocks/fakes. Passing automated tests does **not** prove live external provider credentials or Render environment variables are configured correctly.
- **PostgreSQL-Only Tests (60 skipped when local binaries absent)**: Suites requiring local `initdb`/`postgres` binaries (`tests/test_atomic_payment_allocation.py` [26], `tests/test_attendance_postgres.py` [21], and `tests/test_financial_foundation.py` [13]) launch their own ephemeral loopback PostgreSQL cluster inside `tempfile.TemporaryDirectory` on a random non-5432/55434 port and automatically skip when PostgreSQL server binaries are not installed locally. To run them locally, install PostgreSQL 16–18 server binaries (`initdb` and `postgres` on `PATH` or `C:\Program Files\PostgreSQL\18\bin\initdb.exe`). Never point automated tests at shared Supabase development or production databases.
- **Remediation of Baseline Failures**: The 11 pre-existing failures from commit `3fd90083796dfe07f1a58eae0f9d483b942a9851` (Alembic `fileConfig` logger suppression in `migrations/env.py`, missing `social_accounts` security coverage in `scripts/audit_database_security.py` and `scripts/supabase_production_preflight.py`, stale `EXPECTED_HEAD = "83ca40c9f279"` in preflight scripts, and stale `91e7afb630cd`/table-count assertions from staging sanitization) have been resolved.
