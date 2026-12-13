import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from flask import g

from Backend import create_app
from Backend.extensions import db
from Backend.database.models import Appointment, RoleApplication, User, utcnow


class JaasMeetingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.private_pem = cls.private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("ascii")
        cls.public_key = cls.private_key.public_key()

    def setUp(self):
        self.app = create_app(dict(
            TESTING=True,
            WTF_CSRF_ENABLED=False,
            SQLALCHEMY_DATABASE_URI="sqlite://",
            JAAS_APP_ID="vpaas-magic-cookie-testapp",
            JAAS_API_KEY_ID="test-key-id",
            JAAS_PRIVATE_KEY=self.private_pem,
        ))
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()

        self.provider = User(
            display_name="Assigned Provider", email="provider@example.test", password_hash="test",
            roles_json='["mentor"]',
        )
        self.student = User(
            display_name="Assigned Student", email="student@example.test", password_hash="test",
            roles_json='["student"]',
        )
        self.unrelated = User(
            display_name="Other Student", email="other@example.test", password_hash="test",
            roles_json='["student"]',
        )
        db.session.add_all([self.provider, self.student, self.unrelated])
        db.session.flush()
        self.appointment = Appointment(
            provider_id=self.provider.id,
            student_id=self.student.id,
            role="mentor",
            topic="Test session",
            start_time=utcnow() - timedelta(minutes=1),
            duration_minutes=60,
            status="accepted",
            meeting_room="l2-test-room",
        )
        db.session.add(self.appointment)
        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def _login_as(self, user):
        # setUp holds one app context across requests, so clear Flask-Login's cached identity.
        g.pop("_login_user", None)
        with self.client.session_transaction() as session:
            session["_user_id"] = str(user.id)
            session["_fresh"] = True

    def _meeting_token(self, user):
        self._login_as(user)
        response = self.client.get(f"/sessions/{self.appointment.id}/meeting")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        match = re.search(r"const participantToken = (\".*?\");", html)
        self.assertIsNotNone(match)
        return json.loads(match.group(1))

    def _decode(self, token):
        claims = jwt.decode(
            token,
            self.public_key,
            algorithms=["RS256"],
            audience="jitsi",
            issuer="chat",
        )
        return claims, jwt.get_unverified_header(token)

    def test_assigned_provider_receives_moderator_token_for_exact_room(self):
        generated_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.appointment.start_time = generated_at.replace(tzinfo=None)
        db.session.commit()
        with patch("Backend.routes.routes.utcnow", return_value=self.appointment.start_time):
            token = self._meeting_token(self.provider)
        # The fixture uses a fixed clock, so check the signed timestamps explicitly.
        claims = jwt.decode(
            token, self.public_key, algorithms=["RS256"], audience="jitsi", issuer="chat",
            options={"verify_exp": False, "verify_nbf": False},
        )
        timestamp = int(generated_at.timestamp())
        self.assertEqual(claims["nbf"], timestamp - 10)
        self.assertEqual(claims["exp"], timestamp + 600)
        self.assertEqual(claims["context"]["features"], {
            "recording": "false",
            "livestreaming": "false",
            "transcription": "false",
            "outbound-call": "false",
        })
        header = jwt.get_unverified_header(token)
        self.assertEqual(header["alg"], "RS256")
        self.assertEqual(header["typ"], "JWT")
        self.assertEqual(header["kid"], "vpaas-magic-cookie-testapp/test-key-id")
        self.assertEqual(claims["sub"], "vpaas-magic-cookie-testapp")
        self.assertEqual(claims["room"], "l2-test-room")
        self.assertFalse(claims["context"]["room"]["regex"])
        self.assertEqual(claims["context"]["user"]["id"], str(self.provider.id))
        self.assertEqual(claims["context"]["user"]["name"], self.provider.display_name)
        self.assertEqual(claims["context"]["user"]["moderator"], "true")

    def test_assigned_student_receives_non_moderator_token(self):
        token = self._meeting_token(self.student)
        claims, _ = self._decode(token)
        self.assertEqual(claims["context"]["user"]["moderator"], "false")
        self.assertEqual(claims["room"], self.appointment.meeting_room)

    def test_token_bearing_meeting_page_is_private_and_not_cached(self):
        self._login_as(self.student)
        response = self.client.get(f"/sessions/{self.appointment.id}/meeting")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_store)
        self.assertTrue(response.cache_control.private)
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")

    def test_assigned_coach_can_join_as_moderator(self):
        self.provider.roles = ["coach"]
        self.appointment.role = "coach"
        self.appointment.status = "scheduled"
        db.session.commit()
        token = self._meeting_token(self.provider)
        claims, _ = self._decode(token)
        self.assertEqual(claims["context"]["user"]["moderator"], "true")
        self.assertEqual(claims["context"]["user"]["id"], str(self.provider.id))
        self.assertEqual(self.client.get(f"/api/sessions/{self.appointment.id}/join").status_code, 200)

    def test_unrelated_student_and_providers_are_rejected(self):
        for role in ("student", "mentor", "coach"):
            with self.subTest(role=role):
                self.unrelated.roles = [role]
                db.session.commit()
                self._login_as(self.unrelated)
                self.assert_meeting_denied(404)

    def test_pending_booking_is_rejected(self):
        self.appointment.status = "pending"
        db.session.commit()
        self._login_as(self.student)
        self.assertEqual(self.client.get(f"/api/sessions/{self.appointment.id}/join").status_code, 403)
        self.assertEqual(self.client.get(f"/sessions/{self.appointment.id}/meeting").status_code, 403)

    def test_join_window_includes_opening_and_excludes_scheduled_end(self):
        for participant in (self.student, self.provider):
            self._login_as(participant)
            start = self.appointment.start_time
            opens_at = start - timedelta(minutes=10)
            ends_at = start + timedelta(minutes=self.appointment.duration_minutes)
            with patch("Backend.routes.routes.utcnow", return_value=opens_at - timedelta(seconds=1)):
                self.assert_meeting_denied(403, "You can join up to 10 minutes before the scheduled start.")
            for at in (opens_at, ends_at - timedelta(seconds=1)):
                with self.subTest(at=at), patch("Backend.routes.routes.utcnow", return_value=at):
                    self.assertEqual(self.client.get(f"/api/sessions/{self.appointment.id}/join").status_code, 200)
                    token = self._meeting_token(participant)
                    claims = jwt.decode(token, self.public_key, algorithms=["RS256"], audience="jitsi",
                                        issuer="chat", options={"verify_exp": False, "verify_nbf": False})
                    expected_expiry = min(at + timedelta(minutes=10), ends_at).replace(tzinfo=timezone.utc)
                    self.assertEqual(claims["exp"], int(expected_expiry.timestamp()))
            for at in (ends_at, ends_at + timedelta(seconds=1)):
                with self.subTest(at=at), patch("Backend.routes.routes.utcnow", return_value=at):
                    self.assert_meeting_denied(403, "The scheduled meeting has ended.")

    def test_token_endpoint_denies_request_that_crosses_end_before_signing(self):
        self._login_as(self.student)
        end = self.appointment.start_time + timedelta(minutes=self.appointment.duration_minutes)
        with patch("Backend.routes.routes.utcnow", side_effect=[end - timedelta(seconds=1), end]), patch("Backend.routes.routes.jwt.encode") as sign:
            response = self.client.get(f"/sessions/{self.appointment.id}/meeting")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["message"], "The scheduled meeting has ended.")
        self.assertNotIn(b"participantToken", response.data)
        sign.assert_not_called()

    def test_token_endpoint_discards_token_if_signing_crosses_end(self):
        self._login_as(self.student)
        end = self.appointment.start_time + timedelta(minutes=self.appointment.duration_minutes)
        before = end - timedelta(seconds=1)
        with (
            patch("Backend.routes.routes.utcnow", side_effect=[before, before, end]),
            patch("Backend.routes.routes.jwt.encode", return_value="fixture-token") as sign,
        ):
            response = self.client.get(f"/sessions/{self.appointment.id}/meeting")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["message"], "The scheduled meeting has ended.")
        self.assertNotIn(b"fixture-token", response.data)
        sign.assert_called_once()

    def test_token_endpoint_rechecks_state_after_join_url_was_returned(self):
        for participant in (self.student, self.provider):
            self._login_as(participant)
            for status in ("cancelled", "completed", "rejected"):
                with self.subTest(participant=participant.id, status=status):
                    self.appointment.status = "accepted"
                    db.session.commit()
                    join = self.client.get(f"/api/sessions/{self.appointment.id}/join")
                    self.assertEqual(join.status_code, 200)
                    self.appointment.status = status
                    db.session.commit()
                    self.assert_meeting_denied(403)
                    self.assertEqual(self.client.get(join.get_json()["url"]).status_code, 403)

    def test_unresolved_dispute_blocks_both_participants(self):
        self.appointment.attendance_disputed_at = utcnow()
        db.session.commit()
        for participant in (self.student, self.provider):
            with self.subTest(participant=participant.id):
                self._login_as(participant)
                self.assert_meeting_denied(403, "Video meeting access is paused while attendance is under review.")
        self.appointment.attendance_resolved_at = utcnow()
        db.session.commit()
        self._meeting_token(self.student)

    def test_join_endpoint_returns_learn2play_meeting_page(self):
        for participant in (self.student, self.provider):
            with self.subTest(participant=participant.id):
                self._login_as(participant)
                response = self.client.get(f"/api/sessions/{self.appointment.id}/join")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["url"], f"/sessions/{self.appointment.id}/meeting")
                claims, _ = self._decode(self._meeting_token(participant))
                self.assertEqual(claims["context"]["user"]["id"], str(participant.id))

    def assert_meeting_denied(self, status, message=None):
        paths = (f"/api/sessions/{self.appointment.id}/join",
                 f"/sessions/{self.appointment.id}/meeting")
        with patch("Backend.routes.routes.create_jaas_participant_token") as signer:
            for path in paths:
                response = self.client.get(path)
                self.assertEqual(response.status_code, status)
                self.assertNotIn("url", response.get_json())
                if message:
                    self.assertEqual(response.get_json()["message"], message)
            signer.assert_not_called()

    def test_pending_and_rejected_assigned_providers_cannot_join(self):
        self.provider.roles = ["student"]
        application = RoleApplication(
            user_id=self.provider.id, role="mentor", status="pending",
            bio="Application for the academic teaching track.",
        )
        db.session.add(application)
        for status in ("pending", "rejected"):
            with self.subTest(status=status):
                application.status = status
                db.session.commit()
                self._login_as(self.provider)
                self.assert_meeting_denied(403)

    def test_assigned_provider_loses_access_when_approval_changes(self):
        self._meeting_token(self.provider)
        for roles in (["student"], ["student", "coach"]):
            with self.subTest(roles=roles):
                self.provider.roles = roles
                db.session.commit()
                self._login_as(self.provider)
                self.assert_meeting_denied(403, "You are not approved for this booking role.")
                self._login_as(self.student)
                self.assert_meeting_denied(403, "The assigned educator is unavailable for this video meeting.")

    def test_inactive_assigned_provider_cannot_join(self):
        self.provider.is_active = False
        db.session.commit()
        self._login_as(self.provider)
        with patch("Backend.routes.routes.create_jaas_participant_token") as signer:
            api = self.client.get(f"/api/sessions/{self.appointment.id}/join",
                                  headers={"Accept": "application/json"})
            page = self.client.get(f"/sessions/{self.appointment.id}/meeting")
            for response in (api, page):
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.headers["Location"].startswith("/auth?"))
            signer.assert_not_called()

    def test_payment_or_room_required_for_both_entry_points(self):
        self._login_as(self.provider)
        self.appointment.payment_required = True
        db.session.commit()
        self.assert_meeting_denied(403)
        self.appointment.payment_required = False
        self.appointment.meeting_room = None
        db.session.commit()
        self.assert_meeting_denied(403)

    def test_invalid_schedule_denies_both_entry_points(self):
        self.appointment.duration_minutes = 0
        db.session.commit()
        for participant in (self.student, self.provider):
            self._login_as(participant)
            self.assert_meeting_denied(403, "The video meeting schedule is unavailable.")
        from Backend.routes.routes import jaas_join_window
        self.appointment.start_time = None
        self.assertIsNone(jaas_join_window(self.appointment))

    def test_state_change_after_first_token_check_prevents_signing(self):
        from Backend.routes.routes import jaas_join_problem

        def cancel_after_check(appointment, now):
            problem = jaas_join_problem(appointment, now)
            if problem is None:
                appointment.status = "cancelled"
                db.session.commit()
            return problem

        for participant in (self.student, self.provider):
            self.appointment.status = "accepted"
            db.session.commit()
            self._login_as(participant)
            with patch("Backend.routes.routes.jaas_join_problem", side_effect=cancel_after_check), patch("Backend.routes.routes.jwt.encode") as sign:
                response = self.client.get(f"/sessions/{self.appointment.id}/meeting")
            self.assertEqual(response.status_code, 403)
            self.assertNotIn(b"participantToken", response.data)
            sign.assert_not_called()

    def test_signing_failure_does_not_expose_details(self):
        self._login_as(self.student)
        with patch("Backend.routes.routes.jwt.encode", side_effect=ValueError("synthetic signing detail")):
            response = self.client.get(f"/sessions/{self.appointment.id}/meeting")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"synthetic signing detail", response.data)
        self.assertNotIn(b"participantToken", response.data)

    def test_sessions_list_reports_server_video_availability(self):
        self._login_as(self.student)
        with patch("Backend.routes.routes.utcnow", return_value=self.appointment.start_time - timedelta(minutes=11)):
            early = self.client.get("/api/bookings").get_json()["bookings"][0]["jaas_join"]
        self.assertFalse(early["available"])
        self.assertIn("10 minutes", early["message"])
        with patch("Backend.routes.routes.utcnow", return_value=self.appointment.start_time):
            open_now = self.client.get("/api/bookings").get_json()["bookings"][0]["jaas_join"]
        self.assertEqual(open_now, {"available": True, "message": None})

    def test_missing_jaas_configuration_fails_safely(self):
        self.app.config["JAAS_PRIVATE_KEY"] = ""
        self._login_as(self.student)
        response = self.client.get(f"/sessions/{self.appointment.id}/meeting")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.get_json()["message"],
            "Video meetings are temporarily unavailable. Please contact support.",
        )
        self.assertNotIn(self.private_pem, response.get_data(as_text=True))

    def test_unavailable_jaas_configuration_is_consistent_across_entry_points(self):
        message = "Video meetings are temporarily unavailable. Please contact support."
        for setting, value in (
            ("JAAS_APP_ID", ""),
            ("JAAS_API_KEY_ID", ""),
            ("JAAS_PRIVATE_KEY", " "),
            ("JAAS_API_KEY_ID", "different-app/key"),
        ):
            for participant in (self.student, self.provider):
                with self.subTest(setting=setting, value=value, participant=participant.id):
                    self._login_as(participant)
                    with patch.dict(self.app.config, {setting: value}), patch("Backend.routes.routes.jwt.encode") as sign:
                        booking = self.client.get("/api/bookings").get_json()["bookings"][0]
                        self.assertEqual(booking["jaas_join"], {"available": False, "message": message})
                        join = self.client.get(f"/api/sessions/{self.appointment.id}/join")
                        self.assertEqual(join.status_code, 503)
                        self.assertEqual(join.get_json()["message"], message)
                        self.assertNotIn("url", join.get_json())
                        self.assert_meeting_denied(503, message)
                        sign.assert_not_called()

    def test_complete_key_id_is_not_prefixed_twice(self):
        self.app.config["JAAS_API_KEY_ID"] = "vpaas-magic-cookie-testapp/existing-key-id"
        claims, header = self._decode(self._meeting_token(self.provider))
        self.assertEqual(header["kid"], "vpaas-magic-cookie-testapp/existing-key-id")
        self.assertEqual(claims["context"]["user"]["moderator"], "true")


if __name__ == "__main__":
    unittest.main()
