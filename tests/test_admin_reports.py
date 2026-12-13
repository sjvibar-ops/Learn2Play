import pytest

from Backend.extensions import db
from Backend.database.models import Report


@pytest.fixture
def report_case():
    from test_payments import PaymentTests

    fixture = PaymentTests(methodName="runTest")
    fixture.setUp()
    try:
        report = Report(reporter_id=fixture.student.id, reported_id=fixture.provider.id,
                        appointment_id=fixture.booking.id, reason="Synthetic report")
        db.session.add(report)
        db.session.commit()
        yield fixture, report.id
    finally:
        fixture.tearDown()


def test_report_review_keeps_first_decision_and_admin_note(report_case):
    fixture, report_id = report_case
    path = f"/api/admin/reports/{report_id}"
    fixture.login(fixture.student)
    assert fixture.client.get("/api/admin/reports").status_code == 403
    assert fixture.client.post(f"{path}/dismissed", json={"note": "Denied"}).status_code == 403

    fixture.login(fixture.admin)
    assert fixture.client.post(f"{path}/reviewed", json=["bad payload"]).status_code == 400
    assert fixture.client.get("/api/admin/reports?status=open").json["reports"][0]["id"] == report_id
    assert fixture.client.post(f"{path}/reviewed", json={"note": "First decision"}).status_code == 200
    before = db.session.get(Report, report_id)
    reviewed_at, reviewed_by = before.reviewed_at, before.reviewed_by

    conflict = fixture.client.post(f"{path}/dismissed", json={"note": "Stale decision"})
    assert conflict.status_code == 409
    assert "saved decision was kept" in conflict.json["message"]
    db.session.expire_all()
    assert (before.status, before.admin_note) == ("reviewed", "First decision")
    assert (before.reviewed_at, before.reviewed_by) == (reviewed_at, reviewed_by)
    assert fixture.client.get("/api/admin/reports?status=open").json["reports"] == []
    saved = fixture.client.get("/api/admin/reports?status=reviewed").json["reports"]
    assert [(row["id"], row["appointment_id"]) for row in saved] == [(report_id, fixture.booking.id)]
