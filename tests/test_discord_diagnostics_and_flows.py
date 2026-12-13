"""Comprehensive mocked tests for Discord OAuth, diagnostics, guild checks, and rooms."""

from datetime import timedelta
from io import BytesIO
import json
import logging
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse

import pytest
from flask_migrate import upgrade
from sqlalchemy.exc import OperationalError

from Backend import create_app
from Backend.database.models import Appointment, DiscordAccount, Payment, User, utcnow
from Backend.discord import discord_oauth as oauth
from Backend.extensions import db

GUILD_ID = "123456789012345600"
STUDENT_DISCORD = "123456789012345601"
PROVIDER_DISCORD = "123456789012345602"
CLIENT_SECRET = "ultra-secret-discord-oauth-client-secret"
BOT_TOKEN = "ultra-secret-discord-bot-token-value"
AUTH_CODE = "ultra-secret-single-use-auth-code"
ACCESS_TOKEN = "ultra-secret-bearer-access-token"


@pytest.fixture
def discord_app(tmp_path, monkeypatch):
    def block_network(*args, **kwargs):
        pytest.fail("Discord tests must never make live HTTP calls")

    monkeypatch.setattr(oauth, "urlopen", block_network)
    app = create_app(
        {
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'discord_diag.db'}",
            "DISCORD_LINKING_ENABLED": True,
            "DISCORD_SESSIONS_ENABLED": True,
            "DISCORD_CLIENT_ID": "1571496625321414748",
            "DISCORD_CLIENT_SECRET": CLIENT_SECRET,
            "DISCORD_REDIRECT_URI": "http://localhost/api/me/discord/callback",
            "DISCORD_GUILD_ID": GUILD_ID,
            "DISCORD_BOT_TOKEN": BOT_TOKEN,
            "PAYMENT_DEMO": False,
        }
    )
    with app.app_context():
        upgrade()
        student = User(id=1, email="student@example.test", display_name="Student")
        student.set_password("StrongPass1")
        student.roles = ["student"]
        provider = User(id=2, email="coach@example.test", display_name="Coach")
        provider.set_password("StrongPass1")
        provider.roles = ["coach"]
        db.session.add_all([student, provider])
        db.session.commit()
    return app


def _client(app, user_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
    return client


def _start_connect(client):
    resp = client.post("/api/me/discord/connect")
    assert resp.status_code == 303
    query = parse_qs(urlparse(resp.location).query)
    assert query["scope"] == ["identify"]
    assert query["redirect_uri"] == ["http://localhost/api/me/discord/callback"]
    assert "client_secret" not in query
    return query["state"][0]


def _fake_http_response(payload_dict, status=200):
    raw = json.dumps(payload_dict).encode("utf-8")

    class FakeResp:
        def __init__(self):
            self.status = status

        def read(self, n=-1):
            return raw[:n] if n >= 0 else raw

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    return FakeResp()


def _http_error(code, body=b'{"error":"raw-provider-secret"}', headers=None):
    return HTTPError(
        url="https://discord.com/api/v10/oauth2/token",
        code=code,
        msg="error",
        hdrs=headers or {},
        fp=BytesIO(body),
    )


def test_successful_oauth_flow_and_no_secret_leak(discord_app, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def fake_urlopen(req, timeout=None):
        if req.full_url == oauth.DISCORD_TOKEN_URL:
            return _fake_http_response({"access_token": ACCESS_TOKEN, "token_type": "Bearer"})
        if req.full_url == oauth.DISCORD_ME_URL:
            assert req.headers.get("Authorization") == f"Bearer {ACCESS_TOKEN}"
            return _fake_http_response({"id": STUDENT_DISCORD, "username": "student_user"})
        pytest.fail(f"Unexpected URL {req.full_url}")

    monkeypatch.setattr(oauth, "urlopen", fake_urlopen)
    client = _client(discord_app, 1)
    state = _start_connect(client)
    resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert resp.status_code == 302
    assert "discord_link=linked" in resp.location

    with discord_app.app_context():
        account = db.session.get(DiscordAccount, 1)
        assert account is not None and account.discord_id == STUDENT_DISCORD

    combined = resp.get_data(as_text=True) + caplog.text
    for secret in (CLIENT_SECRET, BOT_TOKEN, AUTH_CODE, ACCESS_TOKEN, state):
        assert secret not in combined


@pytest.mark.parametrize(
    "config_patch,expected_code",
    [
        ({"DISCORD_CLIENT_SECRET": ""}, "missing_oauth_settings"),
        ({"DISCORD_REDIRECT_URI": "http://staging.example.com/api/me/discord/callback"}, "invalid_redirect_uri"),
        ({"DISCORD_REDIRECT_URI": "https://user:pass@example.com/api/me/discord/callback"}, "invalid_redirect_uri"),
        ({"DISCORD_REDIRECT_URI": "https://example.com/api/me/discord/callback?foo=1"}, "invalid_redirect_uri"),
    ],
)
def test_missing_or_invalid_oauth_configuration(discord_app, caplog, config_patch, expected_code):
    caplog.set_level(logging.WARNING)
    discord_app.config.update(config_patch)
    client = _client(discord_app, 1)
    resp = client.post("/api/me/discord/connect")
    assert resp.status_code == 503
    assert "stage=oauth_configuration" in caplog.text
    assert f"error_code={expected_code}" in caplog.text


def test_cross_host_redirect_mismatch_logs_safe_warning(discord_app, caplog):
    caplog.set_level(logging.WARNING)
    discord_app.config["DISCORD_REDIRECT_URI"] = "https://learn2play-staging.onrender.com/api/me/discord/callback"
    client = discord_app.test_client()
    with client.session_transaction(base_url="https://learn2play-staging.vercel.app") as sess:
        sess["_user_id"] = "1"
    resp = client.post("/api/me/discord/connect", base_url="https://learn2play-staging.vercel.app")
    assert resp.status_code == 303
    assert "stage=oauth_configuration" in caplog.text
    assert "error_code=redirect_host_mismatch" in caplog.text
    assert "learn2play-staging.onrender.com" not in caplog.text


def test_state_validation_missing_expired_replayed_cancelled_and_bad_code(discord_app, caplog):
    caplog.set_level(logging.INFO)
    client = _client(discord_app, 1)

    # Missing session state (simulates Vercel->Render cookie loss)
    r_missing = client.get("/api/me/discord/callback", query_string={"state": "orphan-state", "code": AUTH_CODE})
    assert r_missing.status_code == 302 and "discord_link=failed" in r_missing.location
    assert "stage=state_validation" in caplog.text and "error_code=missing_session_state" in caplog.text
    assert "orphan-state" not in caplog.text

    # Expired state
    caplog.clear()
    state = _start_connect(client)
    with client.session_transaction() as sess:
        sess[oauth.SESSION_KEY] = {**sess[oauth.SESSION_KEY], "expires_at": 1}
    r_expired = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert "discord_link=failed" in r_expired.location
    assert "error_code=state_expired" in caplog.text

    # Replayed state (second call has no session record left)
    caplog.clear()
    state = _start_connect(client)
    client.get("/api/me/discord/callback", query_string={"state": state, "error": "access_denied"})
    assert "stage=authorization_callback" in caplog.text and "error_code=access_denied" in caplog.text
    caplog.clear()
    r_replay = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert "discord_link=failed" in r_replay.location
    assert "error_code=missing_session_state" in caplog.text

    # Invalid / missing authorization code
    caplog.clear()
    state = _start_connect(client)
    r_nocode = client.get("/api/me/discord/callback", query_string={"state": state})
    assert "discord_link=failed" in r_nocode.location
    assert "stage=authorization_callback" in caplog.text and "error_code=invalid_authorization_code" in caplog.text


@pytest.mark.parametrize(
    "status_code,expected_error_code",
    [
        (400, "provider_bad_request"),
        (401, "provider_unauthorized"),
        (403, "provider_forbidden"),
        (429, "provider_rate_limited"),
    ],
)
def test_token_exchange_http_errors_logged_safely(discord_app, monkeypatch, caplog, status_code, expected_error_code):
    caplog.set_level(logging.WARNING)
    headers = {"Retry-After": "12"} if status_code == 429 else {}

    def fail_token(req, timeout=None):
        raise _http_error(status_code, body=b'{"error_description":"raw-secret-provider-body"}', headers=headers)

    monkeypatch.setattr(oauth, "urlopen", fail_token)
    client = _client(discord_app, 1)
    state = _start_connect(client)
    resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert resp.status_code == 302
    assert "discord_link=unavailable" in resp.location
    assert "stage=token_exchange" in caplog.text
    assert f"error_code={expected_error_code}" in caplog.text
    assert f"http_status={status_code}" in caplog.text
    assert "raw-secret-provider-body" not in caplog.text
    assert CLIENT_SECRET not in caplog.text
    assert AUTH_CODE not in caplog.text


def test_provider_timeout_and_invalid_identity(discord_app, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)

    def timeout_urlopen(req, timeout=None):
        raise URLError(TimeoutError("timed out"))

    monkeypatch.setattr(oauth, "urlopen", timeout_urlopen)
    client = _client(discord_app, 1)
    state = _start_connect(client)
    resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert "discord_link=unavailable" in resp.location
    assert "stage=token_exchange" in caplog.text
    assert "error_code=provider_timeout" in caplog.text

    # Invalid identity payload from /users/@me
    caplog.clear()

    def bad_identity(req, timeout=None):
        if req.full_url == oauth.DISCORD_TOKEN_URL:
            return _fake_http_response({"access_token": ACCESS_TOKEN, "token_type": "Bearer"})
        return _fake_http_response({"id": "not-a-snowflake"})

    monkeypatch.setattr(oauth, "urlopen", bad_identity)
    state = _start_connect(client)
    resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert "discord_link=unavailable" in resp.location
    assert "stage=identity_validation" in caplog.text
    assert "error_code=invalid_identity" in caplog.text
    assert ACCESS_TOKEN not in caplog.text


def test_database_failure_during_callback_rolls_back_and_logs(discord_app, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(oauth, "fetch_identity", lambda *_: {"id": STUDENT_DISCORD, "username": "stu"})
    monkeypatch.setattr(
        db.session,
        "commit",
        lambda: (_ for _ in ()).throw(OperationalError("INSERT", {}, Exception("sensitive-db-msg"))),
    )
    client = _client(discord_app, 1)
    state = _start_connect(client)
    resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert resp.status_code == 302
    assert "discord_link=unavailable" in resp.location
    assert "stage=database_persistence" in caplog.text
    assert "error_code=database_commit_error" in caplog.text
    assert "sensitive-db-msg" not in caplog.text


def test_guild_membership_bot_config_and_room_eligibility_demo_guard(discord_app, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    with discord_app.app_context():
        db.session.add_all(
            [
                DiscordAccount(user_id=1, discord_id=STUDENT_DISCORD),
                DiscordAccount(user_id=2, discord_id=PROVIDER_DISCORD),
                Appointment(
                    id=10,
                    student_id=1,
                    provider_id=2,
                    role="coach",
                    topic="Coaching",
                    start_time=utcnow() + timedelta(days=1),
                    duration_minutes=60,
                    status="accepted",
                    payment_required=True,
                ),
            ]
        )
        db.session.flush()
        db.session.add(
            Payment(id=10, appointment_id=10, student_id=1, reference="L2P-TEST", amount=100, status="VERIFIED")
        )
        db.session.commit()

    client = _client(discord_app, 1)

    # Guild membership HTTP 403 -> BOT_CONFIG_ERROR
    monkeypatch.setattr(oauth, "_bot_http_request", lambda *_: {"status": 403, "payload": None, "retry_after": None})
    gs = client.get("/api/me/discord/guild-status")
    assert gs.status_code == 200 and gs.json["status"] == "BOT_CONFIG_ERROR"
    assert "stage=guild_membership" in caplog.text
    assert BOT_TOKEN not in caplog.text

    # Guild membership HTTP 429 -> CHECK_UNAVAILABLE with retry_after
    monkeypatch.setattr(oauth, "_bot_http_request", lambda *_: {"status": 429, "payload": None, "retry_after": 7.5})
    gs_429 = client.get("/api/me/discord/guild-status")
    assert gs_429.json["status"] == "CHECK_UNAVAILABLE" and gs_429.json["retry_after"] == 7.5

    # Paid Discord room blocked while PAYMENT_DEMO is True
    discord_app.config["PAYMENT_DEMO"] = True
    blocked = client.post("/api/sessions/10/discord-channel")
    assert blocked.status_code == 403

    # Paid Discord room allowed when PAYMENT_DEMO is False and bot returns 403 (logged safely)
    caplog.clear()
    discord_app.config["PAYMENT_DEMO"] = False
    monkeypatch.setattr(oauth, "check_guild_membership", lambda *_: {"status": "VERIFIED_MEMBER", "is_member": True})
    monkeypatch.setattr(oauth, "_bot_api_request", lambda *_: {"status": 403, "payload": None, "retry_after": None})
    forbidden = client.post("/api/sessions/10/discord-channel")
    assert forbidden.status_code == 503
    assert "stage=room_provisioning" in caplog.text
    assert "error_code=bot_forbidden" in caplog.text
    assert BOT_TOKEN not in caplog.text


def test_token_exchange_invalid_client_invalid_grant_and_non_json_body(discord_app, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    client = _client(discord_app, 1)

    cases = [
        (401, b'{"error":"invalid_client","error_description":"secret-desc"}', "token_exchange_invalid_client", "invalid_client"),
        (400, b'{"error":"invalid_grant","error_description":"bad-code-secret"}', "token_exchange_invalid_grant", "invalid_grant"),
        (403, b"<html><body>Cloudflare error 1010 raw-html-secret</body></html>", "token_exchange_failed", None),
    ]
    for status, body, expected_event, expected_provider_err in cases:
        caplog.clear()
        monkeypatch.setattr(oauth, "urlopen", lambda req, timeout=None, s=status, b=body: (_ for _ in ()).throw(_http_error(s, body=b)))
        state = _start_connect(client)
        resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
        assert resp.status_code == 302
        assert "discord_link=unavailable" in resp.location
        assert "discord_ref=" in resp.location
        assert f"event={expected_event}" in caplog.text
        assert f"http_status={status}" in caplog.text
        if expected_provider_err:
            assert f"provider_error={expected_provider_err}" in caplog.text
        for forbidden_text in ("secret-desc", "bad-code-secret", "raw-html-secret", CLIENT_SECRET, AUTH_CODE):
            assert forbidden_text not in caplog.text


def test_identity_fetch_failure_connection_error_and_quoted_config(discord_app, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    client = _client(discord_app, 1)

    # Identity fetch HTTP 500 on /users/@me
    def fail_me(req, timeout=None):
        if req.full_url == oauth.DISCORD_TOKEN_URL:
            return _fake_http_response({"access_token": ACCESS_TOKEN, "token_type": "Bearer"})
        raise _http_error(500, body=b'{"message":"raw-internal-discord-error"}')

    monkeypatch.setattr(oauth, "urlopen", fail_me)
    state = _start_connect(client)
    resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert "discord_link=unavailable" in resp.location
    assert "stage=identity_fetch" in caplog.text
    assert "event=identity_request_failed" in caplog.text
    assert "raw-internal-discord-error" not in caplog.text
    assert ACCESS_TOKEN not in caplog.text

    # Non-timeout network connection error
    caplog.clear()
    monkeypatch.setattr(oauth, "urlopen", lambda req, timeout=None: (_ for _ in ()).throw(URLError("dns failure")))
    state = _start_connect(client)
    resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert "discord_link=unavailable" in resp.location
    assert "event=network_connection_error" in caplog.text

    # Quoted DISCORD_CLIENT_SECRET rejected as configuration_error without echoing secret
    caplog.clear()
    discord_app.config["DISCORD_CLIENT_SECRET"] = f'"{CLIENT_SECRET}"'
    bad_connect = client.post("/api/me/discord/connect")
    assert bad_connect.status_code == 503
    assert "event=configuration_error" in caplog.text
    assert "error_code=quoted_configuration_value" in caplog.text
    assert CLIENT_SECRET not in caplog.text


def test_linking_works_without_bot_config_and_exposes_session_username(discord_app, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    discord_app.config["DISCORD_BOT_TOKEN"] = None
    discord_app.config["DISCORD_GUILD_ID"] = None
    discord_app.config["DISCORD_SESSIONS_ENABLED"] = False

    def fake_urlopen(req, timeout=None):
        if req.full_url == oauth.DISCORD_TOKEN_URL:
            return _fake_http_response({"access_token": ACCESS_TOKEN, "token_type": "Bearer"})
        return _fake_http_response({"id": STUDENT_DISCORD, "username": "learner_handle"})

    monkeypatch.setattr(oauth, "urlopen", fake_urlopen)
    client = _client(discord_app, 1)
    assert client.get("/api/me/discord").json == {"ok": True, "linked": False}
    state = _start_connect(client)
    resp = client.get("/api/me/discord/callback", query_string={"state": state, "code": AUTH_CODE})
    assert resp.status_code == 302 and "discord_link=linked" in resp.location
    assert "event=discord_link_success" in caplog.text
    assert client.get("/api/me/discord").json == {"ok": True, "linked": True, "username": "learner_handle"}
    assert client.post("/api/me/discord/disconnect").json == {"ok": True, "linked": False}
    assert client.get("/api/me/discord").json == {"ok": True, "linked": False}


def test_gunicorn_access_log_format_redacts_oauth_query_strings():
    from pathlib import Path
    import runpy

    gconf = runpy.run_path(str(Path(__file__).resolve().parents[1] / "gunicorn.conf.py"))
    fmt = gconf["access_log_format"]
    assert "%(U)s" in fmt
    assert "%(r)s" not in fmt
    assert "%(q)s" not in fmt
    assert "%(f)s" not in fmt
    sample = fmt % {
        "h": "127.0.0.1",
        "t": "[13/Dec/2026:00:00:00 +0000]",
        "m": "GET",
        "U": "/api/me/discord/callback",
        "H": "HTTP/1.1",
        "s": "302",
        "b": "256",
        "a": "TestAgent",
    }
    assert "/api/me/discord/callback" in sample
    assert "code=" not in sample and "state=" not in sample
