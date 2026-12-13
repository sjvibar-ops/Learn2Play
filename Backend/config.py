
import os
from pathlib import Path
import secrets
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BASE_DIR = str(PROJECT_ROOT)


def validate_discord_server_invite_url(value):
    """Accept only direct HTTPS Discord invite links for trusted hostnames."""
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    try:
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower()
        if (parsed.scheme.lower() != "https" or parsed.username is not None
                or parsed.password is not None or parsed.port is not None
                or parsed.query or parsed.fragment):
            return None
    except ValueError:
        return None
    parts = parsed.path.strip("/").split("/")
    if host == "discord.gg" and len(parts) == 1 and parts[0]:
        return candidate
    if host == "discord.com" and len(parts) == 2 and parts[0] == "invite" and parts[1]:
        return candidate
    return None


def validate_production_database_url(database_url):
    if not database_url or not database_url.strip():
        raise RuntimeError("Production requires DATABASE_URL to be set.")

    from psycopg import ProgrammingError
    from psycopg.conninfo import make_conninfo
    from sqlalchemy.dialects.postgresql.psycopg import PGDialect_psycopg

    message = "Production requires DATABASE_URL to be a valid PostgreSQL URL for Psycopg 3."
    try:
        url = make_url(database_url)
        if url.drivername == "postgresql+psycopg":
            args, kwargs = PGDialect_psycopg().create_connect_args(url)
            make_conninfo(*args, **kwargs)
            if kwargs.get("host") and kwargs.get("dbname"):
                return
    except (ArgumentError, ProgrammingError, TypeError, ValueError):
        # Parser and driver errors can contain parts of the connection string.
        pass
    raise RuntimeError(message)


class Config:
    DISCORD_SESSIONS_ENABLED = os.environ.get("DISCORD_SESSIONS_ENABLED", "").strip().lower() == "true"
    DISCORD_LINKING_ENABLED = os.environ.get("DISCORD_LINKING_ENABLED", "").strip().lower() == "true"
    DISCORD_CLIENT_ID = os.environ.get("DISCORD_CLIENT_ID", "").strip() or None
    DISCORD_CLIENT_SECRET = os.environ.get("DISCORD_CLIENT_SECRET", "").strip() or None
    DISCORD_REDIRECT_URI = os.environ.get("DISCORD_REDIRECT_URI", "").strip() or None
    DISCORD_GUILD_ID = os.environ.get("DISCORD_GUILD_ID", "").strip() or None
    DISCORD_BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "").strip() or None
    DISCORD_SERVER_INVITE_URL = validate_discord_server_invite_url(
        os.environ.get("DISCORD_SERVER_INVITE_URL")
    )

    # Google sign-in is disabled unless explicitly enabled.
    GOOGLE_SIGN_IN_ENABLED = (
        os.environ.get("GOOGLE_SIGN_IN_ENABLED", "").strip().lower() == "true"
    )
    GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    GOOGLE_REDIRECT_URI = os.environ.get("GOOGLE_REDIRECT_URI", "").strip()

    # Production hosts must provide a stable, high-entropy secret explicitly.
    # Local development gets a process-local secret unless one is supplied.
    app_environment = os.environ.get("APP_ENV", "development").strip().lower()
    APP_ENV = app_environment
    is_production = (
        app_environment == "production"
        or os.environ.get("VERCEL") == "1"
        or os.environ.get("RENDER") == "true"
    )
    PAYMENT_RECEIPTS_LOCAL_ALLOWED = app_environment == "development" and not is_production
    secret_key = os.environ.get("SECRET_KEY", "").strip() or None
    if is_production and (not secret_key or len(secret_key) < 32):
        raise RuntimeError("Production requires a SECRET_KEY of at least 32 characters.")
    SECRET_KEY = secret_key or secrets.token_urlsafe(32)

    # Session and authentication cookie security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SECURE = is_production
    SESSION_COOKIE_SAMESITE = "Lax"

    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SECURE = is_production
    REMEMBER_COOKIE_SAMESITE = "Lax"

    # JaaS credentials are server-only. Normalize escaped PEM newlines because
    # Vercel environment variables may provide the key as a single line.
    JAAS_APP_ID = os.environ.get("JAAS_APP_ID", "").strip()
    JAAS_API_KEY_ID = os.environ.get("JAAS_API_KEY_ID", "").strip()
    jaas_private_key = os.environ.get("JAAS_PRIVATE_KEY", "").strip()
    JAAS_PRIVATE_KEY = jaas_private_key.replace("\\n", "\n") if jaas_private_key else ""

    # Five credential files of 5 MiB each still fit with multipart overhead.
    MAX_CONTENT_LENGTH = 32 * 1024 * 1024
    PAYMENT_REQUEST_MAX_BYTES = 6 * 1024 * 1024

    # Receipts and QR images use separate private Supabase buckets.
    PAYMENT_RECEIPTS_BUCKET = os.environ.get("PAYMENT_RECEIPTS_BUCKET", "").strip() or "payment-receipts"
    # Local receipt storage is an opt-in development aid. The adapter also
    # validates that its directory is under the OS temporary directory.
    PAYMENT_RECEIPTS_LOCAL_ENABLED = os.environ.get("PAYMENT_RECEIPTS_LOCAL_ENABLED", "false").strip().lower() == "true"
    PAYMENT_RECEIPTS_LOCAL_DIR = os.environ.get("PAYMENT_RECEIPTS_LOCAL_DIR", "").strip()
    if PAYMENT_RECEIPTS_LOCAL_ENABLED and not PAYMENT_RECEIPTS_LOCAL_ALLOWED:
        raise RuntimeError("Local payment receipt storage is available only in local development.")
    PAYMENT_QR_BUCKET = os.environ.get("PAYMENT_QR_BUCKET", "").strip()
    PAYMENT_QR_OBJECT = os.environ.get("PAYMENT_QR_OBJECT", "").strip()
    PAYMENT_DEMO = os.environ.get("PAYMENT_DEMO", "true").strip().lower() != "false"
    PAYMENT_LEDGER_APPROVAL_ENABLED = os.environ.get("PAYMENT_LEDGER_APPROVAL_ENABLED", "").strip().lower() == "true"
    PAYMENT_INSTRUCTIONS = (
        os.environ.get(
            "PAYMENT_INSTRUCTIONS",
            "Use the configured QR in your supported bank or e-wallet app. Enter the exact amount and keep the transaction reference.",
        ).strip()
        or "Use the configured QR in your supported bank or e-wallet app. Enter the exact amount and keep the transaction reference."
    )

    # Database
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        # Use the Psycopg 3 dialect installed by this project for PostgreSQL URLs.
        for old_scheme in ("postgres://", "postgresql://", "postgresql+psycopg2://"):
            if database_url.startswith(old_scheme):
                database_url = "postgresql+psycopg://" + database_url[len(old_scheme):]
                break

    if is_production:
        validate_production_database_url(database_url)

    SQLALCHEMY_DATABASE_URI = database_url or (
        "sqlite:///" + os.path.join(BASE_DIR, "learn2play.db")
    )
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    if database_url and database_url.startswith("postgresql+psycopg://"):
        # Conservative connection pool sized for Render Gunicorn workers
        # (2 workers x (3 pool + 2 overflow) = 10 max connections).
        # Preserves compatibility with both Supabase direct connections
        # (60 connection limit) and Supabase's shared transaction pooler.
        SQLALCHEMY_ENGINE_OPTIONS.update(
            pool_size=3,
            max_overflow=2,
            pool_recycle=1800,
            connect_args={"sslmode": "require", "prepare_threshold": None},
        )

    SQLALCHEMY_TRACK_MODIFICATIONS = False
