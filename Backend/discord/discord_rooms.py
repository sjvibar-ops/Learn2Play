"""Private appointment voice channels. Never retry an ambiguous create."""

import secrets
from datetime import timedelta

from flask import Blueprint, abort, current_app, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from Backend.discord import discord_oauth as oauth
from Backend.extensions import db
from Backend.database.models import Appointment, DiscordAccount, DiscordRoom, DiscordRoomEvent, utcnow
from Backend.routes.routes import admin_required, provider_approved_for_role
from Backend.sessions.scheduling import lock_schedules, reservation_errors


rooms = Blueprint("discord_rooms", __name__, url_prefix="/api")


@rooms.before_request
def require_config():
    if not current_app.config["DISCORD_SESSIONS_ENABLED"]:
        abort(404)
    if current_user.is_authenticated and not inspect(db.engine).has_table("discord_rooms"):
        return failure("Discord room storage requires a database upgrade.", 503)
    return None


@rooms.after_request
def prevent_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def failure(message, status, retry_after=None):
    response = jsonify(ok=False, message=message)
    if retry_after is not None:
        response.headers["Retry-After"] = str(int(retry_after) + 1)
    return response, status


def eligible(appointment):
    return (
        appointment.status in ("accepted", "scheduled")
        and appointment.start_time + timedelta(minutes=appointment.duration_minutes or 60) > utcnow()
        and provider_approved_for_role(appointment.provider, appointment.role)
        and appointment.student.is_active
        and not appointment.attendance_disputed
        and appointment.payment_satisfied
        and (not appointment.payment_required or not current_app.config["PAYMENT_DEMO"])
    )


def room_identity(room):
    return room.state, room.guild_id, room.channel_id, room.marker, room.student_discord_id, room.provider_discord_id


def deliver_ready_room(booking_id, actor_id, settings, room):
    snapshot = room_identity(room)
    _, guild_id, channel_id, marker, student_id, provider_id = snapshot
    # Do not hold database locks while waiting for Discord.
    db.session.rollback()
    if not oauth._is_snowflake(channel_id):
        return failure("This room needs administrator review.", 409)
    for identity in (student_id, provider_id):
        membership = oauth.check_guild_membership(settings, identity)
        if membership["is_member"] is not True:
            oauth.log_discord_diagnostic(
                current_app.logger,
                stage="guild_membership",
                outcome="failed",
                error_code=str(membership.get("status") or "not_verified").lower(),
                retry_after=membership.get("retry_after"),
            )
            return failure("Both participants must be confirmed members of the Discord server.", 409,
                           membership.get("retry_after"))
    try:
        result = oauth._bot_api_request("GET", oauth.DISCORD_CHANNEL_URL.format(channel_id=channel_id),
                                        settings["bot_token"])
    except oauth.DiscordOAuthError as exc:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="room_provisioning",
            outcome="failed",
            error_code="channel_verify_network_error",
            exc=exc,
        )
        return failure("Discord could not verify this channel. Try again.", 503)
    payload = result["payload"] or {}
    if result["status"] == 429 or result["status"] >= 500:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="room_provisioning",
            outcome="failed",
            error_code="channel_verify_rate_limited" if result["status"] == 429 else "channel_verify_server_error",
            http_status=result["status"],
            retry_after=result.get("retry_after"),
        )
        return failure("Discord could not verify this channel. Try again.", 503, result.get("retry_after"))
    expected = oauth.build_private_voice_overwrites(guild_id, student_id, provider_id)
    if (result["status"] != 200 or payload.get("id") != channel_id or payload.get("name") != marker
            or not oauth._channel_matches(payload, guild_id, expected)):
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="room_provisioning",
            outcome="failed",
            error_code="channel_provenance_mismatch",
            http_status=result["status"],
        )
        return failure("This room needs administrator review.", 409)

    appointment = db.session.get(Appointment, booking_id)
    current_room = db.session.get(DiscordRoom, booking_id)
    if (appointment is None or actor_id not in (appointment.student_id, appointment.provider_id)
            or not eligible(appointment) or current_room is None or room_identity(current_room) != snapshot):
        return failure("The appointment or room changed. Refresh My Sessions and try again.", 409)
    links = [db.session.get(DiscordAccount, user_id)
             for user_id in (appointment.student_id, appointment.provider_id)]
    if tuple(link.discord_id if link else None for link in links) != (student_id, provider_id):
        return failure("The linked Discord accounts changed. This room needs administrator review.", 409)
    return jsonify(ok=True, url=f"https://discord.com/channels/{guild_id}/{channel_id}")


def audit(room, actor_id, action):
    db.session.add(DiscordRoomEvent(appointment_id=room.appointment_id, actor_id=actor_id, action=action))


@rooms.post("/sessions/<int:booking_id>/discord-channel")
@login_required
@reservation_errors
def provision(booking_id):
    actor_id = current_user.id
    appointment = db.session.get(Appointment, booking_id)
    if appointment is None or actor_id not in (appointment.student_id, appointment.provider_id):
        abort(404)
    lock_schedules(appointment.student_id, appointment.provider_id)
    appointment = db.session.get(Appointment, booking_id, populate_existing=True, with_for_update=True)
    if not eligible(appointment):
        return failure("This appointment is not eligible for a Discord voice room.", 403)
    student = db.session.get(DiscordAccount, appointment.student_id)
    provider = db.session.get(DiscordAccount, appointment.provider_id)
    if student is None or provider is None:
        return failure("Both participants must link Discord first.", 409)
    try:
        settings = oauth.get_bot_settings(current_app.config)
        identities = (student.discord_id, provider.discord_id)
        oauth.build_private_voice_overwrites(settings["guild_id"], *identities)
    except (oauth.DiscordConfigurationError, oauth.DiscordChannelValidationError) as exc:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="room_provisioning",
            outcome="failed",
            error_code=getattr(exc, "error_code", "room_configuration_invalid"),
            exc=exc,
        )
        return failure("Discord room configuration is unavailable.", 503)

    room = db.session.get(DiscordRoom, booking_id, populate_existing=True, with_for_update=True)
    if room and (room.guild_id != settings["guild_id"]
                 or identities != (room.student_discord_id, room.provider_discord_id)):
        return failure("This room needs administrator review.", 409)
    if room and room.state == "ready":
        return deliver_ready_room(booking_id, actor_id, settings, room)
    if room and room.state != "failed":
        return failure("An existing room request needs administrator review.", 409)
    marker = "learn2play-" + secrets.token_hex(16)
    if room:
        claimed = DiscordRoom.query.filter_by(appointment_id=booking_id, state="failed").update(
            {"state": "provisioning", "marker": marker}, synchronize_session=False)
        if not claimed:
            return failure("A room request is already in progress.", 409)
    else:
        db.session.add(DiscordRoom(appointment_id=booking_id, guild_id=settings["guild_id"],
                                   student_discord_id=identities[0], provider_discord_id=identities[1],
                                   marker=marker, state="provisioning"))
        try:
            db.session.flush()
        except IntegrityError:
            return failure("A room request is already in progress.", 409)
    db.session.commit()

    for identity in identities:
        membership = oauth.check_guild_membership(settings, identity)
        if membership["is_member"] is not True:
            DiscordRoom.query.filter_by(appointment_id=booking_id, marker=marker, state="provisioning").update(
                {"state": "failed"}, synchronize_session=False)
            db.session.commit()
            oauth.log_discord_diagnostic(
                current_app.logger,
                stage="guild_membership",
                outcome="failed",
                error_code=str(membership.get("status") or "not_verified").lower(),
                retry_after=membership.get("retry_after"),
            )
            return failure("Both participants must be confirmed members of the Discord server.", 409,
                           membership.get("retry_after"))
    result = oauth.create_private_voice_channel(settings, marker, *identities)
    room = db.session.get(DiscordRoom, booking_id, populate_existing=True, with_for_update=True)
    if room.marker != marker or room.state != "provisioning":
        return failure("This room is under administrator review.", 409)
    if result["ok"]:
        room.channel_id = result["channel_id"]
        room.state = "ready"
    elif not result["outcome_unknown"]:
        room.state = "failed"
    audit(room, actor_id, room.state)
    db.session.commit()
    if not result["ok"]:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="room_provisioning",
            outcome="failed",
            error_code=str(result.get("status") or "create_failed").lower(),
            retry_after=result.get("retry_after"),
        )
        return failure("Discord could not confirm room creation.", 503, result.get("retry_after"))
    return deliver_ready_room(booking_id, actor_id, settings, room)


@rooms.get("/admin/discord/rooms/<int:booking_id>")
@admin_required
def room_status(booking_id):
    room = db.session.get(DiscordRoom, booking_id)
    if room is None:
        abort(404)
    return jsonify(ok=True, state=room.state, channel_id=room.channel_id, marker=room.marker,
                   events=[{"action": e.action, "actor_id": e.actor_id, "at": e.created_at.isoformat()}
                           for e in DiscordRoomEvent.query.filter_by(appointment_id=booking_id)
                           .order_by(DiscordRoomEvent.id)])


@rooms.post("/admin/discord/rooms/<int:booking_id>/<action>")
@admin_required
@reservation_errors
def manage_room(booking_id, action):
    if action not in ("recover", "cleanup"):
        abort(404)
    lock_schedules()
    room = db.session.get(DiscordRoom, booking_id, populate_existing=True, with_for_update=True)
    if room is None:
        abort(404)
    if action == "cleanup" and room.state == "removed":
        return jsonify(ok=True, state=room.state)
    data = request.get_json(silent=True)
    channel_id = data.get("channel_id") if action == "recover" and isinstance(data, dict) else room.channel_id
    if room.state != ("provisioning" if action == "recover" else "ready") or not oauth._is_snowflake(channel_id):
        return failure("This room cannot be managed in its current state.", 409)
    try:
        settings = oauth.get_bot_settings(current_app.config)
        if settings["guild_id"] != room.guild_id:
            return failure("The configured Discord server differs from the room record.", 409)
        result = oauth._bot_api_request("GET", oauth.DISCORD_CHANNEL_URL.format(channel_id=channel_id),
                                        settings["bot_token"])
    except (oauth.DiscordOAuthError, oauth.DiscordConfigurationError) as exc:
        oauth.log_discord_diagnostic(
            current_app.logger,
            stage="room_provisioning",
            outcome="failed",
            error_code=getattr(exc, "error_code", f"room_{action}_unavailable"),
            exc=exc,
        )
        return failure("Discord could not verify this channel.", 503)
    payload = result["payload"] or {}
    if action == "cleanup" and result["status"] == 404 and payload.get("code") == 10003:
        room.state = "removed"
    else:
        expected = oauth.build_private_voice_overwrites(room.guild_id, room.student_discord_id,
                                                       room.provider_discord_id)
        if (result["status"] != 200 or payload.get("id") != channel_id or payload.get("name") != room.marker
                or not oauth._channel_matches(payload, room.guild_id, expected)):
            return failure("Discord could not prove that this is the Learn2Play room.", 409,
                           result.get("retry_after"))
        if action == "recover":
            room.channel_id = channel_id
            room.state = "ready"
        else:
            deleted = oauth.delete_voice_channel(settings, channel_id)
            if not deleted["ok"]:
                oauth.log_discord_diagnostic(
                    current_app.logger,
                    stage="room_provisioning",
                    outcome="failed",
                    error_code=str(deleted.get("status") or "cleanup_failed").lower(),
                    retry_after=deleted.get("retry_after"),
                )
                return failure("Discord did not confirm room cleanup.", 503, deleted.get("retry_after"))
            room.state = "removed"
    audit(room, current_user.id, "recovered" if action == "recover" else "removed")
    db.session.commit()
    return jsonify(ok=True, state=room.state)
