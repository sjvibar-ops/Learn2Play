"""Offline local configuration preflight utility for Learn2Play.

Validates environment configuration without connecting to any external database,
storage provider, OAuth provider, or Discord API. Never prints secret values or
connection strings.

Explicitly separates validation status (PASS / WARN / FAIL) from integration
readiness state (DISABLED / DEMO_ONLY / UNCONFIGURED / CONFIGURED / MISCONFIGURED)
so a disabled feature is never reported as operational.

Usage from repository root:
    python scripts/check_configuration.py
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Mapping
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Backend.config import validate_discord_server_invite_url, validate_production_database_url  # noqa: E402

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
_SNOWFLAKE_RE = re.compile(r"^[0-9]{15,25}$")
_BOT_TOKEN_RE = re.compile(r"^[\x21-\x7e]{1,256}$")
_BUCKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_QR_OBJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpe?g|png)$", re.IGNORECASE)

_BOOLEAN_FLAGS = (
    ("DISCORD_LINKING_ENABLED", False),
    ("DISCORD_SESSIONS_ENABLED", False),
    ("GOOGLE_SIGN_IN_ENABLED", False),
    ("PAYMENT_DEMO", True),
    ("PAYMENT_RECEIPTS_LOCAL_ENABLED", False),
    ("PAYMENT_LEDGER_APPROVAL_ENABLED", False),
)


@dataclass(frozen=True)
class CheckResult:
    status: str  # "PASS", "WARN", "FAIL"
    section: str
    name: str
    message: str
    state: str = "OK"  # "OK", "CONFIGURED", "DISABLED", "DEMO_ONLY", "UNCONFIGURED", "MISCONFIGURED"


def _env_str(env: Mapping[str, str], key: str) -> str:
    value = env.get(key)
    return value.strip() if isinstance(value, str) else ""


def _parse_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or not str(raw).strip():
        return default
    cleaned = str(raw).strip().lower()
    if default:
        return cleaned != "false"
    return cleaned == "true"


def _has_surrounding_quotes(value: str) -> bool:
    return len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"')


def _check_quoted_or_padded(source: Mapping[str, str], keys: tuple[str, ...]) -> list[CheckResult]:
    findings: list[CheckResult] = []
    for key in keys:
        raw = source.get(key)
        if not isinstance(raw, str) or not raw:
            continue
        stripped = raw.strip()
        if _has_surrounding_quotes(stripped):
            findings.append(
                CheckResult(
                    "FAIL",
                    "hygiene",
                    key,
                    "Value appears wrapped in literal quotation marks; remove surrounding quotes (value redacted).",
                    "MISCONFIGURED",
                )
            )
        elif raw != stripped:
            findings.append(
                CheckResult(
                    "WARN",
                    "hygiene",
                    key,
                    "Value contains leading or trailing whitespace; trim whitespace in hosting environment (value redacted).",
                    "MISCONFIGURED",
                )
            )
    return findings


def _is_production(env: Mapping[str, str]) -> bool:
    app_env = _env_str(env, "APP_ENV").lower() or "development"
    return (
        app_env == "production"
        or env.get("VERCEL") == "1"
        or env.get("RENDER") == "true"
    )


def _validate_callback_url(url: str) -> tuple[bool, str]:
    parsed = urlparse(url)
    secure = parsed.scheme == "https"
    local_http = parsed.scheme == "http" and (parsed.hostname or "") in _LOOPBACK_HOSTS
    if not (secure or local_http):
        return False, "must use https:// (or http:// on localhost/127.0.0.1 for local dev)"
    if not parsed.netloc or not parsed.hostname:
        return False, "missing hostname"
    if parsed.username is not None or parsed.password is not None:
        return False, "must not include credentials in the URL"
    if parsed.query or parsed.fragment:
        return False, "must not include query parameters or fragments"
    return True, parsed.path


def evaluate_configuration(env: Mapping[str, str] | None = None) -> list[CheckResult]:
    """Evaluate all offline configuration checks and return structured results."""
    source: Mapping[str, str] = os.environ if env is None else env
    results: list[CheckResult] = []
    prod = _is_production(source)
    app_env = _env_str(source, "APP_ENV").lower() or "development"

    # 1. Application & Environment
    if app_env in ("development", "testing", "production"):
        results.append(CheckResult("PASS", "application", "APP_ENV", f"Set to supported mode '{app_env}' (production_mode={prod}).", "CONFIGURED"))
    else:
        results.append(CheckResult("WARN", "application", "APP_ENV", "Unrecognized APP_ENV value; expected development, testing, or production.", "MISCONFIGURED"))

    secret_key = _env_str(source, "SECRET_KEY")
    if prod:
        if len(secret_key) >= 32:
            results.append(CheckResult("PASS", "application", "SECRET_KEY", "Configured with >= 32 characters for production.", "CONFIGURED"))
        else:
            results.append(CheckResult("FAIL", "application", "SECRET_KEY", "Production requires SECRET_KEY of at least 32 characters.", "MISCONFIGURED"))
    else:
        if len(secret_key) >= 32:
            results.append(CheckResult("PASS", "application", "SECRET_KEY", "Configured for local development.", "CONFIGURED"))
        elif secret_key:
            results.append(CheckResult("WARN", "application", "SECRET_KEY", "Configured with fewer than 32 characters (acceptable locally, invalid in production).", "CONFIGURED"))
        else:
            results.append(CheckResult("PASS", "application", "SECRET_KEY", "Unset locally; development will generate an ephemeral secret per process.", "UNCONFIGURED"))

    # 2. Database (never echo DATABASE_URL)
    db_url = _env_str(source, "DATABASE_URL")
    if prod:
        normalized = db_url
        for old_scheme in ("postgres://", "postgresql://", "postgresql+psycopg2://"):
            if normalized.startswith(old_scheme):
                normalized = "postgresql+psycopg://" + normalized[len(old_scheme):]
                break
        try:
            validate_production_database_url(normalized)
            results.append(CheckResult("PASS", "database", "DATABASE_URL", "Valid PostgreSQL URL format for Psycopg 3 (value redacted; live connectivity not checked).", "CONFIGURED"))
        except RuntimeError:
            results.append(CheckResult("FAIL", "database", "DATABASE_URL", "Missing or invalid PostgreSQL URL required in production (value redacted).", "MISCONFIGURED"))
    else:
        if not db_url:
            results.append(CheckResult("PASS", "database", "DATABASE_URL", "Unset locally; will use local SQLite at <repo-root>/learn2play.db.", "CONFIGURED"))
        elif db_url.startswith("sqlite:///"):
            results.append(CheckResult("PASS", "database", "DATABASE_URL", "Configured with local SQLite URI (value redacted).", "CONFIGURED"))
        elif db_url.startswith(("postgres://", "postgresql://", "postgresql+psycopg2://", "postgresql+psycopg://")):
            results.append(CheckResult("WARN", "database", "DATABASE_URL", "PostgreSQL DATABASE_URL is set in non-production mode; confirm it is not a shared/production database (value redacted).", "CONFIGURED"))
        else:
            results.append(CheckResult("FAIL", "database", "DATABASE_URL", "Unsupported database URI scheme configured (value redacted).", "MISCONFIGURED"))

    # 3. Boolean Feature Flags
    for flag_name, default_val in _BOOLEAN_FLAGS:
        raw = source.get(flag_name)
        if raw is None or not str(raw).strip():
            results.append(CheckResult("PASS", "flags", flag_name, f"Unset; defaults to {str(default_val).lower()}."))
            continue
        raw_str = str(raw)
        cleaned = raw_str.strip().lower()
        if cleaned not in ("true", "false"):
            results.append(CheckResult("WARN", "flags", flag_name, f"Non-boolean string value; expected 'true' or 'false' (effective={str(_parse_bool(source, flag_name, default_val)).lower()}).", "MISCONFIGURED"))
        elif raw_str != cleaned:
            results.append(CheckResult("WARN", "flags", flag_name, f"Contains surrounding whitespace or uppercase characters; prefer lowercase '{cleaned}'."))
        else:
            results.append(CheckResult("PASS", "flags", flag_name, f"Explicitly set to '{cleaned}'."))

    # 3b. Accidental quotes / leading-trailing whitespace hygiene (values never printed)
    results.extend(
        _check_quoted_or_padded(
            source,
            (
                "SECRET_KEY",
                "DATABASE_URL",
                "DISCORD_CLIENT_ID",
                "DISCORD_CLIENT_SECRET",
                "DISCORD_REDIRECT_URI",
                "DISCORD_GUILD_ID",
                "DISCORD_BOT_TOKEN",
                "GOOGLE_CLIENT_ID",
                "GOOGLE_CLIENT_SECRET",
                "GOOGLE_REDIRECT_URI",
                "SUPABASE_URL",
                "SUPABASE_SERVICE_ROLE_KEY",
                "PAYMENT_QR_BUCKET",
                "PAYMENT_QR_OBJECT",
                "PAYMENT_RECEIPTS_BUCKET",
            ),
        )
    )

    # 4. Discord OAuth
    discord_linking = _parse_bool(source, "DISCORD_LINKING_ENABLED", False)
    discord_client_id = _env_str(source, "DISCORD_CLIENT_ID")
    discord_client_secret = _env_str(source, "DISCORD_CLIENT_SECRET")
    discord_redirect_uri = _env_str(source, "DISCORD_REDIRECT_URI")

    if not discord_linking:
        results.append(CheckResult(
            "PASS",
            "discord_oauth",
            "DISCORD_LINKING",
            "Feature is disabled (not operational; DISCORD_LINKING_ENABLED is not 'true').",
            "DISABLED",
        ))
    else:
        missing = [
            name
            for name, val in (
                ("DISCORD_CLIENT_ID", discord_client_id),
                ("DISCORD_CLIENT_SECRET", discord_client_secret),
                ("DISCORD_REDIRECT_URI", discord_redirect_uri),
            )
            if not val
        ]
        if missing:
            results.append(CheckResult(
                "FAIL",
                "discord_oauth",
                "DISCORD_OAUTH_PREREQUISITES",
                f"DISCORD_LINKING_ENABLED=true but missing: {', '.join(missing)}.",
                "MISCONFIGURED",
            ))
        else:
            results.append(CheckResult(
                "PASS",
                "discord_oauth",
                "DISCORD_OAUTH_PREREQUISITES",
                "DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET, and DISCORD_REDIRECT_URI are present (live Discord OAuth not verified offline).",
                "CONFIGURED",
            ))
            if not _SNOWFLAKE_RE.match(discord_client_id):
                results.append(CheckResult(
                    "WARN",
                    "discord_oauth",
                    "DISCORD_CLIENT_ID",
                    "DISCORD_CLIENT_ID is not a 15-25 digit Discord application snowflake ID (value redacted).",
                    "MISCONFIGURED",
                ))

    if discord_redirect_uri:
        ok, detail = _validate_callback_url(discord_redirect_uri)
        if not ok:
            results.append(CheckResult("FAIL" if discord_linking else "WARN", "discord_oauth", "DISCORD_REDIRECT_URI", f"Invalid callback URL format: {detail}.", "MISCONFIGURED"))
        elif detail != "/api/me/discord/callback":
            results.append(CheckResult("WARN", "discord_oauth", "DISCORD_REDIRECT_URI", f"Callback path is '{detail}'; Learn2Play expects '/api/me/discord/callback'.", "MISCONFIGURED"))
        elif prod and urlparse(discord_redirect_uri).scheme != "https":
            results.append(CheckResult("FAIL" if discord_linking else "WARN", "discord_oauth", "DISCORD_REDIRECT_URI", "Production/staging callback URL must use https://.", "MISCONFIGURED"))
        else:
            results.append(CheckResult("PASS", "discord_oauth", "DISCORD_REDIRECT_URI", "Valid callback URL format and expected path '/api/me/discord/callback'.", "CONFIGURED" if discord_linking else "DISABLED"))

    invite_raw = _env_str(source, "DISCORD_SERVER_INVITE_URL")
    if invite_raw:
        if validate_discord_server_invite_url(invite_raw):
            results.append(CheckResult("PASS", "discord_oauth", "DISCORD_SERVER_INVITE_URL", "Valid direct HTTPS Discord invite URL.", "CONFIGURED"))
        else:
            results.append(CheckResult("WARN", "discord_oauth", "DISCORD_SERVER_INVITE_URL", "Configured value is not a valid direct HTTPS discord.gg or discord.com/invite link (will be ignored).", "MISCONFIGURED"))

    # 5. Discord Bot & Sessions
    if _env_str(source, "DISCORD_GUILD_TOKEN"):
        results.append(CheckResult(
            "WARN",
            "discord_bot",
            "DISCORD_GUILD_TOKEN",
            "DISCORD_GUILD_TOKEN is unused by Learn2Play; replace with DISCORD_GUILD_ID (numeric server ID) and DISCORD_BOT_TOKEN (bot token). Never use a token as DISCORD_GUILD_ID.",
            "MISCONFIGURED",
        ))
    discord_sessions = _parse_bool(source, "DISCORD_SESSIONS_ENABLED", False)
    guild_id = _env_str(source, "DISCORD_GUILD_ID")
    bot_token = _env_str(source, "DISCORD_BOT_TOKEN")
    payment_demo = _parse_bool(source, "PAYMENT_DEMO", True)

    if not discord_sessions:
        if guild_id or bot_token:
            guild_ok = bool(_SNOWFLAKE_RE.match(guild_id))
            token_ok = bool(_BOT_TOKEN_RE.match(bot_token))
            if guild_ok and token_ok:
                results.append(CheckResult("PASS", "discord_bot", "DISCORD_BOT", "Bot credentials formatted validly for guild membership checks; voice rooms remain disabled.", "DISABLED"))
            else:
                bad = [n for n, ok in (("DISCORD_GUILD_ID", guild_ok), ("DISCORD_BOT_TOKEN", token_ok)) if not ok]
                results.append(CheckResult("WARN", "discord_bot", "DISCORD_BOT", f"Partial or malformed bot configuration ({', '.join(bad)}); guild membership checks will return BOT_CONFIG_ERROR.", "MISCONFIGURED"))
        else:
            results.append(CheckResult("PASS", "discord_bot", "DISCORD_SESSIONS", "Feature is disabled (not operational; DISCORD_SESSIONS_ENABLED is not 'true').", "DISABLED"))
    else:
        issues = []
        if not guild_id or not _SNOWFLAKE_RE.match(guild_id):
            issues.append("DISCORD_GUILD_ID (must be a 15-25 digit snowflake)")
        if not bot_token or not _BOT_TOKEN_RE.match(bot_token):
            issues.append("DISCORD_BOT_TOKEN (missing or invalid characters)")
        if issues:
            results.append(CheckResult("FAIL", "discord_bot", "DISCORD_SESSIONS_PREREQUISITES", f"DISCORD_SESSIONS_ENABLED=true but invalid/missing: {', '.join(issues)}.", "MISCONFIGURED"))
        else:
            results.append(CheckResult("PASS", "discord_bot", "DISCORD_SESSIONS_PREREQUISITES", "DISCORD_GUILD_ID and DISCORD_BOT_TOKEN pass format validation (live bot permissions not verified offline).", "CONFIGURED"))
        if not discord_linking:
            results.append(CheckResult("WARN", "discord_bot", "DISCORD_SESSIONS_LINKING", "DISCORD_SESSIONS_ENABLED=true while DISCORD_LINKING_ENABLED is disabled; users cannot link Discord accounts.", "MISCONFIGURED"))
        if payment_demo:
            results.append(CheckResult("WARN", "discord_bot", "DISCORD_SESSIONS_PAYMENT_DEMO", "PAYMENT_DEMO is enabled; paid bookings are blocked from creating Discord voice rooms.", "DEMO_ONLY"))

    # 6. Google OAuth
    google_enabled = _parse_bool(source, "GOOGLE_SIGN_IN_ENABLED", False)
    google_client_id = _env_str(source, "GOOGLE_CLIENT_ID")
    google_client_secret = _env_str(source, "GOOGLE_CLIENT_SECRET")
    google_redirect_uri = _env_str(source, "GOOGLE_REDIRECT_URI")

    if not google_enabled:
        results.append(CheckResult("PASS", "google_oauth", "GOOGLE_SIGN_IN", "Feature is disabled (not operational; GOOGLE_SIGN_IN_ENABLED is not 'true').", "DISABLED"))
    else:
        missing = [
            name
            for name, val in (
                ("GOOGLE_CLIENT_ID", google_client_id),
                ("GOOGLE_CLIENT_SECRET", google_client_secret),
                ("GOOGLE_REDIRECT_URI", google_redirect_uri),
            )
            if not val
        ]
        if missing:
            results.append(CheckResult("FAIL", "google_oauth", "GOOGLE_OAUTH_PREREQUISITES", f"GOOGLE_SIGN_IN_ENABLED=true but missing: {', '.join(missing)}.", "MISCONFIGURED"))
        else:
            ok, detail = _validate_callback_url(google_redirect_uri)
            if not ok:
                results.append(CheckResult("FAIL", "google_oauth", "GOOGLE_REDIRECT_URI", f"Invalid Google callback URL format: {detail}.", "MISCONFIGURED"))
            elif detail != "/api/auth/google/callback":
                results.append(CheckResult("WARN", "google_oauth", "GOOGLE_REDIRECT_URI", f"Callback path is '{detail}'; Learn2Play expects '/api/auth/google/callback'.", "MISCONFIGURED"))
            else:
                results.append(CheckResult("PASS", "google_oauth", "GOOGLE_OAUTH_PREREQUISITES", "Google OAuth settings present with valid callback URL (live OIDC not verified offline).", "CONFIGURED"))

    # 7. Supabase Storage
    supabase_url = _env_str(source, "SUPABASE_URL")
    supabase_key = _env_str(source, "SUPABASE_SERVICE_ROLE_KEY")
    supabase_configured = bool(supabase_url and supabase_key)

    if supabase_url:
        parsed_sb = urlparse(supabase_url)
        if parsed_sb.scheme == "https" and parsed_sb.hostname:
            results.append(CheckResult("PASS", "supabase", "SUPABASE_URL", "Configured with HTTPS origin (live storage connectivity not verified offline).", "CONFIGURED"))
        else:
            results.append(CheckResult("FAIL", "supabase", "SUPABASE_URL", "Must be a valid https:// Supabase project URL.", "MISCONFIGURED"))
    else:
        results.append(CheckResult("WARN" if prod else "PASS", "supabase", "SUPABASE_URL", "Unset (not operational; Supabase Storage features unavailable).", "UNCONFIGURED"))

    if supabase_key:
        results.append(CheckResult("PASS", "supabase", "SUPABASE_SERVICE_ROLE_KEY", "Configured (value redacted).", "CONFIGURED"))
    elif supabase_url:
        results.append(CheckResult("FAIL", "supabase", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_URL is set but SUPABASE_SERVICE_ROLE_KEY is missing.", "MISCONFIGURED"))
    else:
        results.append(CheckResult("WARN" if prod else "PASS", "supabase", "SUPABASE_SERVICE_ROLE_KEY", "Unset (not operational; value redacted).", "UNCONFIGURED"))

    # 8. Payments
    receipts_bucket = _env_str(source, "PAYMENT_RECEIPTS_BUCKET") or "payment-receipts"
    qr_bucket = _env_str(source, "PAYMENT_QR_BUCKET")
    qr_object = _env_str(source, "PAYMENT_QR_OBJECT")
    local_receipts = _parse_bool(source, "PAYMENT_RECEIPTS_LOCAL_ENABLED", False)
    local_receipts_dir = _env_str(source, "PAYMENT_RECEIPTS_LOCAL_DIR")
    ledger_approval = _parse_bool(source, "PAYMENT_LEDGER_APPROVAL_ENABLED", False)

    if _BUCKET_RE.match(receipts_bucket):
        results.append(CheckResult("PASS", "payments", "PAYMENT_RECEIPTS_BUCKET", f"Valid private bucket name '{receipts_bucket}'.", "CONFIGURED" if supabase_configured else "UNCONFIGURED"))
    else:
        results.append(CheckResult("FAIL", "payments", "PAYMENT_RECEIPTS_BUCKET", "Invalid bucket name syntax for PAYMENT_RECEIPTS_BUCKET.", "MISCONFIGURED"))

    if payment_demo:
        results.append(CheckResult("PASS", "payments", "PAYMENT_QR", "PAYMENT_DEMO is enabled; live payment QR retrieval is intentionally suppressed (demo mode only, not operational for live QR).", "DEMO_ONLY"))
        if qr_bucket and not _BUCKET_RE.match(qr_bucket):
            results.append(CheckResult("WARN", "payments", "PAYMENT_QR_BUCKET", "Configured PAYMENT_QR_BUCKET has invalid bucket name syntax.", "MISCONFIGURED"))
        if qr_object and not _QR_OBJECT_RE.match(qr_object):
            results.append(CheckResult("WARN", "payments", "PAYMENT_QR_OBJECT", "Configured PAYMENT_QR_OBJECT is not a valid PNG/JPEG filename (no path separators allowed).", "MISCONFIGURED"))
    else:
        if not qr_bucket or not qr_object:
            missing = [n for n, v in (("PAYMENT_QR_BUCKET", qr_bucket), ("PAYMENT_QR_OBJECT", qr_object)) if not v]
            results.append(CheckResult("FAIL", "payments", "PAYMENT_QR_PREREQUISITES", f"PAYMENT_DEMO=false but missing: {', '.join(missing)}.", "MISCONFIGURED"))
        else:
            if not _BUCKET_RE.match(qr_bucket):
                results.append(CheckResult("FAIL", "payments", "PAYMENT_QR_BUCKET", "Invalid bucket name syntax for PAYMENT_QR_BUCKET.", "MISCONFIGURED"))
            elif qr_bucket.casefold() == receipts_bucket.casefold():
                results.append(CheckResult("FAIL", "payments", "PAYMENT_QR_BUCKET", "PAYMENT_QR_BUCKET must be distinct from PAYMENT_RECEIPTS_BUCKET.", "MISCONFIGURED"))
            else:
                results.append(CheckResult("PASS", "payments", "PAYMENT_QR_BUCKET", f"Valid private QR bucket name '{qr_bucket}', distinct from receipts bucket.", "CONFIGURED" if supabase_configured else "MISCONFIGURED"))

            if not _QR_OBJECT_RE.match(qr_object):
                results.append(CheckResult("FAIL", "payments", "PAYMENT_QR_OBJECT", "Must be a flat .png, .jpg, or .jpeg filename without directory separators.", "MISCONFIGURED"))
            else:
                results.append(CheckResult("PASS", "payments", "PAYMENT_QR_OBJECT", "Valid PNG/JPEG QR object filename (live object presence not verified offline).", "CONFIGURED" if supabase_configured else "MISCONFIGURED"))

        if not supabase_configured:
            results.append(CheckResult("FAIL", "payments", "PAYMENT_QR_STORAGE", "PAYMENT_DEMO=false requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY for private QR retrieval.", "MISCONFIGURED"))

    if local_receipts:
        if prod or app_env != "development":
            results.append(CheckResult("FAIL", "payments", "PAYMENT_RECEIPTS_LOCAL_ENABLED", "Local receipt storage is forbidden outside local development.", "MISCONFIGURED"))
        elif not local_receipts_dir:
            results.append(CheckResult("FAIL", "payments", "PAYMENT_RECEIPTS_LOCAL_DIR", "PAYMENT_RECEIPTS_LOCAL_ENABLED=true requires PAYMENT_RECEIPTS_LOCAL_DIR inside the OS temp directory.", "MISCONFIGURED"))
        else:
            try:
                Path(local_receipts_dir).resolve().relative_to(Path(tempfile.gettempdir()).resolve())
                results.append(CheckResult("PASS", "payments", "PAYMENT_RECEIPTS_LOCAL_DIR", "Valid local temp directory for development receipt storage.", "CONFIGURED"))
            except ValueError:
                results.append(CheckResult("FAIL", "payments", "PAYMENT_RECEIPTS_LOCAL_DIR", "PAYMENT_RECEIPTS_LOCAL_DIR must reside inside the OS temporary directory.", "MISCONFIGURED"))

    if ledger_approval:
        results.append(CheckResult("WARN", "payments", "PAYMENT_LEDGER_APPROVAL_ENABLED", "Enabled; ensure PostgreSQL READ COMMITTED and migration c83d9f2a71e4 role/trigger prerequisites are verified.", "CONFIGURED"))
    else:
        results.append(CheckResult("PASS", "payments", "PAYMENT_LEDGER_APPROVAL", "Disabled by default (safe pre-activation state; admin payment approvals fail closed until enabled).", "DISABLED"))

    # 9. JaaS Video Calling
    jaas_app = _env_str(source, "JAAS_APP_ID")
    jaas_kid = _env_str(source, "JAAS_API_KEY_ID")
    jaas_key = _env_str(source, "JAAS_PRIVATE_KEY")
    if not any((jaas_app, jaas_kid, jaas_key)):
        results.append(CheckResult("PASS", "jaas", "JAAS_VIDEO", "Unset; JaaS video meetings are disabled/not operational.", "DISABLED"))
    elif all((jaas_app, jaas_kid, jaas_key)):
        normalized_key = jaas_key.replace("\\n", "\n")
        if "BEGIN" in normalized_key and "PRIVATE KEY" in normalized_key:
            results.append(CheckResult("PASS", "jaas", "JAAS_VIDEO", "JAAS_APP_ID, JAAS_API_KEY_ID, and PEM-formatted JAAS_PRIVATE_KEY are present (live meeting issuance not verified offline).", "CONFIGURED"))
        else:
            results.append(CheckResult("FAIL", "jaas", "JAAS_PRIVATE_KEY", "JAAS_PRIVATE_KEY does not appear to be PEM-formatted (value redacted).", "MISCONFIGURED"))
    else:
        missing = [n for n, v in (("JAAS_APP_ID", jaas_app), ("JAAS_API_KEY_ID", jaas_kid), ("JAAS_PRIVATE_KEY", jaas_key)) if not v]
        results.append(CheckResult("FAIL", "jaas", "JAAS_VIDEO", f"Partial JaaS configuration; missing: {', '.join(missing)}.", "MISCONFIGURED"))

    return results


def format_report(results: list[CheckResult]) -> str:
    lines = ["Learn2Play Configuration Preflight (Offline)", "=" * 56]
    counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
    state_counts: dict[str, int] = {}
    for item in results:
        counts[item.status] = counts.get(item.status, 0) + 1
        if item.state != "OK":
            state_counts[item.state] = state_counts.get(item.state, 0) + 1
        state_suffix = f" [state={item.state}]" if item.state != "OK" else ""
        lines.append(f"[{item.status}] ({item.section}) {item.name}{state_suffix}: {item.message}")
    lines.append("-" * 56)
    lines.append(f"Validation: {counts['PASS']} PASS, {counts['WARN']} WARN, {counts['FAIL']} FAIL")
    if state_counts:
        summary = ", ".join(f"{k}={state_counts[k]}" for k in sorted(state_counts))
        lines.append(f"Integration States: {summary} (DISABLED/DEMO_ONLY/UNCONFIGURED are NOT operational)")
    return "\n".join(lines)


def main() -> int:
    results = evaluate_configuration()
    print(format_report(results))
    return 1 if any(item.status == "FAIL" for item in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
