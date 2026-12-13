"""Automated verification of project structure, WSGI/CLI entrypoints, assets, and preflight."""

import os
from pathlib import Path
import re
import subprocess
import sys

import build
import scripts.check_configuration as preflight
import wsgi
from Backend import create_app
from Backend.app import app as backend_app
from Backend.config import BASE_DIR, PROJECT_ROOT
from Backend.extensions import db

ROOT = Path(__file__).resolve().parents[1]


def test_wsgi_and_factory_share_single_structure():
    assert wsgi.app is backend_app
    assert Path(wsgi.app.template_folder).resolve() == (ROOT / "Frontend" / "templates").resolve()
    assert Path(wsgi.app.static_folder).resolve() == (ROOT / "Frontend" / "static").resolve()
    assert wsgi.app.static_url_path == "/static"
    assert PROJECT_ROOT.resolve() == ROOT.resolve()
    assert Path(BASE_DIR).resolve() == ROOT.resolve()

    fresh = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://"})
    expected_blueprints = {
        "main",
        "payments",
        "discord_accounts",
        "google_accounts",
        "discord_rooms",
        "reschedules",
    }
    assert expected_blueprints <= set(fresh.blueprints.keys())
    with fresh.app_context():
        assert len(db.metadata.tables) >= 20


def test_healthz_template_discovery_and_static_delivery():
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False, "SQLALCHEMY_DATABASE_URI": "sqlite://"})
    with app.app_context():
        db.create_all()
    client = app.test_client()

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json == {"status": "ok"}

    for route in ("/", "/auth", "/register"):
        resp = client.get(route)
        assert resp.status_code == 200, f"Unexpected status on {route}"

    for asset in (
        "/static/js/payments.js",
        "/static/js/settings.js",
        "/static/css/styles.css",
        "/static/images/learn2play-icon.webp",
    ):
        resp = client.get(asset)
        assert resp.status_code == 200, f"Missing static asset {asset}"
        assert len(resp.data) > 0


def test_frontend_templates_assets_and_endpoints_are_valid():
    static_root = ROOT / "Frontend" / "static"
    tpl_root = ROOT / "Frontend" / "templates"
    valid_endpoints = {rule.endpoint for rule in wsgi.app.url_map.iter_rules()}

    for tpl in sorted(tpl_root.rglob("*.html")):
        text = tpl.read_text(encoding="utf-8")
        for match in re.finditer(r"""url_for\(['"]static['"],\s*filename=['"]([^'"]+)['"]\)""", text):
            assert (static_root / match.group(1)).exists(), f"{tpl}: missing static {match.group(1)}"
        for match in re.finditer(r"""/static/([A-Za-z0-9_./-]+)""", text):
            assert (static_root / match.group(1)).exists(), f"{tpl}: missing static path {match.group(1)}"
        for match in re.finditer(r"""\{%\s*(?:extends|include)\s+['"]([^'"]+)['"]\s*%\}""", text):
            assert (tpl_root / match.group(1)).exists(), f"{tpl}: missing template {match.group(1)}"
        for match in re.finditer(r"""url_for\(\s*['"]([^'"]+)['"]""", text):
            assert match.group(1) in valid_endpoints, f"{tpl}: unknown endpoint {match.group(1)}"


def test_vercel_build_copies_frontend_static_to_temp_output(tmp_path):
    destination = tmp_path / "public" / "static"
    out = build.copy_static_assets(destination=destination)
    assert out == destination
    assert (destination / "js" / "payments.js").is_file()
    assert (destination / "css" / "styles.css").is_file()
    assert (destination / "images" / "learn2play-icon.webp").is_file()


def test_configuration_preflight_distinguishes_disabled_broken_and_redacts_secrets():
    # Minimal local development config: disabled features must NOT be reported as CONFIGURED/operational.
    dev_results = preflight.evaluate_configuration({"APP_ENV": "development"})
    dev_by_name = {r.name: r for r in dev_results}
    assert not any(r.status == "FAIL" for r in dev_results)
    assert dev_by_name["DISCORD_LINKING"].status == "PASS"
    assert dev_by_name["DISCORD_LINKING"].state == "DISABLED"
    assert dev_by_name["DISCORD_SESSIONS"].state == "DISABLED"
    assert dev_by_name["GOOGLE_SIGN_IN"].state == "DISABLED"
    assert dev_by_name["PAYMENT_QR"].status == "PASS"
    assert dev_by_name["PAYMENT_QR"].state == "DEMO_ONLY"
    assert dev_by_name["PAYMENT_LEDGER_APPROVAL"].state == "DISABLED"
    assert dev_by_name["JAAS_VIDEO"].state == "DISABLED"
    assert dev_by_name["SUPABASE_URL"].state == "UNCONFIGURED"
    dev_report = preflight.format_report(dev_results)
    assert "DISABLED/DEMO_ONLY/UNCONFIGURED are NOT operational" in dev_report

    # Enabled features with missing/invalid settings must FAIL without echoing secrets.
    secret_db = "postgresql://user:SuperSecretDbPass999@db.example.invalid:5432/postgres"
    secret_key = "SuperSecretSessionKeyValue1234567890"
    secret_bot = "SuperSecretBotTokenValueXYZ"
    secret_sb = "SuperSecretSupabaseServiceRoleKeyXYZ"

    broken_env = {
        "APP_ENV": "production",
        "SECRET_KEY": "short",
        "DATABASE_URL": "sqlite:///not-allowed.db",
        "DISCORD_LINKING_ENABLED": "true",
        "DISCORD_CLIENT_ID": "123456789012345678",
        "DISCORD_CLIENT_SECRET": "",
        "DISCORD_REDIRECT_URI": "http://learn2play-staging.onrender.com/api/auth/discord/callback",
        "DISCORD_SESSIONS_ENABLED": "true",
        "DISCORD_GUILD_ID": "not-a-snowflake",
        "DISCORD_BOT_TOKEN": secret_bot,
        "PAYMENT_DEMO": "false",
        "PAYMENT_QR_BUCKET": "payment-receipts",
        "PAYMENT_QR_OBJECT": "../evil.png",
        "PAYMENT_RECEIPTS_BUCKET": "payment-receipts",
        "SUPABASE_URL": "http://insecure.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": secret_sb,
    }
    results = preflight.evaluate_configuration(broken_env)
    report = preflight.format_report(results)
    statuses = {(r.section, r.name): r.status for r in results}

    assert statuses[("application", "SECRET_KEY")] == "FAIL"
    assert statuses[("database", "DATABASE_URL")] == "FAIL"
    assert statuses[("discord_oauth", "DISCORD_OAUTH_PREREQUISITES")] == "FAIL"
    assert statuses[("discord_oauth", "DISCORD_REDIRECT_URI")] == "FAIL"
    assert statuses[("discord_bot", "DISCORD_SESSIONS_PREREQUISITES")] == "FAIL"
    assert statuses[("payments", "PAYMENT_QR_BUCKET")] == "FAIL"
    assert statuses[("payments", "PAYMENT_QR_OBJECT")] == "FAIL"
    assert statuses[("supabase", "SUPABASE_URL")] == "FAIL"

    # Verify secret redaction with valid production secrets too.
    valid_prod_env = {
        "APP_ENV": "production",
        "SECRET_KEY": secret_key,
        "DATABASE_URL": secret_db,
        "DISCORD_LINKING_ENABLED": "true",
        "DISCORD_CLIENT_ID": "123456789012345678",
        "DISCORD_CLIENT_SECRET": "SuperSecretDiscordOAuthSecret",
        "DISCORD_REDIRECT_URI": "https://learn2play-staging.onrender.com/api/me/discord/callback",
        "DISCORD_SESSIONS_ENABLED": "false",
        "PAYMENT_DEMO": "false",
        "PAYMENT_QR_BUCKET": "payment-qr",
        "PAYMENT_QR_OBJECT": "staging-qr.png",
        "PAYMENT_RECEIPTS_BUCKET": "payment-receipts",
        "SUPABASE_URL": "https://example.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": secret_sb,
    }
    valid_results = preflight.evaluate_configuration(valid_prod_env)
    valid_report = preflight.format_report(valid_results)
    assert not any(r.status == "FAIL" for r in valid_results), valid_report
    for secret in (secret_db, "SuperSecretDbPass999", secret_key, secret_bot, secret_sb, "SuperSecretDiscordOAuthSecret"):
        assert secret not in report
        assert secret not in valid_report

    # Quoted values and misnamed DISCORD_GUILD_TOKEN must be flagged without printing secret values.
    hygiene_env = {
        "APP_ENV": "development",
        "DISCORD_LINKING_ENABLED": "true",
        "DISCORD_CLIENT_ID": '"1571496625321414748"',
        "DISCORD_CLIENT_SECRET": '"quoted-secret-value"',
        "DISCORD_REDIRECT_URI": "https://learn2play-staging.onrender.com/api/me/discord/callback",
        "DISCORD_GUILD_TOKEN": "misnamed-guild-token-secret",
    }
    hygiene_results = preflight.evaluate_configuration(hygiene_env)
    hygiene_report = preflight.format_report(hygiene_results)
    hygiene_map = {(r.section, r.name): r.status for r in hygiene_results}
    assert hygiene_map[("hygiene", "DISCORD_CLIENT_ID")] == "FAIL"
    assert hygiene_map[("hygiene", "DISCORD_CLIENT_SECRET")] == "FAIL"
    assert hygiene_map[("discord_bot", "DISCORD_GUILD_TOKEN")] == "WARN"
    assert "quoted-secret-value" not in hygiene_report
    assert "misnamed-guild-token-secret" not in hygiene_report


def test_configuration_preflight_cli_runs_from_repo_root():
    env = os.environ.copy()
    for key in (
        "DATABASE_URL",
        "SECRET_KEY",
        "VERCEL",
        "RENDER",
        "DISCORD_LINKING_ENABLED",
        "DISCORD_SESSIONS_ENABLED",
        "GOOGLE_SIGN_IN_ENABLED",
        "PAYMENT_DEMO",
        "PAYMENT_RECEIPTS_LOCAL_ENABLED",
        "PAYMENT_LEDGER_APPROVAL_ENABLED",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "JAAS_APP_ID",
        "JAAS_API_KEY_ID",
        "JAAS_PRIVATE_KEY",
    ):
        env.pop(key, None)
    env["APP_ENV"] = "development"
    proc = subprocess.run(
        [sys.executable, "scripts/check_configuration.py"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Learn2Play Configuration Preflight (Offline)" in proc.stdout
    assert "0 FAIL" in proc.stdout
