# Project Structure & Relocation Map

## Final Directory Layout

```text
Learn2Play/
  Backend/
    __init__.py
    app.py
    config.py
    extensions.py
    errors.py
    admin/
      __init__.py
      admin_audit.py
    auth/
      __init__.py
      google_accounts.py
      google_oauth.py
    database/
      __init__.py
      models.py
    discord/
      __init__.py
      discord_accounts.py
      discord_oauth.py
      discord_rooms.py
    finance/
      __init__.py
      financial_ledger.py
      payments.py
      provider_finance.py
      reconciliation.py
    forms/
      __init__.py
      forms.py
    routes/
      __init__.py
      routes.py
    sessions/
      __init__.py
      attendance.py
      reschedules.py
      scheduling.py
  Frontend/
    static/
      css/
      images/
      js/
      uploads/
    templates/
      admin/
      errors/
      mentor/
      payments/
      shared/
      student/
      *.html
  migrations/
  scripts/
  tests/
  docs/
  .env.example
  .gitignore
  .python-version
  build.py
  pyproject.toml
  README.md
  render.yaml
  requirements.txt
  vercel.mjs
  wsgi.py
```

## Original-to-New File Mapping

| Original Path | New Path | Package Import Path |
| --- | --- | --- |
| `__init__.py` | `Backend/__init__.py` | `Backend` |
| `app.py` | `Backend/app.py` | `Backend.app` |
| `config.py` | `Backend/config.py` | `Backend.config` |
| `extensions.py` | `Backend/extensions.py` | `Backend.extensions` |
| `errors.py` | `Backend/errors.py` | `Backend.errors` |
| `google_accounts.py` | `Backend/auth/google_accounts.py` | `Backend.auth.google_accounts` |
| `google_oauth.py` | `Backend/auth/google_oauth.py` | `Backend.auth.google_oauth` |
| `discord_accounts.py` | `Backend/discord/discord_accounts.py` | `Backend.discord.discord_accounts` |
| `discord_oauth.py` | `Backend/discord/discord_oauth.py` | `Backend.discord.discord_oauth` |
| `discord_rooms.py` | `Backend/discord/discord_rooms.py` | `Backend.discord.discord_rooms` |
| `payments.py` | `Backend/finance/payments.py` | `Backend.finance.payments` |
| `financial_ledger.py` | `Backend/finance/financial_ledger.py` | `Backend.finance.financial_ledger` |
| `provider_finance.py` | `Backend/finance/provider_finance.py` | `Backend.finance.provider_finance` |
| `reconciliation.py` | `Backend/finance/reconciliation.py` | `Backend.finance.reconciliation` |
| `attendance.py` | `Backend/sessions/attendance.py` | `Backend.sessions.attendance` |
| `scheduling.py` | `Backend/sessions/scheduling.py` | `Backend.sessions.scheduling` |
| `reschedules.py` | `Backend/sessions/reschedules.py` | `Backend.sessions.reschedules` |
| `admin_audit.py` | `Backend/admin/admin_audit.py` | `Backend.admin.admin_audit` |
| `models.py` | `Backend/database/models.py` | `Backend.database.models` |
| `routes.py` | `Backend/routes/routes.py` | `Backend.routes.routes` |
| `forms.py` | `Backend/forms/forms.py` | `Backend.forms.forms` |
| `static/` | `Frontend/static/` | Served via `/static` |
| `templates/` | `Frontend/templates/` | Configured via `Flask(..., template_folder=...)` |

## Import & Path Conventions

1. **Always use package-qualified `Backend.*` imports** (e.g., `from Backend.extensions import db`, `from Backend.database.models import User`).
2. **Never import modules by bare filenames** from `Backend/`; this guarantees a single SQLAlchemy instance and avoids duplicate table metadata registrations.
3. **Database Path Continuity**: `Backend/config.py` computes `PROJECT_ROOT = Path(__file__).resolve().parent.parent` so default local SQLite stays at `<repo-root>/learn2play.db` rather than `Backend/learn2play.db`.
4. **Linux Case Sensitivity**: Directory names `Backend` and `Frontend` use exact capitalized names consistently across Python imports, `build.py`, scripts, and tests.
5. **Scripts Updated**:
   - `scripts/diagnose_supabase_render_connection.py` -> `from Backend.database.models import ...`
   - `scripts/supabase_production_preflight.py` -> `from Backend.database.models import db`
   - `scripts/rebuild_supabase_preview.ps1` -> `--app wsgi:app`
   - `scripts/check_configuration.py` -> new offline configuration preflight utility
