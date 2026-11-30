
"""Google sign-in and Student registration for Learn2Play."""

import time

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    request,
    session,
    url_for,
)
from flask_login import login_user
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

if __package__:
    from . import google_oauth as oauth
    from .extensions import db
    from .models import SocialAccount, User
else:
    import google_oauth as oauth
    from extensions import db
    from models import SocialAccount, User


google = Blueprint(
    "google_accounts",
    __name__,
    url_prefix="/api/auth/google",
)


@google.before_request
def require_enabled():
    if not current_app.config.get("GOOGLE_SIGN_IN_ENABLED", False):
        abort(404)


@google.after_request
def protect_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _error(message, status):
    return jsonify(ok=False, message=message), status


@google.get("/start")
def start():
    try:
        settings = oauth.get_oauth_settings(current_app.config)
    except oauth.GoogleConfigurationError:
        return _error("Google sign-in is not configured.", 503)

    record = oauth.new_state_record()
    session[oauth.SESSION_KEY] = record

    return redirect(
        oauth.build_authorize_url(settings, record),
        code=303,
    )


@google.get("/callback")
def callback():
    # Consume the OAuth record immediately so it cannot be reused.
    record = session.pop(oauth.SESSION_KEY, None)

    code = request.args.get("code", "")
    received_state = request.args.get("state")

    valid_record = (
        isinstance(record, dict)
        and isinstance(record.get("expires_at"), (int, float))
        and not isinstance(record.get("expires_at"), bool)
        and isinstance(record.get("code_verifier"), str)
        and isinstance(record.get("nonce"), str)
        and isinstance(record.get("state"), str)
        and record["expires_at"] > time.time()
    )

    if (
        not valid_record
        or request.args.get("error")
        or len(request.args.getlist("code")) != 1
        or len(request.args.getlist("state")) != 1
        or not isinstance(code, str)
        or not 0 < len(code) <= oauth.MAX_CODE_LENGTH
        or not oauth.state_matches(record["state"], received_state)
    ):
        return _error(
            "Google authorization expired, was denied, or was invalid.",
            400,
        )

    # Do not keep an existing database transaction open during network calls.
    db.session.rollback()

    try:
        settings = oauth.get_oauth_settings(current_app.config)
        identity = oauth.fetch_identity(
            settings,
            code,
            record["code_verifier"],
            record["nonce"],
        )
    except (oauth.GoogleConfigurationError, oauth.GoogleOAuthError):
        return _error(
            "Google authorization could not be completed.",
            503,
        )

    if not isinstance(identity, dict):
        return _error("Google identity could not be verified.", 400)

    provider_user_id = identity.get("provider_user_id")
    email = identity.get("email")
    display_name = identity.get("display_name", "")

    if (
        not isinstance(provider_user_id, str)
        or not 1 <= len(provider_user_id) <= 255
        or not isinstance(email, str)
        or not email.strip()
        or len(email.strip()) > 120
        or identity.get("email_verified") is not True
    ):
        return _error("Google identity could not be verified.", 400)

    email = email.strip().lower()

    # First check whether this exact Google identity is already linked.
    social_account = SocialAccount.query.filter_by(
        provider="google",
        provider_user_id=provider_user_id,
    ).first()

    if social_account is not None:
        user = (
            db.session.query(User)
            .filter_by(id=social_account.user_id)
            .with_for_update()
            .first()
        )

        if user is None or not user.is_active:
            return _error("This Learn2Play account is unavailable.", 403)

        login_user(user)
        return redirect(url_for("main.dashboard"), code=303)

    # Never automatically link an existing account based on matching email.
    existing_user = (
        User.query
        .filter(func.lower(User.email) == email)
        .first()
    )

    if existing_user is not None:
        return _error(
            "An account already uses this email. Sign in using that account instead.",
            409,
        )

    # Use Google's display name only when creating the account.
    safe_display_name = (
        display_name.strip()[:80]
        if isinstance(display_name, str)
        else ""
    )

    if not safe_display_name:
        safe_display_name = email.split("@", 1)[0][:80] or "Student"

    # Google registration always creates a Student account.
    user = User(
        display_name=safe_display_name,
        email=email,
        is_admin=False,
        is_active=True,
    )
    user.roles = ["student"]
    user.set_unusable_password()

    try:
        db.session.add(user)
        db.session.flush()

        db.session.add(
            SocialAccount(
                user_id=user.id,
                provider="google",
                provider_user_id=provider_user_id,
            )
        )

        db.session.commit()

    except IntegrityError:
        db.session.rollback()

        # Another request may have created this Google identity first.
        social_account = SocialAccount.query.filter_by(
            provider="google",
            provider_user_id=provider_user_id,
        ).first()

        if social_account is not None:
            existing_user = (
                db.session.query(User)
                .filter_by(id=social_account.user_id)
                .with_for_update()
                .first()
            )

            if existing_user is not None and existing_user.is_active:
                login_user(existing_user)
                return redirect(url_for("main.dashboard"), code=303)

        return _error(
            "This Google identity or email is already associated with an account.",
            409,
        )

    login_user(user)
    return redirect(url_for("main.dashboard"), code=303)
