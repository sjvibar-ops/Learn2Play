from urllib.parse import parse_qs, urlparse

import pytest
from flask_migrate import upgrade

from Backend.discord import discord_oauth
from Backend import create_app
from Backend.extensions import db
from Backend.database.models import DiscordAccount, User


IDENTITY = "123456789012345678"


@pytest.fixture
def linked_app(monkeypatch):
    def reject_live_http(*args, **kwargs):
        pytest.fail("Discord tests must use fake HTTP")

    monkeypatch.setattr(discord_oauth, "urlopen", reject_live_http)
    app = create_app({
        "TESTING": True, "WTF_CSRF_ENABLED": False, "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "DISCORD_LINKING_ENABLED": True, "DISCORD_CLIENT_ID": "test-client",
        "DISCORD_CLIENT_SECRET": "test-secret", "DISCORD_REDIRECT_URI": "http://localhost/callback",
        "DISCORD_GUILD_ID": IDENTITY, "DISCORD_BOT_TOKEN": "test-bot",
    })
    with app.app_context():
        upgrade()
        for index in (1, 2):
            user = User(id=index, email=f"user{index}@example.test", display_name="Student")
            user.set_password("Disposable1")
            user.roles = ["student"]
            db.session.add(user)
        db.session.commit()
    return app


def signed_in(app, user_id):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
    return client


def start(client):
    response = client.post("/api/me/discord/connect")
    assert response.status_code == 303
    query = parse_qs(urlparse(response.location).query)
    assert query["scope"] == ["identify"]
    assert "client_secret" not in query
    return query["state"][0]


def finish(client, state, code="mock-code"):
    return client.get("/api/me/discord/callback", query_string={"state": state, "code": code})


def test_link_conflict_membership_and_unlink(linked_app, monkeypatch):
    monkeypatch.setattr(discord_oauth, "fetch_identity", lambda *_: {"id": IDENTITY})
    monkeypatch.setattr(discord_oauth, "_bot_http_request",
                        lambda *_: {"status": 404, "payload": {"code": 10007}})
    first, second = signed_in(linked_app, 1), signed_in(linked_app, 2)
    state = start(first)
    assert finish(first, state).status_code == 302
    replay = finish(first, state)
    assert replay.status_code == 302
    assert "discord_link=failed" in replay.location
    conflict = finish(second, start(second))
    assert conflict.status_code == 302
    assert "discord_link=conflict" in conflict.location
    assert first.get("/api/me/discord/guild-status").json["is_member"] is False
    with linked_app.app_context():
        assert db.session.get(DiscordAccount, 1).discord_id == IDENTITY
        assert db.session.get(User, 1).roles == ["student"]
    assert first.post("/api/me/discord/disconnect").json["linked"] is False
    assert first.get("/api/me/discord/guild-status").json["status"] == "NOT_LINKED"


def test_invalid_expired_and_denied_callback(linked_app):
    client = signed_in(linked_app, 1)
    invalid = finish(client, "bad")
    assert invalid.status_code == 302
    assert "discord_link=failed" in invalid.location
    state = start(client)
    with client.session_transaction() as session:
        session[discord_oauth.SESSION_KEY] = {
            **session[discord_oauth.SESSION_KEY], "expires_at": 0,
        }
    expired = finish(client, state)
    assert expired.status_code == 302
    assert "discord_link=failed" in expired.location
    state = start(client)
    response = client.get("/api/me/discord/callback", query_string={"state": state, "error": "access_denied"})
    assert response.status_code == 302
    assert "discord_link=cancelled" in response.location


def test_authentication_feature_flag_and_redacted_errors(linked_app, monkeypatch, caplog):
    assert linked_app.test_client().post("/api/me/discord/connect").status_code in (302, 401)
    client = signed_in(linked_app, 1)

    def failed_exchange(*_):
        raise discord_oauth.DiscordOAuthError("mock-sensitive-response")

    monkeypatch.setattr(discord_oauth, "fetch_identity", failed_exchange)
    response = finish(client, start(client))
    assert response.status_code == 302
    assert "discord_link=unavailable" in response.location
    assert "mock-sensitive-response" not in response.get_data(as_text=True) + caplog.text
    assert response.headers["Referrer-Policy"] == "no-referrer"
    linked_app.config["DISCORD_LINKING_ENABLED"] = False
    assert client.post("/api/me/discord/connect").status_code == 404


def test_settings_exposes_discord_link_state(linked_app):
    client=signed_in(linked_app,1);page=client.get("/settings#roles");assert page.status_code==200;html=page.get_data(as_text=True)
    assert 'id="discordAccountPanel"' in html and 'id="discordAccountStatus"' in html and 'id="discordGuildCheck"' in html
    assert client.get("/api/me/discord").json=={"ok":True,"linked":False}


def test_discord_server_invite_url_validation():
    from Backend.config import validate_discord_server_invite_url

    assert validate_discord_server_invite_url("https://discord.gg/learn2play-test") == "https://discord.gg/learn2play-test"
    assert validate_discord_server_invite_url("https://discord.com/invite/learn2play-test") == "https://discord.com/invite/learn2play-test"
    for invalid in (
        None, "", "http://discord.gg/invite", "https://example.com/invite",
        "https://discord.gg/", "https://discord.com/learn2play-test",
        "https://user@discord.gg/invite", "https://discord.gg/invite?next=https://example.com",
    ):
        assert validate_discord_server_invite_url(invalid) is None


def test_settings_discord_community_invite_is_opt_in(linked_app):
    client = signed_in(linked_app, 1)
    linked_app.config["DISCORD_SERVER_INVITE_URL"] = "https://discord.gg/learn2play-test"
    page = client.get("/settings")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'id="discordCommunity"' in html
    assert 'href="https://discord.gg/learn2play-test" target="_blank" rel="noopener noreferrer"' in html

    linked_app.config["DISCORD_SERVER_INVITE_URL"] = None
    page = client.get("/settings")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "The community invite link is not configured right now." in html
    assert 'id="discordCommunity"' in html
