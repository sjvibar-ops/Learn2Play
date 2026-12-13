# Learn2Play Architecture

## High-Level Topology

```mermaid
flowchart LR
    Browser["Browser Client"] --> Vercel["Vercel Edge (vercel.mjs rewrites + /static)"]
    Vercel --> Render["Render Web Service (Gunicorn wsgi:app)"]
    Render --> SupabaseDB["Supabase PostgreSQL (SQLAlchemy + Psycopg 3)"]
    Render --> SupabaseStorage["Supabase Storage (Private/Public Buckets)"]
    Render --> DiscordAPI["Discord OAuth2 & REST Bot API"]
    Render --> GoogleOIDC["Google OpenID Connect"]
    Render --> JaaS["8x8 JaaS JWT Video Calling"]
```

## Backend Application Factory

- **Entrypoint**: Root `wsgi.py` imports `app` from `Backend.app`, which calls `Backend.create_app()`.
- **Single Extension Registry**: `Backend/extensions.py` instantiates `db` (`SQLAlchemy`), `migrate` (`Flask-Migrate`), `login_manager` (`LoginManager`), and `csrf` (`CSRFProtect`) once to prevent duplicate SQLAlchemy registries or model definitions.
- **Path Resolution**: `Backend/__init__.py` derives absolute paths via `pathlib.Path` relative to `PROJECT_ROOT`:
  - `template_folder`: `<repo-root>/Frontend/templates`
  - `static_folder`: `<repo-root>/Frontend/static` (served at `/static`)
  - `migrations`: `<repo-root>/migrations`
  - `instance_path`: `<repo-root>/instance`
- **Reverse Proxy Middleware**: `ProxyFix(x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=0)` resolves forwarded client protocol and host headers from Vercel/Render edge proxies.

## Domain Packages (`Backend/`)

| Package | Responsibility |
| --- | --- |
| `Backend/` | App factory (`__init__.py`), dev entrypoint (`app.py`), config (`config.py`), extensions (`extensions.py`), error handlers (`errors.py`) |
| `Backend/database/` | SQLAlchemy ORM models (`models.py`) covering users, roles, bookings, payments, ledger, audit, attendance, XP, Discord, and social accounts |
| `Backend/routes/` | Primary web pages, dashboards, bookings, provider applications, messaging, JaaS meetings, and `/healthz` (`routes.py`) |
| `Backend/forms/` | WTForms definitions for authentication and registration (`forms.py`) |
| `Backend/auth/` | Optional Google OpenID Connect sign-in (`google_accounts.py`, `google_oauth.py`) |
| `Backend/discord/` | Optional Discord OAuth2 `identify` linking (`discord_accounts.py`, `discord_oauth.py`) and private voice rooms (`discord_rooms.py`) |
| `Backend/finance/` | Manual QR/receipt payments (`payments.py`), sealed double-entry ledger (`financial_ledger.py`), payouts/refunds (`provider_finance.py`), and booking-end reconciliation (`reconciliation.py`) |
| `Backend/sessions/` | Schedule mutex locking (`scheduling.py`), mutual rescheduling (`reschedules.py`), and two-sided attendance/XP (`attendance.py`) |
| `Backend/admin/` | Typed, redacted administrator audit snapshots (`admin_audit.py`) |

## Registered Flask Blueprints

All 6 blueprints and 94 routes retain their original blueprint names, endpoint names, URL prefixes, and HTTP methods:

1. `main` (`Backend/routes/routes.py`) — `/`
2. `payments` (`Backend/finance/payments.py`) — `/payments*`, `/api/payments*`, `/admin/payments*`, `/provider/earnings`
3. `discord_accounts` (`Backend/discord/discord_accounts.py`) — `/api/me/discord*`
4. `google_accounts` (`Backend/auth/google_accounts.py`) — `/api/auth/google*`
5. `discord_rooms` (`Backend/discord/discord_rooms.py`) — `/api/sessions/<id>/discord-channel`, `/api/admin/discord/rooms/*`
6. `reschedules` (`Backend/sessions/reschedules.py`) — `/api/bookings/*`

## Security & Financial Invariants

- **Session Authority**: Learn2Play remains the authentication authority. Linking Discord never grants roles or login rights.
- **CSRF & Cookies**: Flask-WTF CSRF protection applies to state-changing browser routes. Production enforces `HttpOnly`, `Secure`, and `SameSite=Lax`.
- **Fail-Closed Storage**: Credential, receipt, and QR storage helpers explicitly verify that their Supabase bucket reports `public == False` before uploading or downloading.
- **Lock Ordering**: Financial review acquires `Payment` before `Appointment`; scheduling/attendance lock `User` or `Appointment` without acquiring `Payment` afterward.
- **Sanitized Diagnostics**: Discord and payment failure paths emit structured correlation-ID diagnostics without logging secrets, tokens, OAuth codes, cookies, raw provider bodies, or database URLs.
