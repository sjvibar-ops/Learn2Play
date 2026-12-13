"""Optional Discord linking. Learn2Play remains the sign-in authority."""

import logging
import time
from urllib.parse import urlparse

from flask import Blueprint, abort, current_app, jsonify, redirect, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from Backend.discord import discord_guard as guard
from Backend.discord import discord_oauth as oauth
from Backend.extensions import db
from Backend.database.models import DiscordAccount, DiscordRoom, User
from Backend.sessions.scheduling import lock_schedules, reservation_errors

discord = Blueprint("discord_accounts", __name__, url_prefix="/api/me/discord")


DISCORD_USERNAME_SESSION_KEY = "discord_username"


def _normalize_discord_username(raw_username):
    """Return safe printable display text for a linked Discord username, or None."""
    if not isinstance(raw_username, str):
        return None
    cleaned = raw_username.strip()
    if not cleaned or len(cleaned) > 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    return cleaned


def _redirect_host_mismatch(redirect_uri):
    """Detect cross-host OAuth start vs configured redirect URI without logging URLs."""
    parsed = urlparse(redirect_uri)
    configured_host = (parsed.hostname or "").lower()
    request_host = (request.host or "").split(":", 1)[0].lower()
    if not configured_host or not request_host:
        return False
    return configured_host != request_host


@discord.before_request
def require_enabled():
    if not current_app.config["DISCORD_LINKING_ENABLED"]:
        abort(404)
    if current_user.is_authenticated and not inspect(db.engine).has_table("discord_accounts"):
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="database_persistence",
            outcome="failed",
            error_code="missing_discord_accounts_table",
        )
        return jsonify(ok=False, message="Discord account storage is unavailable."), 503


@discord.after_request
def protect_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@discord.post("/connect")
@login_required
def connect():
    correlation_id = oauth.new_correlation_id()
    try:
        settings = oauth.get_oauth_settings(current_app.config)
    except oauth.DiscordConfigurationError as exc:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="oauth_configuration",
            event="configuration_error",
            outcome="failed",
            error_code=getattr(exc, "error_code", "invalid_configuration"),
            exc=exc,
            correlation_id=correlation_id,
        )
        return jsonify(ok=False, message="Discord linking is unavailable."), 503
    cooldown = guard.get_active_cooldown(current_app, user_id=current_user.id)
    if cooldown is not None:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="authorization_callback",
            event="discord_rate_limited",
            outcome="failed",
            error_code="cooldown_active",
            retry_after=cooldown["retry_after"],
            correlation_id=correlation_id,
        )
        prefers_json = (
            request.accept_mimetypes.accept_json
            and request.accept_mimetypes["application/json"] > request.accept_mimetypes["text/html"]
        )
        if prefers_json:
            resp = jsonify(
                ok=False,
                message="Discord is temporarily limiting connection requests. Please wait before trying again.",
                retry_after=cooldown["retry_after"],
                retry_at=cooldown["retry_at"],
                correlation_id=correlation_id,
            )
            resp.headers["Retry-After"] = str(cooldown["retry_after"])
            return resp, 429
        return redirect(
            url_for(
                "main.settings",
                discord_link="rate_limited",
                discord_retry_after=cooldown["retry_after"],
                discord_ref=correlation_id,
                _anchor="roles",
            ),
            code=303,
        )
    if _redirect_host_mismatch(settings["redirect_uri"]):
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="oauth_configuration",
            event="configuration_warning",
            outcome="warning",
            error_code="redirect_host_mismatch",
            correlation_id=correlation_id,
        )
    state, record = oauth.new_state_record(current_user.id)
    session[oauth.SESSION_KEY] = record
    return redirect(oauth.build_authorize_url(settings, state), code=303)


def _validate_callback_state(record, states, errors, user_id):
    if not isinstance(record, dict):
        return "missing_session_state"
    if record.get("user_id") != user_id:
        return "user_mismatch"
    expires_at = record.get("expires_at")
    if type(expires_at) is not int or expires_at <= int(time.time()):
        return "state_expired"
    if len(states) != 1:
        return "invalid_state_param"
    if not oauth.state_matches(record.get("state"), states[0]):
        return "state_mismatch"
    if len(errors) > 1:
        return "invalid_error_param"
    return None


@discord.get("/callback")
@login_required
def callback():
    correlation_id = oauth.new_correlation_id()
    record = session.pop(oauth.SESSION_KEY, None)
    states = request.args.getlist("state")
    errors = request.args.getlist("error")
    codes = request.args.getlist("code")

    state_error = _validate_callback_state(record, states, errors, current_user.id)
    if state_error is not None:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="state_validation",
            event="state_validation_failed",
            outcome="failed",
            error_code=state_error,
            correlation_id=correlation_id,
        )
        return redirect(
            url_for("main.settings", discord_link="failed", discord_ref=correlation_id, _anchor="roles")
        )

    if errors:
        cancelled = errors[0] == "access_denied"
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="authorization_callback",
            event="authorization_denied",
            outcome="cancelled" if cancelled else "failed",
            error_code="access_denied" if cancelled else "provider_authorization_error",
            correlation_id=correlation_id,
            level=logging.INFO if cancelled else logging.WARNING,
        )
        params = {"discord_link": "cancelled" if cancelled else "failed", "_anchor": "roles"}
        if not cancelled:
            params["discord_ref"] = correlation_id
        return redirect(url_for("main.settings", **params))

    if len(codes) != 1 or not isinstance(codes[0], str) or not 0 < len(codes[0]) <= oauth.MAX_CODE_LENGTH:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="authorization_callback",
            event="missing_authorization_code",
            outcome="failed",
            error_code="invalid_authorization_code",
            correlation_id=correlation_id,
        )
        return redirect(
            url_for("main.settings", discord_link="failed", discord_ref=correlation_id, _anchor="roles")
        )

    if not guard.claim_callback_state(current_app, states[0], expires_at=record.get("expires_at")):
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="state_validation",
            event="state_validation_failed",
            outcome="failed",
            error_code="duplicate_callback_state",
            correlation_id=correlation_id,
        )
        return redirect(
            url_for("main.settings", discord_link="failed", discord_ref=correlation_id, _anchor="roles")
        )

    uid = current_user.id
    db.session.rollback()

    active_cooldown = guard.get_active_cooldown(current_app, user_id=uid)
    if active_cooldown is not None:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="token_exchange",
            event="discord_rate_limited",
            outcome="failed",
            error_code="cooldown_active",
            retry_after=active_cooldown["retry_after"],
            correlation_id=correlation_id,
        )
        return redirect(
            url_for(
                "main.settings",
                discord_link="rate_limited",
                discord_retry_after=active_cooldown["retry_after"],
                discord_ref=correlation_id,
                _anchor="roles",
            )
        )

    try:
        cfg = oauth.get_oauth_settings(current_app.config)
    except oauth.DiscordConfigurationError as exc:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="oauth_configuration",
            event="configuration_error",
            outcome="failed",
            error_code=getattr(exc, "error_code", "invalid_configuration"),
            exc=exc,
            correlation_id=correlation_id,
        )
        return redirect(
            url_for("main.settings", discord_link="unavailable", discord_ref=correlation_id, _anchor="roles")
        )

    try:
        identity = oauth.fetch_identity(cfg, codes[0])
        did = oauth.validate_identity(identity)
    except oauth.DiscordConfigurationError as exc:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="oauth_configuration",
            event="configuration_error",
            outcome="failed",
            error_code=getattr(exc, "error_code", "invalid_configuration"),
            exc=exc,
            correlation_id=correlation_id,
        )
        return redirect(
            url_for("main.settings", discord_link="unavailable", discord_ref=correlation_id, _anchor="roles")
        )
    except oauth.DiscordOAuthError as exc:
        rate_limit_meta = getattr(exc, "rate_limit_meta", None)
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage=getattr(exc, "stage", None) or "token_exchange",
            event=getattr(exc, "event", None) or "token_exchange_failed",
            outcome="failed",
            error_code=getattr(exc, "error_code", "discord_oauth_error"),
            provider_error=getattr(exc, "provider_error", None),
            exc=exc,
            http_status=getattr(exc, "http_status", None),
            retry_after=getattr(exc, "retry_after", None),
            rate_limit_meta=rate_limit_meta,
            correlation_id=correlation_id,
        )
        is_rate_limited = (
            getattr(exc, "http_status", None) == 429
            or getattr(exc, "event", None) == "discord_rate_limited"
        )
        if is_rate_limited:
            recorded = guard.record_rate_limit(
                current_app,
                user_id=uid,
                retry_after=getattr(exc, "retry_after", None),
                shared_scope=oauth.is_shared_rate_limit(rate_limit_meta),
            )
            return redirect(
                url_for(
                    "main.settings",
                    discord_link="rate_limited",
                    discord_retry_after=recorded["retry_after"],
                    discord_ref=correlation_id,
                    _anchor="roles",
                )
            )
        return redirect(
            url_for("main.settings", discord_link="unavailable", discord_ref=correlation_id, _anchor="roles")
        )

    try:
        user = db.session.get(User, uid, populate_existing=True, with_for_update=True)
        if user is None or not user.is_active:
            db.session.rollback()
            oauth.log_discord_diagnostic(
                current_app.logger,
                stage="database_persistence",
                event="database_link_failed",
                outcome="failed",
                error_code="user_inactive_or_missing",
                correlation_id=correlation_id,
            )
            return redirect(
                url_for("main.settings", discord_link="failed", discord_ref=correlation_id, _anchor="roles")
            )

        account = db.session.get(DiscordAccount, uid)
        if account is not None:
            if account.discord_id != did:
                db.session.rollback()
                oauth.log_discord_diagnostic(
                    current_app.logger,
                    stage="database_persistence",
                    event="discord_account_already_linked",
                    outcome="failed",
                    error_code="account_already_linked_different_id",
                    correlation_id=correlation_id,
                )
                return redirect(
                    url_for("main.settings", discord_link="conflict", discord_ref=correlation_id, _anchor="roles")
                )
        else:
            db.session.add(DiscordAccount(user_id=uid, discord_id=did))
            db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="database_persistence",
            event="discord_account_already_linked",
            outcome="failed",
            error_code="discord_account_conflict",
            exc=exc,
            correlation_id=correlation_id,
        )
        return redirect(
            url_for("main.settings", discord_link="conflict", discord_ref=correlation_id, _anchor="roles")
        )
    except SQLAlchemyError as exc:
        db.session.rollback()
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="database_persistence",
            event="database_link_failed",
            outcome="failed",
            error_code="database_commit_error",
            exc=exc,
            correlation_id=correlation_id,
        )
        return redirect(
            url_for("main.settings", discord_link="unavailable", discord_ref=correlation_id, _anchor="roles")
        )

    username = _normalize_discord_username(identity.get("username") if isinstance(identity, dict) else None)
    if username:
        session[DISCORD_USERNAME_SESSION_KEY] = username
    else:
        session.pop(DISCORD_USERNAME_SESSION_KEY, None)

    oauth.log_discord_diagnostic(
        current_app.logger,
        stage="database_persistence",
        event="discord_link_success",
        outcome="ok",
        error_code="linked",
        correlation_id=correlation_id,
        level=logging.INFO,
    )
    return redirect(url_for("main.settings", discord_link="linked", _anchor="roles"))


@discord.get("")
@login_required
def status():
    linked = db.session.get(DiscordAccount, current_user.id) is not None
    payload = {"ok": True, "linked": linked}
    if linked:
        username = _normalize_discord_username(session.get(DISCORD_USERNAME_SESSION_KEY))
        if username:
            payload["username"] = username
    else:
        session.pop(DISCORD_USERNAME_SESSION_KEY, None)
        cooldown = guard.get_active_cooldown(current_app, user_id=current_user.id)
        if cooldown is not None:
            payload["cooldown"] = cooldown
    return jsonify(payload)


@discord.get("/guild-status")
@login_required
def guild_status():
    account = db.session.get(DiscordAccount, current_user.id)
    if account is None:
        return jsonify(ok=True, status="NOT_LINKED", is_member=None)
    discord_id = account.discord_id
    db.session.rollback()
    try:
        settings = oauth.get_bot_settings(current_app.config)
    except oauth.DiscordConfigurationError as exc:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="guild_membership",
            outcome="failed",
            error_code=getattr(exc, "error_code", "missing_bot_settings"),
            exc=exc,
        )
        return jsonify(ok=True, status="BOT_CONFIG_ERROR", is_member=None)
    result = oauth.check_guild_membership(settings, discord_id)
    if result["status"] in (oauth.STATUS_BOT_CONFIG_ERROR, oauth.STATUS_CHECK_UNAVAILABLE):
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="guild_membership",
            outcome="failed",
            error_code=result["status"].lower(),
            retry_after=result.get("retry_after"),
        )
    return jsonify(ok=True, **result)


@discord.post("/disconnect")
@login_required
@reservation_errors
def disconnect():
    lock_schedules(current_user.id)
    account = db.session.get(DiscordAccount, current_user.id)
    if account and inspect(db.session.connection()).has_table("discord_rooms") and DiscordRoom.query.filter(
        DiscordRoom.state.in_(("provisioning", "ready")),
        (DiscordRoom.student_discord_id == account.discord_id) | (DiscordRoom.provider_discord_id == account.discord_id),
    ).first():
        return jsonify(ok=False, message="Ask an administrator to close your voice rooms before unlinking."), 409
    session.pop(oauth.SESSION_KEY, None)
    session.pop(DISCORD_USERNAME_SESSION_KEY, None)
    DiscordAccount.query.filter_by(user_id=current_user.id).delete()
    db.session.commit()
    return jsonify(ok=True, linked=False)
