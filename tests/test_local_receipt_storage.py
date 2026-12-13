import io
from datetime import timedelta
from decimal import Decimal

import pytest

from Backend import create_app
from Backend.extensions import db
from Backend.database.models import Appointment, Payment, User, utcnow
from Backend.finance.payments import LocalPrivateReceiptStorage, new_payment


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c020000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"
)


@pytest.fixture
def local_receipt_app(tmp_path):
    receipt_root = tmp_path / "private-receipts"
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_ENGINE_OPTIONS": {},
        "PAYMENT_DEMO": True,
        "PAYMENT_LEDGER_APPROVAL_ENABLED": False,
        "PAYMENT_RECEIPTS_LOCAL_ENABLED": True,
        "PAYMENT_RECEIPTS_LOCAL_DIR": str(receipt_root),
    })
    with app.app_context():
        db.create_all()
        student = User(display_name="Synthetic Student", email="student@local.test", password_hash="test")
        other = User(display_name="Synthetic Other", email="other@local.test", password_hash="test")
        admin = User(display_name="Synthetic Admin", email="admin@local.test", password_hash="test", is_admin=True)
        provider = User(display_name="Synthetic Teacher", email="teacher@local.test", password_hash="test", roles_json='["mentor"]')
        db.session.add_all((student, other, admin, provider))
        db.session.flush()
        booking = Appointment(
            provider_id=provider.id,
            student_id=student.id,
            topic="Synthetic lesson",
            start_time=utcnow() + timedelta(days=1),
            status="accepted",
            price=Decimal("100.00"),
            payment_required=True,
        )
        db.session.add(booking)
        db.session.flush()
        payment = new_payment(booking)
        db.session.add(payment)
        db.session.commit()
        ids = {"student": student.id, "other": other.id, "admin": admin.id,
               "booking": booking.id, "payment": payment.id}
    yield app, ids, receipt_root
    with app.app_context():
        db.session.remove()
        db.drop_all()


def login(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def upload(client, booking_id, content=PNG, name="proof.png"):
    return client.post(
        f"/api/payments/bookings/{booking_id}/submit",
        data={"transaction_reference": "LOCAL-TX-1234", "method": "GCash",
              "receipt": (io.BytesIO(content), name)},
    )


def test_local_upload_remains_pending_and_admin_can_view_private_receipt(local_receipt_app):
    app, ids, receipt_root = local_receipt_app
    student_client = app.test_client()
    login(student_client, ids["student"])
    response = upload(student_client, ids["booking"])
    assert response.status_code == 200, response.get_data(as_text=True)
    assert "not yet verified" in response.json["message"]

    with app.app_context():
        payment = db.session.get(Payment, ids["payment"])
        assert payment.status == "SUBMITTED"
        assert payment.receipt_path
        stored_path = receipt_root / payment.receipt_path
        assert stored_path.is_file()
        assert stored_path.read_bytes() == PNG

    other_client = app.test_client()
    login(other_client, ids["other"])
    assert other_client.get(f"/payments/{ids['payment']}/receipt").status_code == 404

    admin_client = app.test_client()
    login(admin_client, ids["admin"])
    queue = admin_client.get("/admin/payments?status=SUBMITTED")
    assert queue.status_code == 200
    assert f"/payments/{ids['payment']}/receipt" in queue.get_data(as_text=True)
    receipt = admin_client.get(f"/payments/{ids['payment']}/receipt")
    assert receipt.status_code == 200
    assert receipt.mimetype == "image/png"
    assert receipt.data == PNG

    with app.app_context():
        assert db.session.get(Payment, ids["payment"]).status == "SUBMITTED"


def test_local_receipt_invalid_image_is_rejected_before_storage(local_receipt_app):
    app, ids, receipt_root = local_receipt_app
    client = app.test_client()
    login(client, ids["student"])
    response = upload(client, ids["booking"], b"not an image")
    assert response.status_code == 400
    assert not receipt_root.exists()
    with app.app_context():
        assert db.session.get(Payment, ids["payment"]).status == "PENDING"


def test_local_receipt_storage_failure_returns_unavailable_without_success(local_receipt_app, monkeypatch):
    app, ids, _receipt_root = local_receipt_app
    client = app.test_client()
    login(client, ids["student"])

    def fail_upload(self, key, content, options=None):
        raise OSError("synthetic local storage failure")

    monkeypatch.setattr(LocalPrivateReceiptStorage, "upload", fail_upload)
    response = upload(client, ids["booking"])
    assert response.status_code == 503
    assert "unavailable" in response.get_data(as_text=True).lower()
    with app.app_context():
        payment = db.session.get(Payment, ids["payment"])
        assert payment.status == "PENDING"
        assert payment.receipt_path is None


def test_local_receipt_storage_rejects_path_traversal(tmp_path):
    storage = LocalPrivateReceiptStorage(str(tmp_path / "private-receipts"))
    with pytest.raises(ValueError, match="Invalid local receipt key"):
        storage.download("../../outside.png")
