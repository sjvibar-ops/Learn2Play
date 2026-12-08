"""Optional Discord linking. Learn2Play remains the sign-in authority."""

import time

from flask import Blueprint, abort, current_app, jsonify, redirect, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

if __package__:
    from . import discord_oauth as oauth
    from .extensions import db
    from .models import DiscordAccount, DiscordRoom, User
    from .scheduling import lock_schedules, reservation_errors
else:
    import discord_oauth as oauth
    from extensions import db
    from models import DiscordAccount, DiscordRoom, User
    from scheduling import lock_schedules, reservation_errors

discord = Blueprint("discord_accounts", __name__, url_prefix="/api/me/discord")


@discord.before_request
def require_enabled():
    if not current_app.config["DISCORD_LINKING_ENABLED"]:
        abort(404)
    if current_user.is_authenticated and not inspect(db.engine).has_table("discord_accounts"):
        return jsonify(ok=False, message="Discord account storage is unavailable."), 503


@discord.after_request
def protect_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@discord.post("/connect")
@login_required
def connect():
    try:
        settings = oauth.get_oauth_settings(current_app.config)
    except oauth.DiscordConfigurationError:
        return jsonify(ok=False, message="Discord linking is unavailable."), 503
    state, session[oauth.SESSION_KEY] = oauth.new_state_record(current_user.id)
    return redirect(oauth.build_authorize_url(settings, state), code=303)


@discord.get("/callback")
@login_required
def callback():
    record=session.pop(oauth.SESSION_KEY,None);states=request.args.getlist("state");errors=request.args.getlist("error");codes=request.args.getlist("code")
    valid=isinstance(record,dict) and record.get("user_id")==current_user.id and type(record.get("expires_at")) is int and record["expires_at"]>int(time.time()) and len(states)==1 and oauth.state_matches(record.get("state"),states[0]) and len(errors)<=1
    if not valid:return redirect(url_for("main.settings",discord_link="failed",_anchor="roles"))
    if errors:return redirect(url_for("main.settings",discord_link="cancelled" if errors[0]=="access_denied" else "failed",_anchor="roles"))
    if len(codes)!=1 or not isinstance(codes[0],str) or not 0<len(codes[0])<=oauth.MAX_CODE_LENGTH:return redirect(url_for("main.settings",discord_link="failed",_anchor="roles"))
    uid=current_user.id;db.session.rollback()
    try:cfg=oauth.get_oauth_settings(current_app.config);identity=oauth.fetch_identity(cfg,codes[0]);did=oauth.validate_identity(identity)
    except (oauth.DiscordConfigurationError,oauth.DiscordOAuthError):return redirect(url_for("main.settings",discord_link="unavailable",_anchor="roles"))
    user=db.session.get(User,uid,populate_existing=True,with_for_update=True)
    if user is None or not user.is_active:return redirect(url_for("main.settings",discord_link="failed",_anchor="roles"))
    account=db.session.get(DiscordAccount,uid)
    if account is not None:
        if account.discord_id!=did:return redirect(url_for("main.settings",discord_link="conflict",_anchor="roles"))
    else:
        db.session.add(DiscordAccount(user_id=uid,discord_id=did))
        try:db.session.commit()
        except IntegrityError:db.session.rollback();return redirect(url_for("main.settings",discord_link="conflict",_anchor="roles"))
    return redirect(url_for("main.settings",discord_link="linked",_anchor="roles"))

@discord.get("")
@login_required
def status():
    return jsonify(ok=True, linked=db.session.get(DiscordAccount, current_user.id) is not None)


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
    except oauth.DiscordConfigurationError:
        return jsonify(ok=True, status="BOT_CONFIG_ERROR", is_member=None)
    return jsonify(ok=True, **oauth.check_guild_membership(settings, discord_id))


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
    DiscordAccount.query.filter_by(user_id=current_user.id).delete()
    db.session.commit()
    return jsonify(ok=True, linked=False)
