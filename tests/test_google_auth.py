import json
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from flask_migrate import upgrade
from sqlalchemy.exc import IntegrityError

from Backend.auth import google_oauth
from Backend import create_app
from Backend.extensions import db
from Backend.database.models import SocialAccount, User


CLIENT_ID = "google-test-client"
CLIENT_SECRET = "google-test-secret"
REDIRECT_URI = "http://localhost/api/auth/google/callback"
GOOGLE_ID = "google-subject-123"
GOOGLE_EMAIL = "newstudent@example.test"

IDENTITY = {
    "provider_user_id": GOOGLE_ID,
    "email": GOOGLE_EMAIL,
    "email_verified": True,
    "display_name": "Google Student",
}


@pytest.fixture
def google_app(monkeypatch):
    def reject_live_http(*args, **kwargs):
        pytest.fail("Google tests must not make live HTTP requests")

    monkeypatch.setattr(google_oauth, "_open_url", reject_live_http)

    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "GOOGLE_SIGN_IN_ENABLED": True,
        "GOOGLE_CLIENT_ID": CLIENT_ID,
        "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
        "GOOGLE_REDIRECT_URI": REDIRECT_URI,
    })

    with app.app_context():
        upgrade()

        for index in (1, 2):
            user = User(
                id=index,
                email=f"user{index}@example.test",
                display_name=f"Existing Student {index}",
                is_admin=False,
                is_active=True,
            )
            user.set_password("Disposable1")
            user.roles = ["student"]
            db.session.add(user)

        db.session.commit()

    return app


def start(client):
    response = client.get("/api/auth/google/start")

    assert response.status_code == 303
    assert response.location.startswith(google_oauth.AUTHORIZE_URL)

    query = parse_qs(urlparse(response.location).query)

    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [REDIRECT_URI]
    assert query["response_type"] == ["code"]
    assert query["scope"] == ["openid email profile"]
    assert query["code_challenge_method"] == ["S256"]
    assert "client_secret" not in query

    return query


def finish(client, state, code="mock-google-code"):
    return client.get(
        "/api/auth/google/callback",
        query_string={"state": state, "code": code},
    )


def mock_identity(monkeypatch, identity=None):
    monkeypatch.setattr(
        google_oauth,
        "fetch_identity",
        lambda *args: dict(identity or IDENTITY),
    )


def test_google_feature_flag_disabled(google_app):
    google_app.config["GOOGLE_SIGN_IN_ENABLED"] = False

    client = google_app.test_client()

    assert client.get("/api/auth/google/start").status_code == 404
    assert client.get("/api/auth/google/callback").status_code == 404


def test_google_start_creates_state_nonce_and_pkce(google_app):
    client = google_app.test_client()
    query = start(client)

    with client.session_transaction() as session:
        record = session[google_oauth.SESSION_KEY]

    assert record["state"] == query["state"][0]
    assert record["nonce"] == query["nonce"][0]
    assert record["code_challenge"] == query["code_challenge"][0]
    assert record["expires_at"] > time.time()
    assert 43 <= len(record["code_verifier"]) <= 128


def test_google_callback_rejects_missing_mismatched_and_reused_state(
    google_app,
    monkeypatch,
):
    mock_identity(monkeypatch)
    client = google_app.test_client()

    assert client.get(
        "/api/auth/google/callback",
        query_string={"state": "missing", "code": "mock-code"},
    ).status_code == 400

    query = start(client)
    assert finish(client, "wrong-state").status_code == 400

    # A failed state check consumes the previous OAuth record.
    query = start(client)
    state = query["state"][0]

    assert finish(client, state).status_code == 303

    # The successful callback also consumes the OAuth record.
    assert finish(client, state).status_code == 400


def test_google_callback_rejects_expired_and_denied_authorization(google_app):
    client = google_app.test_client()

    query = start(client)
    state = query["state"][0]

    with client.session_transaction() as session:
        record = dict(session[google_oauth.SESSION_KEY])
        record["expires_at"] = 0
        session[google_oauth.SESSION_KEY] = record

    assert finish(client, state).status_code == 400

    query = start(client)
    state = query["state"][0]

    response = client.get(
        "/api/auth/google/callback",
        query_string={"state": state, "error": "access_denied"},
    )

    assert response.status_code == 400


def test_google_callback_rejects_duplicate_parameters(google_app):
    client = google_app.test_client()
    query = start(client)
    state = query["state"][0]

    response = client.get(
        "/api/auth/google/callback",
        query_string=[
            ("state", state),
            ("state", state),
            ("code", "mock-code"),
        ],
    )

    assert response.status_code == 400


def test_google_registration_creates_student_without_local_password(
    google_app,
    monkeypatch,
):
    mock_identity(monkeypatch)
    client = google_app.test_client()

    query = start(client)
    response = finish(client, query["state"][0])

    assert response.status_code == 303
    assert response.location.endswith("/dashboard")

    with google_app.app_context():
        user = User.query.filter_by(email=GOOGLE_EMAIL).one()

        assert user.display_name == "Google Student"
        assert user.roles == ["student"]
        assert user.is_admin is False
        assert user.is_active is True
        assert user.has_local_password is False
        assert user.check_password("Disposable1") is False

        account = SocialAccount.query.filter_by(
            provider="google",
            provider_user_id=GOOGLE_ID,
        ).one()

        assert account.user_id == user.id

    with client.session_transaction() as session:
        assert session["_user_id"] == str(user.id)


def test_google_registration_uses_email_prefix_when_name_is_missing(
    google_app,
    monkeypatch,
):
    identity = {
        **IDENTITY,
        "display_name": "",
        "email": "fallback@example.test",
        "provider_user_id": "google-subject-fallback",
    }
    mock_identity(monkeypatch, identity)

    client = google_app.test_client()
    query = start(client)

    assert finish(client, query["state"][0]).status_code == 303

    with google_app.app_context():
        user = User.query.filter_by(
            email="fallback@example.test",
        ).one()

        assert user.display_name == "fallback"
        assert user.roles == ["student"]


def test_existing_google_identity_signs_in_without_overwriting_profile(
    google_app,
    monkeypatch,
):
    mock_identity(monkeypatch)

    with google_app.app_context():
        user = db.session.get(User, 1)
        user.display_name = "My Existing Profile Name"

        db.session.add(
            SocialAccount(
                user_id=user.id,
                provider="google",
                provider_user_id=GOOGLE_ID,
            )
        )
        db.session.commit()

    client = google_app.test_client()
    query = start(client)

    response = finish(client, query["state"][0])

    assert response.status_code == 303
    assert response.location.endswith("/dashboard")

    with google_app.app_context():
        user = db.session.get(User, 1)

        assert user.display_name == "My Existing Profile Name"
        assert user.has_local_password is True
        assert user.roles == ["student"]

    with client.session_transaction() as session:
        assert session["_user_id"] == "1"


def test_matching_existing_email_is_not_automatically_linked(
    google_app,
    monkeypatch,
):
    identity = {
        **IDENTITY,
        "email": "user1@example.test",
    }
    mock_identity(monkeypatch, identity)

    client = google_app.test_client()
    query = start(client)

    response = finish(client, query["state"][0])

    assert response.status_code == 409

    with google_app.app_context():
        assert SocialAccount.query.filter_by(
            provider="google",
            provider_user_id=GOOGLE_ID,
        ).first() is None

        assert User.query.count() == 2

    with client.session_transaction() as session:
        assert "_user_id" not in session


def test_inactive_linked_google_account_cannot_sign_in(
    google_app,
    monkeypatch,
):
    mock_identity(monkeypatch)

    with google_app.app_context():
        user = db.session.get(User, 1)
        user.is_active = False

        db.session.add(
            SocialAccount(
                user_id=user.id,
                provider="google",
                provider_user_id=GOOGLE_ID,
            )
        )
        db.session.commit()

    client = google_app.test_client()
    query = start(client)

    response = finish(client, query["state"][0])

    assert response.status_code == 403

    with client.session_transaction() as session:
        assert "_user_id" not in session


def test_invalid_provider_identity_is_rejected(google_app, monkeypatch):
    invalid_identity = {
        **IDENTITY,
        "email_verified": False,
    }
    mock_identity(monkeypatch, invalid_identity)

    client = google_app.test_client()
    query = start(client)

    response = finish(client, query["state"][0])

    assert response.status_code == 400

    with google_app.app_context():
        assert User.query.count() == 2
        assert SocialAccount.query.count() == 0


def test_provider_error_is_redacted(google_app, monkeypatch, caplog):
    def failed_identity(*args):
        raise google_oauth.GoogleOAuthError("mock-sensitive-response")

    monkeypatch.setattr(google_oauth, "fetch_identity", failed_identity)

    client = google_app.test_client()
    query = start(client)

    response = finish(client, query["state"][0])

    assert response.status_code == 503
    assert "mock-sensitive-response" not in (
        response.get_data(as_text=True) + caplog.text
    )
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cache-Control"] == "no-store"


def test_invalid_google_configuration_is_rejected():
    with pytest.raises(google_oauth.GoogleConfigurationError):
        google_oauth.get_oauth_settings({
            "GOOGLE_CLIENT_ID": CLIENT_ID,
            "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
            "GOOGLE_REDIRECT_URI": "http://example.test/callback",
        })

    with pytest.raises(google_oauth.GoogleConfigurationError):
        google_oauth.get_oauth_settings({
            "GOOGLE_CLIENT_ID": CLIENT_ID,
            "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
            "GOOGLE_REDIRECT_URI": "https://example.test/callback#fragment",
        })


def test_google_configuration_accepts_https_and_localhost():
    https_settings = google_oauth.get_oauth_settings({
        "GOOGLE_CLIENT_ID": CLIENT_ID,
        "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
        "GOOGLE_REDIRECT_URI": "https://example.test/callback",
    })

    local_settings = google_oauth.get_oauth_settings({
        "GOOGLE_CLIENT_ID": CLIENT_ID,
        "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
        "GOOGLE_REDIRECT_URI": REDIRECT_URI,
    })

    assert https_settings["redirect_uri"] == "https://example.test/callback"
    assert local_settings["redirect_uri"] == REDIRECT_URI


def test_google_state_comparison_rejects_invalid_values():
    assert google_oauth.state_matches("same", "same")
    assert not google_oauth.state_matches("expected", "different")
    assert not google_oauth.state_matches(None, "received")
    assert not google_oauth.state_matches("expected", None)


def test_google_identity_jwt_signature_and_claims(monkeypatch):
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    public_jwk = json.loads(
        jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key())
    )
    public_jwk.update({
        "kid": "test-google-key",
        "use": "sig",
        "alg": "RS256",
    })

    monkeypatch.setattr(
        google_oauth,
        "_read_json_response",
        lambda request: {"keys": [public_jwk]},
    )

    nonce = "expected-test-nonce"
    now = int(time.time())

    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": GOOGLE_ID,
        "iat": now,
        "exp": now + 300,
        "nonce": nonce,
        "email": GOOGLE_EMAIL,
        "email_verified": True,
        "name": "Google Student",
    }

    token = jwt.encode(
        claims,
        private_key,
        algorithm="RS256",
        headers={"kid": "test-google-key"},
    )

    identity = google_oauth.validate_identity(
        token,
        CLIENT_ID,
        nonce,
    )

    assert identity == {
        "provider_user_id": GOOGLE_ID,
        "email": GOOGLE_EMAIL,
        "email_verified": True,
        "display_name": "Google Student",
    }


def test_google_identity_jwt_rejects_wrong_nonce(monkeypatch):
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    public_jwk = json.loads(
        jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key())
    )
    public_jwk.update({
        "kid": "test-google-key",
        "use": "sig",
        "alg": "RS256",
    })

    monkeypatch.setattr(
        google_oauth,
        "_read_json_response",
        lambda request: {"keys": [public_jwk]},
    )

    now = int(time.time())
    token = jwt.encode(
        {
            "iss": "https://accounts.google.com",
            "aud": CLIENT_ID,
            "sub": GOOGLE_ID,
            "iat": now,
            "exp": now + 300,
            "nonce": "wrong-nonce",
            "email": GOOGLE_EMAIL,
            "email_verified": True,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "test-google-key"},
    )

    with pytest.raises(google_oauth.GoogleOAuthError):
        google_oauth.validate_identity(
            token,
            CLIENT_ID,
            "expected-nonce",
        )


def make_signed_google_token(monkeypatch, claim_overrides=None):
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    public_jwk = json.loads(
        jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key())
    )
    public_jwk.update({
        "kid": "test-google-key",
        "use": "sig",
        "alg": "RS256",
    })

    monkeypatch.setattr(
        google_oauth,
        "_read_json_response",
        lambda request: {"keys": [public_jwk]},
    )

    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": GOOGLE_ID,
        "iat": now,
        "exp": now + 300,
        "nonce": "expected-test-nonce",
        "email": GOOGLE_EMAIL,
        "email_verified": True,
    }

    if claim_overrides:
        claims.update({
            claim: now + value if claim in ("exp", "iat") else value
            for claim, value in claim_overrides.items()
        })

    return jwt.encode(
        claims,
        private_key,
        algorithm="RS256",
        headers={"kid": "test-google-key"},
    )


@pytest.mark.parametrize(
    "claim_overrides",
    [
        {"iss": "https://example.com"},
        {"aud": "another-google-client"},
        {"exp": -120},
        {"iat": 120},
        {"azp": "another-google-client"},
    ],
    ids=[
        "wrong-issuer",
        "wrong-audience",
        "expired-token",
        "future-issued-at",
        "wrong-authorized-party",
    ],
)
def test_google_identity_jwt_rejects_invalid_claims(
    monkeypatch,
    claim_overrides,
):
    token = make_signed_google_token(monkeypatch, claim_overrides)

    with pytest.raises(google_oauth.GoogleOAuthError):
        google_oauth.validate_identity(
            token,
            CLIENT_ID,
            "expected-test-nonce",
        )


def test_social_account_unique_constraints_remain_enforced(google_app):
    with google_app.app_context():
        db.session.add(
            SocialAccount(
                user_id=1,
                provider="google",
                provider_user_id=GOOGLE_ID,
            )
        )
        db.session.commit()

        db.session.add(
            SocialAccount(
                user_id=2,
                provider="google",
                provider_user_id=GOOGLE_ID,
            )
        )

        with pytest.raises(IntegrityError):
            db.session.commit()

        db.session.rollback()

        assert SocialAccount.query.count() == 1
