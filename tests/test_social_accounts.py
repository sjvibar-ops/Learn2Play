
import pytest
from flask_migrate import upgrade
from sqlalchemy.exc import IntegrityError

from Backend import create_app
from Backend.extensions import db
from Backend.database.models import SocialAccount, User


PASSWORD = "DisposableSocialTest1"


@pytest.fixture
def social_app():
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
    })

    with app.app_context():
        # This upgrades only this fixture's temporary in-memory SQLite database.
        upgrade()

    return app


def create_user(user_id, email):
    user = User(
        id=user_id,
        display_name="Social Test Student",
        email=email,
    )
    user.roles = ["student"]
    return user


def test_social_only_account_rejects_local_password(social_app):
    with social_app.app_context():
        user = create_user(1, "social-only@example.test")
        user.set_unusable_password()

        db.session.add(user)
        db.session.commit()

        assert user.has_local_password is False
        assert user.password_hash != PASSWORD
        assert user.check_password(PASSWORD) is False
        assert user.check_password("AnyOtherPassword1") is False


def test_existing_local_password_authentication_is_preserved(social_app):
    with social_app.app_context():
        user = create_user(1, "local@example.test")
        user.set_password(PASSWORD)

        db.session.add(user)
        db.session.commit()

        assert user.has_local_password is True
        assert user.check_password(PASSWORD) is True
        assert user.check_password("WrongPassword1") is False


def test_same_provider_identity_cannot_belong_to_two_users(social_app):
    with social_app.app_context():
        first = create_user(1, "first@example.test")
        second = create_user(2, "second@example.test")

        first.set_password(PASSWORD)
        second.set_password(PASSWORD)

        db.session.add_all([first, second])
        db.session.flush()

        db.session.add(SocialAccount(
            user_id=first.id,
            provider="google",
            provider_user_id="google-sub-123",
        ))
        db.session.commit()

        db.session.add(SocialAccount(
            user_id=second.id,
            provider="google",
            provider_user_id="google-sub-123",
        ))

        with pytest.raises(IntegrityError):
            db.session.commit()

        db.session.rollback()


def test_user_cannot_connect_two_accounts_from_same_provider(social_app):
    with social_app.app_context():
        user = create_user(1, "student@example.test")
        user.set_password(PASSWORD)

        db.session.add(user)
        db.session.flush()

        db.session.add(SocialAccount(
            user_id=user.id,
            provider="google",
            provider_user_id="google-sub-123",
        ))
        db.session.commit()

        db.session.add(SocialAccount(
            user_id=user.id,
            provider="google",
            provider_user_id="google-sub-456",
        ))

        with pytest.raises(IntegrityError):
            db.session.commit()

        db.session.rollback()


def test_user_can_connect_different_providers(social_app):
    with social_app.app_context():
        user = create_user(1, "multi-provider@example.test")
        user.set_password(PASSWORD)

        db.session.add(user)
        db.session.flush()

        db.session.add_all([
            SocialAccount(
                user_id=user.id,
                provider="google",
                provider_user_id="google-sub-123",
            ),
            SocialAccount(
                user_id=user.id,
                provider="discord",
                provider_user_id="discord-user-456",
            ),
            SocialAccount(
                user_id=user.id,
                provider="apple",
                provider_user_id="apple-sub-789",
            ),
        ])

        db.session.commit()

        accounts = SocialAccount.query.filter_by(user_id=user.id).all()

        assert len(accounts) == 3
        assert {account.provider for account in accounts} == {
            "google",
            "discord",
            "apple",
        }


@pytest.mark.parametrize("provider", [
    "facebook",
    "twitter",
    "unknown",
    "",
])
def test_unsupported_provider_is_rejected(social_app, provider):
    with social_app.app_context():
        user = create_user(1, "provider-check@example.test")
        user.set_password(PASSWORD)

        db.session.add(user)
        db.session.flush()

        db.session.add(SocialAccount(
            user_id=user.id,
            provider=provider,
            provider_user_id="provider-user-123",
        ))

        with pytest.raises(IntegrityError):
            db.session.commit()

        db.session.rollback()


@pytest.mark.parametrize("provider_user_id", [
    "",
    " ",
    "   ",
])
def test_blank_provider_identity_is_rejected(social_app, provider_user_id):
    with social_app.app_context():
        user = create_user(1, "blank-identity@example.test")
        user.set_password(PASSWORD)

        db.session.add(user)
        db.session.flush()

        db.session.add(SocialAccount(
            user_id=user.id,
            provider="google",
            provider_user_id=provider_user_id,
        ))

        with pytest.raises(IntegrityError):
            db.session.commit()

        db.session.rollback()


def test_social_only_account_cannot_login_with_local_password(social_app):
    with social_app.app_context():
        user = create_user(1, "social-only-login@example.test")
        user.set_unusable_password()

        db.session.add(user)
        db.session.commit()

    client = social_app.test_client()

    response = client.post("/api/auth/login", json={
        "email": "social-only-login@example.test",
        "password": PASSWORD,
    })

    assert response.status_code == 401

    with client.session_transaction() as session:
        assert "_user_id" not in session
