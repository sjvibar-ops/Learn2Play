"""Comprehensive mocked tests for Payment QR retrieval, diagnostics, and receipt flows."""

from datetime import timedelta
from decimal import Decimal
import io
import logging
from unittest.mock import MagicMock, patch

from PIL import Image
import pytest

from Backend import create_app
from Backend.database.models import Appointment, User, utcnow
from Backend.extensions import db
from Backend.finance import payments as payments_mod


def _make_image(fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(10, 20, 30)).save(buf, format=fmt)
    return buf.getvalue()


PNG_BYTES = _make_image("PNG")
JPEG_BYTES = _make_image("JPEG")
SERVICE_KEY = "super-secret-supabase-service-role-key-do-not-log"


@pytest.fixture
def payment_env(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://fixture.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", SERVICE_KEY)
    app = create_app(
        {
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {},
            "PAYMENT_DEMO": True,
            "PAYMENT_QR_BUCKET": "payment-qr",
            "PAYMENT_QR_OBJECT": "staging-qr.png",
            "PAYMENT_RECEIPTS_BUCKET": "payment-receipts",
            "PAYMENT_LEDGER_APPROVAL_ENABLED": False,
        }
    )
    with app.app_context():
        db.create_all()
        student = User(id=1, display_name="Student", email="s@test.local", password_hash="x")
        other = User(id=2, display_name="Other", email="o@test.local", password_hash="x")
        provider = User(
            id=3,
            display_name="Mentor",
            email="m@test.local",
            password_hash="x",
            roles_json='["mentor"]',
            teaching_rate=Decimal("250.00"),
        )
        admin = User(id=4, display_name="Admin", email="a@test.local", password_hash="x", is_admin=True)
        db.session.add_all([student, other, provider, admin])
        db.session.flush()
        booking = Appointment(
            id=1,
            provider_id=provider.id,
            student_id=student.id,
            topic="Algorithms",
            start_time=utcnow() + timedelta(days=2),
            status="accepted",
            price=Decimal("250.00"),
            payment_required=True,
        )
        db.session.add(booking)
        db.session.flush()
        payment = payments_mod.new_payment(booking)
        db.session.add(payment)
        db.session.commit()
        payment_id = payment.id
    return app, payment_id


def _client(app, user_id):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
        sess["_fresh"] = True
    return client


def test_qr_diagnostics_demo_missing_invalid_bucket_and_filename(payment_env, caplog):
    app, _ = payment_env
    caplog.set_level(logging.INFO)
    client = _client(app, 1)

    cases = [
        ({"PAYMENT_DEMO": True}, "demo_mode_enabled"),
        ({"PAYMENT_DEMO": False, "PAYMENT_QR_BUCKET": ""}, "missing_qr_configuration"),
        ({"PAYMENT_DEMO": False, "PAYMENT_QR_BUCKET": "payment-qr", "PAYMENT_QR_OBJECT": ""}, "missing_qr_configuration"),
        ({"PAYMENT_DEMO": False, "PAYMENT_QR_BUCKET": "payment-receipts", "PAYMENT_QR_OBJECT": "qr.png"}, "invalid_bucket_configuration"),
        ({"PAYMENT_DEMO": False, "PAYMENT_QR_BUCKET": "bad/bucket", "PAYMENT_QR_OBJECT": "qr.png"}, "invalid_bucket_configuration"),
        ({"PAYMENT_DEMO": False, "PAYMENT_QR_BUCKET": "payment-qr", "PAYMENT_QR_OBJECT": "../secret.png"}, "invalid_qr_filename"),
        ({"PAYMENT_DEMO": False, "PAYMENT_QR_BUCKET": "payment-qr", "PAYMENT_QR_OBJECT": "qr.gif"}, "invalid_qr_filename"),
    ]
    with patch("Backend.finance.payments.create_client") as mock_client:
        for cfg, expected_cat in cases:
            caplog.clear()
            app.config.update(cfg)
            resp = client.get("/payments/bookings/1/qr")
            assert resp.status_code == 404
            assert f"category={expected_cat}" in caplog.text
        mock_client.assert_not_called()


def test_qr_private_storage_success_and_error_diagnostics(payment_env, caplog):
    app, _ = payment_env
    caplog.set_level(logging.WARNING)
    app.config.update(PAYMENT_DEMO=False, PAYMENT_QR_BUCKET="payment-qr", PAYMENT_QR_OBJECT="staging-qr.png")
    client = _client(app, 1)

    with patch("Backend.finance.payments.create_client") as mock_client:
        storage = mock_client.return_value.storage

        # 1. Valid private QR image
        storage.get_bucket.return_value = {"public": False}
        storage.from_.return_value.download.return_value = PNG_BYTES
        ok = client.get("/payments/bookings/1/qr")
        assert ok.status_code == 200
        assert ok.mimetype == "image/png"
        assert ok.data == PNG_BYTES

        # 2. Public bucket rejected
        caplog.clear()
        storage.get_bucket.return_value = {"public": True}
        pub = client.get("/payments/bookings/1/qr")
        assert pub.status_code == 503
        assert "category=public_bucket_rejected" in caplog.text

        # 3. Storage auth failure (401)
        caplog.clear()
        auth_err = RuntimeError(f"auth failed with {SERVICE_KEY}")
        auth_err.status_code = 401
        storage.get_bucket.side_effect = auth_err
        auth_resp = client.get("/payments/bookings/1/qr")
        assert auth_resp.status_code == 503
        assert "category=storage_auth_failure" in caplog.text
        assert SERVICE_KEY not in caplog.text + auth_resp.get_data(as_text=True)

        # 4. Storage timeout
        caplog.clear()
        storage.get_bucket.side_effect = None
        storage.get_bucket.return_value = {"public": False}
        storage.from_.return_value.download.side_effect = TimeoutError("timed out")
        to_resp = client.get("/payments/bookings/1/qr")
        assert to_resp.status_code == 503
        assert "category=storage_connectivity_failure" in caplog.text

        # 5. Missing QR object (404)
        caplog.clear()
        missing_err = RuntimeError("not found")
        missing_err.status_code = 404
        storage.from_.return_value.download.side_effect = missing_err
        miss_resp = client.get("/payments/bookings/1/qr")
        assert miss_resp.status_code == 503
        assert "category=missing_qr_object" in caplog.text

        # 6. Invalid QR image bytes
        caplog.clear()
        storage.from_.return_value.download.side_effect = None
        storage.from_.return_value.download.return_value = JPEG_BYTES  # mismatches .png
        bad_img = client.get("/payments/bookings/1/qr")
        assert bad_img.status_code == 503
        assert "category=invalid_image" in caplog.text


def test_receipt_submission_diagnostics_and_ledger_flag_gate(payment_env, caplog):
    app, payment_id = payment_env
    caplog.set_level(logging.INFO)
    student_client = _client(app, 1)
    admin_client = _client(app, 4)

    # Invalid receipt image logs invalid_image
    bad = student_client.post(
        "/api/payments/bookings/1/submit",
        data={
            "method": "GCash",
            "transaction_reference": "TX-INVALID-IMG",
            "receipt": (io.BytesIO(b"corrupt-bytes"), "proof.png"),
        },
    )
    assert bad.status_code == 400
    assert "category=invalid_image" in caplog.text

    # Upload failure logs receipt_upload_failure without leaking secret
    caplog.clear()
    storage = MagicMock()
    storage.upload.side_effect = RuntimeError(f"upload failed {SERVICE_KEY}")
    with patch("Backend.finance.payments.receipts_bucket", return_value=storage):
        up_fail = student_client.post(
            "/api/payments/bookings/1/submit",
            data={
                "method": "GCash",
                "transaction_reference": "TX-FAIL-UPLOAD",
                "receipt": (io.BytesIO(PNG_BYTES), "proof.png"),
            },
        )
    assert up_fail.status_code == 503
    assert "category=receipt_upload_failure" in caplog.text
    assert SERVICE_KEY not in caplog.text

    # Successful submission + duplicate submission rejected + ledger disabled blocks approval
    storage = MagicMock()
    with patch("Backend.finance.payments.receipts_bucket", return_value=storage):
        ok = student_client.post(
            "/api/payments/bookings/1/submit",
            data={
                "method": "GCash",
                "transaction_reference": "TX-VALID-9999",
                "receipt": (io.BytesIO(PNG_BYTES), "proof.png"),
            },
        )
        assert ok.status_code == 200
        dup = student_client.post(
            "/api/payments/bookings/1/submit",
            data={
                "method": "GCash",
                "transaction_reference": "TX-VALID-9999",
                "receipt": (io.BytesIO(PNG_BYTES), "proof.png"),
            },
        )
        assert dup.status_code == 409

    caplog.clear()
    blocked_approval = admin_client.post(
        f"/api/admin/payments/{payment_id}/approve",
        json={"confirmed": True, "expected_revision": 1},
    )
    assert blocked_approval.status_code == 503
    assert "category=payment_ledger_prerequisite_failure" in caplog.text


def test_centralized_qr_workflow_messages_and_educator_permission_boundaries(payment_env):
    app, payment_id = payment_env
    app.config.update(
        PAYMENT_DEMO=False,
        PAYMENT_QR_BUCKET="payment-qr",
        PAYMENT_QR_OBJECT="gcash-learn2play.png",
        PAYMENT_RECEIPTS_BUCKET="payment-receipts",
    )
    # Create a second educator & booking to confirm ONE shared centralized QR serves all educators.
    with app.app_context():
        booking1 = db.session.get(Appointment, 1)
        booking1.status = "pending"
        educator2 = User(
            id=5,
            display_name="Coach Two",
            email="coach2@test.local",
            password_hash="x",
            roles_json='["coach"]',
            coaching_rate=Decimal("400.00"),
        )
        db.session.add(educator2)
        db.session.flush()
        booking2 = Appointment(
            id=2,
            provider_id=educator2.id,
            student_id=1,
            role="coach",
            topic="Valorant Aim",
            start_time=utcnow() + timedelta(days=3),
            status="accepted",
            price=Decimal("400.00"),
            payment_required=True,
        )
        db.session.add(booking2)
        db.session.flush()
        db.session.add(payments_mod.new_payment(booking2))
        db.session.commit()

    student = _client(app, 1)
    educator1 = _client(app, 3)
    admin = _client(app, 4)

    # 1. Pending booking shows exact pending copy and blocks QR & receipt upload
    pending_html = student.get("/payments/bookings/1").get_data(as_text=True)
    assert "Your booking is awaiting educator confirmation. Once accepted, you can proceed with payment through Learn2Play." in pending_html
    assert student.get("/payments/bookings/1/qr").status_code == 404
    assert student.post(
        "/api/payments/bookings/1/submit",
        data={"method": "GCash", "transaction_reference": "TX-EARLY-1", "receipt": (io.BytesIO(PNG_BYTES), "r.png")},
    ).status_code == 409

    # 2. Educator accepts booking -> centralized gcash-learn2play.png QR works for both educators' bookings
    assert educator1.post("/api/bookings/1/accept").status_code == 200
    with patch("Backend.finance.payments.create_client") as mock_client:
        storage = mock_client.return_value.storage
        storage.get_bucket.return_value = {"public": False}
        storage.from_.return_value.download.return_value = PNG_BYTES
        for bid in (1, 2):
            qr = student.get(f"/payments/bookings/{bid}/qr")
            assert qr.status_code == 200 and qr.mimetype == "image/png"
            storage.get_bucket.assert_called_with("payment-qr")
            storage.from_.return_value.download.assert_called_with("gcash-learn2play.png")

    # 3. Student submits receipt -> submitted page shows exact administrator verification copy
    mock_bucket = MagicMock()
    with patch("Backend.finance.payments.receipts_bucket", return_value=mock_bucket):
        assert student.post(
            "/api/payments/bookings/1/submit",
            data={"method": "GCash", "transaction_reference": "TX-GCASH-777", "receipt": (io.BytesIO(PNG_BYTES), "r.png")},
        ).status_code == 200
    submitted_html = student.get("/payments/bookings/1").get_data(as_text=True)
    assert "Your payment receipt has been submitted and is awaiting administrator verification." in submitted_html

    # 4. Educator cannot access receipts, QR, admin payment review, approval/rejection, or admin finance/payouts
    assert educator1.get(f"/payments/{payment_id}/receipt").status_code == 404
    assert educator1.get("/payments/bookings/1/qr").status_code == 404
    assert educator1.get("/payments/bookings/1").status_code == 404
    assert educator1.get("/admin/payments").status_code == 403
    assert educator1.post(f"/api/admin/payments/{payment_id}/approve", json={"confirmed": True, "expected_revision": 1}).status_code == 403
    assert educator1.post(f"/api/admin/payments/{payment_id}/reject", json={"reason": "Educator attempt", "expected_revision": 1}).status_code == 403
    assert educator1.get("/admin/payments/finance").status_code == 403
    assert educator1.post(f"/admin/payments/{payment_id}/finance/payout_recorded", data={}).status_code == 403
    # Educator CAN still view authorized earnings page
    assert educator1.get("/provider/earnings").status_code == 200

    # 5. Admin rejects with reason -> student sees rejection reason & resubmission form
    rej = admin.post(
        f"/api/admin/payments/{payment_id}/reject",
        json={"reason": "Reference number not visible on receipt", "expected_revision": 1},
    )
    assert rej.status_code == 200
    rej_html = student.get("/payments/bookings/1").get_data(as_text=True)
    assert "Reference number not visible on receipt" in rej_html
    assert "Resubmit payment proof" in rej_html


def test_payment_detail_qr_states_staging_copy_and_reconciliation_visibility(payment_env):
    app, payment_id = payment_env
    student = _client(app, 1)

    # 1. Staging detection must NOT infer staging solely from PAYMENT_DEMO=True
    assert payments_mod.is_staging_payment_instructions({
        "APP_ENV": "production",
        "PAYMENT_DEMO": True,
        "PAYMENT_INSTRUCTIONS": "Scan the GCash QR code in your GCash app.",
    }) is False
    assert payments_mod.is_staging_payment_instructions({
        "APP_ENV": "production",
        "PAYMENT_DEMO": False,
        "PAYMENT_INSTRUCTIONS": "Staging only. Do not send money.",
    }) is True
    assert payments_mod.is_staging_payment_instructions({
        "APP_ENV": "staging",
        "PAYMENT_DEMO": False,
        "PAYMENT_INSTRUCTIONS": "Scan the GCash QR code in your GCash app.",
    }) is True

    # 2. Accepted booking with staging instructions: QR state elements present, non-conflicting staging copy,
    #    and NOT_REQUIRED reconciliation card hidden from student view.
    app.config.update(
        APP_ENV="production",
        PAYMENT_DEMO=False,
        PAYMENT_QR_BUCKET="payment-qr",
        PAYMENT_QR_OBJECT="gcash-learn2play.png",
        PAYMENT_INSTRUCTIONS="Staging only. Do not send money.",
    )
    staging_html = student.get("/payments/bookings/1").get_data(as_text=True)
    assert 'id="paymentQrStage" data-qr-state="loading"' in staging_html
    assert 'id="paymentQrLoading"' in staging_html
    assert "Loading payment QR..." in staging_html
    assert 'id="paymentQrImage" hidden' in staging_html
    assert 'id="paymentQrUnavailable" hidden' in staging_html
    assert 'id="paymentQrRetry"' in staging_html
    assert "Staging only. Do not send money." in staging_html
    assert "Informational booking amount:" in staging_html
    assert "Send the exact amount" not in staging_html
    assert "Use the exact amount" not in staging_html
    assert "NOT_REQUIRED" not in staging_html
    assert 'class="payment-reconciliation"' not in staging_html

    # 3. Production instructions preserve normal payment guidance without staging banner
    app.config.update(
        APP_ENV="production",
        PAYMENT_INSTRUCTIONS="Scan the Learn2Play GCash QR code and save your receipt screenshot.",
    )
    prod_html = student.get("/payments/bookings/1").get_data(as_text=True)
    assert "Scan the Learn2Play GCash QR code and save your receipt screenshot." in prod_html
    assert "Use the exact amount of" in prod_html
    assert "Staging / Test Only" not in prod_html
    assert "NOT_REQUIRED" not in prod_html

    # 4. Verified payment displays confirmation banner and hides NOT_REQUIRED reconciliation card
    with app.app_context():
        payment = db.session.get(payments_mod.Payment, payment_id)
        payment.status = "VERIFIED"
        db.session.commit()
    verified_html = student.get("/payments/bookings/1").get_data(as_text=True)
    assert "Payment confirmed" in verified_html
    assert "Open My Sessions to check when you can join" in verified_html
    assert "NOT_REQUIRED" not in verified_html

    # 5. Cancelled booking with NEEDS_REVIEW reconciliation shows human-readable label
    with app.app_context():
        booking = db.session.get(Appointment, 1)
        payment = db.session.get(payments_mod.Payment, payment_id)
        booking.status = "cancelled"
        payment.reconciliation_state = "NEEDS_REVIEW"
        db.session.commit()
    cancelled_html = student.get("/payments/bookings/1").get_data(as_text=True)
    assert 'class="payment-reconciliation"' in cancelled_html
    assert "Booking-end reconciliation: Under review" in cancelled_html
    assert "Booking-end reconciliation: NEEDS_REVIEW" not in cancelled_html
